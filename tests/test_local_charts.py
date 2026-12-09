"""Read chart inventory from a local checkout with no network access."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from moc_env import cli
from moc_env.chart_page import render_chart_page
from moc_env.charts import collect_chart_inventory, render_chart_inventory
from moc_env.github import GitHubClient
from moc_env.local_repository import LocalGitHubClient
from moc_env.repositories import OAC_APPS_REPOSITORY

FILES = {
    "applicationsets/templates/hub/hub-components.yaml": """
apiVersion: argoproj.io/v1alpha1
kind: ApplicationSet
metadata:
  name: hub-components
spec:
  generators:
    - list:
        elements:
          - component: frobnicator
  template:
    spec:
      source:
        path: "charts/{{component}}"
        helm:
          valueFiles:
            - "/values/{{ $hub }}/{{`{{component}}`}}.yaml"
            - "/values/{{ $hub }}/local-cluster/{{`{{component}}`}}.yaml"
""",
    "applicationsets/templates/managed/workload-components.yaml": """
apiVersion: argoproj.io/v1alpha1
kind: ApplicationSet
metadata:
  name: workload-components
spec:
  generators:
    - clusterDecisionResource:
        configMapRef: acm-placement
        labelSelector:
          matchLabels:
            cluster.open-cluster-management.io/placement: all-managed-clusters
    - list:
        elements:
          - component: sprocket
  template:
    metadata:
      annotations:
        cluster.open-cluster-management.io/placement: all-managed-clusters
    spec:
      source:
        path: "charts/{{component}}"
        helm:
          valueFiles:
            - "/values/{{ $hub }}/{{`{{component}}`}}.yaml"
            - "/values/{{ $hub }}/{{`{{name}}`}}/{{`{{component}}`}}.yaml"
""",
    "values/oac-zeta-infra/local-cluster/acm-placements.yaml": """
placements:
  - name: all-managed-clusters
    matchLabels: {}
""",
    "hosted-clusters/oac-zeta-infra/oac-zeta-workload7/values.yaml": """
clusterName: oac-zeta-workload7
clusterLabels: {}
""",
    "values/oac-zeta-infra/frobnicator.yaml": "replicas: 2\n",
    "values/oac-zeta-infra/local-cluster/frobnicator.yaml": "mode: custom\n",
    "values/oac-zeta-infra/sprocket.yaml": "replicas: 3\n",
    "values/oac-zeta-infra/oac-zeta-workload7/sprocket.yaml": "replicas: 4\n",
    "charts/frobnicator/Chart.yaml": "description: Invented hub chart\n",
    "charts/frobnicator/values.yaml": "replicas: 1\nmode: default\n",
    "charts/sprocket/Chart.yaml": "description: Invented workload chart\n",
    "charts/sprocket/values.yaml": "replicas: 1\n",
}


def write_checkout(root: Path, files: dict[str, str] = FILES) -> None:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def git(root: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *arguments],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def commit_checkout(root: Path) -> str:
    write_checkout(root)
    git(root, "init", "-q", "-b", "main")
    git(
        root,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture-user",
        "add",
        "-A",
    )
    git(
        root,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture-user",
        "commit",
        "-qm",
        "fixture",
    )
    return git(root, "rev-parse", "HEAD")


class DirectoryGitHubClient(GitHubClient):
    """A fake GitHub client holding exactly the same files as the checkout."""

    def __init__(self, files: dict[str, str], sha: str) -> None:
        super().__init__(offline=True)
        self.files = files
        self.sha = sha

    def ref_for(self, repository: str) -> str:
        return "main"

    def get_tree(self, repository: str, ref: str = "main"):
        self.record_source(repository, "main", self.sha)
        return {path: {"path": path} for path in self.files}

    def get_file(self, repository: str, path: str, ref: str = "main") -> str:
        return self.files[path]

    def resolve_commit(self, repository: str, ref: str = "main") -> str:
        self.record_source(repository, "main", self.sha)
        return self.sha

    def get_json(self, path_or_url: str):
        return {"sha": self.sha}


def inventory(client, **kwargs):
    return collect_chart_inventory(
        client,
        include_reference=True,
        include_overrides=True,
        **kwargs,
    )


def without_source_line(text: str, output_format: str) -> str:
    if output_format == "json":
        document = json.loads(text)
        document.pop("footer", None)
        return json.dumps(document, sort_keys=True)
    return re.sub(r"^Source: .*$", "Source: <source>", text, flags=re.MULTILINE)


def render_view(inventory, view, output_format):
    """Render like the CLI: the page view is dispatched by cli, not charts."""

    if view == "page":
        return render_chart_page(inventory)
    return render_chart_inventory(inventory, view=view, format=output_format)


class LocalChartsTest(unittest.TestCase):
    def setUp(self) -> None:
        cache = tempfile.TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        environment = patch.dict(
            os.environ, {"MOC_ENV_CACHE_DIR": cache.name}
        )
        environment.start()
        self.addCleanup(environment.stop)

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.head = commit_checkout(self.root)

    def local_client(self) -> LocalGitHubClient:
        return LocalGitHubClient({OAC_APPS_REPOSITORY: self.root})

    def test_every_view_and_format_reads_locally_without_http(self) -> None:
        client = self.local_client()
        with (
            patch(
                "moc_env.github.urlopen",
                side_effect=AssertionError("unexpected HTTP request"),
            ),
            patch(
                "moc_env.github_tarball.build_opener",
                side_effect=AssertionError("unexpected HTTP opener"),
            ),
        ):
            local_inventory = inventory(client)
            combinations = [
                ("summary", "text"),
                ("summary", "markdown"),
                ("summary", "json"),
                ("cluster", "text"),
                ("cluster", "markdown"),
                ("cluster", "json"),
                ("reference", "text"),
                ("reference", "markdown"),
                ("reference", "json"),
                ("overrides", "text"),
                ("overrides", "markdown"),
                ("overrides", "json"),
                ("page", "markdown"),
            ]
            for view, output_format in combinations:
                with self.subTest(view=view, format=output_format):
                    rendered = render_view(
                        local_inventory, view, output_format
                    )
                    self.assertTrue(rendered.strip())
                    self.assertIn("frobnicator", rendered)
                    self.assertIn("local checkout, branch main", rendered)
        self.assertEqual(client.requests_made, 0)
        self.assertEqual(client.api_calls_used, 0)
        self.assertEqual(client.cache_hits, 0)
        self.assertEqual(getattr(client, "tarball_downloads", 0), 0)

    def test_local_output_matches_the_fake_client(self) -> None:
        local_inventory = inventory(self.local_client())
        fake_inventory = inventory(
            DirectoryGitHubClient(dict(FILES), self.head)
        )
        for view, output_format in [
            ("summary", "text"),
            ("summary", "markdown"),
            ("summary", "json"),
            ("cluster", "text"),
            ("cluster", "markdown"),
            ("cluster", "json"),
            ("reference", "text"),
            ("reference", "markdown"),
            ("reference", "json"),
            ("overrides", "text"),
            ("overrides", "markdown"),
            ("overrides", "json"),
            ("page", "markdown"),
        ]:
            with self.subTest(view=view, format=output_format):
                self.assertEqual(
                    without_source_line(
                        render_view(local_inventory, view, output_format),
                        output_format,
                    ),
                    without_source_line(
                        render_view(fake_inventory, view, output_format),
                        output_format,
                    ),
                )

    def test_branch_and_detached_source_lines(self) -> None:
        expected_main = (
            f"Source: {OAC_APPS_REPOSITORY} @ local checkout, branch main "
            f"({self.head[:7]})."
        )
        main_text = render_chart_inventory(
            inventory(self.local_client()), view="summary", format="text"
        )
        self.assertIn(expected_main, main_text)

        git(self.root, "checkout", "-q", "-b", "aurora-test")
        expected_branch = (
            f"Source: {OAC_APPS_REPOSITORY} @ local checkout, branch "
            f"aurora-test ({self.head[:7]})."
        )
        branch_text = render_chart_inventory(
            inventory(self.local_client()), view="summary", format="text"
        )
        self.assertIn(expected_branch, branch_text)

        git(self.root, "checkout", "-q", "--detach")
        expected_detached = (
            f"Source: {OAC_APPS_REPOSITORY} @ local checkout, detached "
            f"({self.head[:7]})."
        )
        detached_text = render_chart_inventory(
            inventory(self.local_client()), view="summary", format="text"
        )
        self.assertIn(expected_detached, detached_text)

    def test_git_directory_is_not_repository_content(self) -> None:
        tree = self.local_client().get_tree(OAC_APPS_REPOSITORY)
        self.assertTrue((self.root / ".git").is_dir())
        self.assertFalse(
            [path for path in tree if path == ".git" or path.startswith(".git/")]
        )
        self.assertIn("charts/frobnicator/Chart.yaml", tree)

    def test_missing_path_exits_nonzero_and_names_the_path(self) -> None:
        missing = self.root / "absent-checkout"
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(
                cli,
                "_resolve_github_token",
                side_effect=AssertionError("credential lookup"),
            ),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            exit_code = cli.main(
                ["charts", "--local", f"oac-apps={missing}"]
            )
        self.assertNotEqual(exit_code, 0)
        self.assertIn(str(missing), stderr.getvalue())
        self.assertIn("does not exist", stderr.getvalue())

    def test_local_and_ref_for_same_repository_is_an_error(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(
                cli,
                "_resolve_github_token",
                side_effect=AssertionError("credential lookup"),
            ),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            exit_code = cli.main(
                [
                    "charts",
                    "--local",
                    f"oac-apps={self.root}",
                    "--ref",
                    "oac-apps=pull/1/head",
                ]
            )
        self.assertNotEqual(exit_code, 0)
        self.assertIn("both --local and --ref", stderr.getvalue())
        self.assertIn("oac-apps", stderr.getvalue())

    def test_not_a_git_checkout_reports_an_unknown_commit(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        plain = Path(directory.name)
        write_checkout(plain)
        client = LocalGitHubClient({OAC_APPS_REPOSITORY: plain})
        plain_inventory = inventory(client)
        self.assertTrue(client.commit_is_unknown(OAC_APPS_REPOSITORY))
        text = render_chart_inventory(plain_inventory, view="summary", format="text")
        self.assertIn(
            f"Source: {OAC_APPS_REPOSITORY} @ local directory "
            "(commit unknown).",
            text,
        )
        markdown = render_chart_inventory(
            plain_inventory, view="cluster", format="markdown"
        )
        self.assertIn(
            f"https://github.com/{OAC_APPS_REPOSITORY}/tree/main/", markdown
        )

    def test_dirty_checkout_is_reported_in_the_footer(self) -> None:
        (self.root / "values/oac-zeta-infra/frobnicator.yaml").write_text(
            "replicas: 9\n", encoding="utf-8"
        )
        rendered = render_chart_inventory(
            inventory(self.local_client()), view="summary", format="text"
        )
        self.assertIn("uncommitted changes", rendered)

    def test_cli_local_run_makes_no_http_requests_or_credential_lookup(self) -> None:
        clients: list[LocalGitHubClient] = []

        def factory(*args, **kwargs):
            client = LocalGitHubClient(*args, **kwargs)
            clients.append(client)
            return client

        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(cli, "LocalGitHubClient", side_effect=factory),
            patch.object(
                cli,
                "_resolve_github_token",
                side_effect=AssertionError("credential lookup"),
            ),
            patch(
                "moc_env.github.urlopen",
                side_effect=AssertionError("unexpected HTTP request"),
            ),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            exit_code = cli.main(
                ["charts", "--local", f"oac-apps={self.root}"]
            )
        self.assertEqual(exit_code, 0, stderr.getvalue())
        self.assertEqual(len(clients), 1)
        self.assertEqual(clients[0].requests_made, 0)
        self.assertIn("GitHub API: 0 requests", stderr.getvalue())
        self.assertIn("oac-zeta-workload7", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
