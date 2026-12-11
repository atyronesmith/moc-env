"""Hub configuration read from a central environments repository."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from fakes import FullyConfiguredFakeGitHubClient

from moc_env import environments_overlay
from moc_env.checks import StatusChecker, list_environments
from moc_env.environments_overlay import EnvironmentsOverlay, hub_directories
from moc_env.model import Environment
from moc_env.repositories import OAC_APPS_REPOSITORY

ENVIRONMENTS = "CCI-MOC/environments"
HUB = "bu-ist-demo-infra"


class DictClient:
    """Minimal client: trees and files keyed by repository."""

    def __init__(self, files: dict[str, dict[str, str]]) -> None:
        self.files = files
        self.reads: list[tuple[str, str]] = []
        self.timeout = 1

    def get_tree(self, repository, ref="main"):
        return {path: {"path": path} for path in self.files.get(repository, {})}

    def get_file(self, repository, path, ref="main"):
        self.reads.append((repository, path))
        return self.files[repository][path]


class MigratedHubClient(FullyConfiguredFakeGitHubClient):
    """The fully configured fixture with one hub moved to the environments repository."""

    @staticmethod
    def _moved(path: str) -> bool:
        return any(
            path.startswith(prefix.format(hub=HUB))
            for prefix in environments_overlay._HUB_KEYED_PREFIXES
        )

    def get_tree(self, repository, ref="main"):
        if repository == ENVIRONMENTS:
            apps = super().get_tree(OAC_APPS_REPOSITORY, ref)
            return {f"{HUB}/{path}": entry for path, entry in apps.items() if self._moved(path)}
        tree = super().get_tree(repository, ref)
        if repository == OAC_APPS_REPOSITORY:
            return {path: entry for path, entry in tree.items() if not self._moved(path)}
        return tree

    def get_file(self, repository, path, ref="main"):
        if repository == ENVIRONMENTS:
            hub, _, relative = path.partition("/")
            assert hub == HUB
            return super().get_file(OAC_APPS_REPOSITORY, relative, ref)
        if repository == OAC_APPS_REPOSITORY and self._moved(path):
            raise AssertionError(f"read moved path from oac-apps: {path}")
        return super().get_file(repository, path, ref)


def clock() -> datetime:
    return datetime(2026, 12, 10, tzinfo=timezone.utc)


class EnvironmentsOverlayTest(unittest.TestCase):
    def overlay(self) -> tuple[EnvironmentsOverlay, DictClient]:
        client = DictClient({
            OAC_APPS_REPOSITORY: {
                "charts/x/Chart.yaml": "chart",
                "values/old-infra/hcp-config.yaml": "old",
                "values/new-infra/stale.yaml": "stale",
            },
            ENVIRONMENTS: {
                "new-infra/values/new-infra/hcp-config.yaml": "new",
                "new-infra/hosted-clusters/new-infra/w0/values.yaml": "w0",
                "new-infra/bootstrap/applicationsets.yaml": "pin",
            },
        })
        return EnvironmentsOverlay(client, ENVIRONMENTS), client  # type: ignore[arg-type]

    def test_hub_directories_are_top_level_names(self) -> None:
        self.assertEqual(hub_directories({"a/x": {}, "b/y/z": {}, "README.md": {}}), ("a", "b"))

    def test_tree_replaces_migrated_hub_paths_and_keeps_the_rest(self) -> None:
        overlay, _ = self.overlay()
        self.assertEqual(sorted(overlay.get_tree(OAC_APPS_REPOSITORY)), [
            "charts/x/Chart.yaml",
            "hosted-clusters/new-infra/w0/values.yaml",
            "values/new-infra/hcp-config.yaml",
            "values/old-infra/hcp-config.yaml",
        ])

    def test_files_are_read_from_where_they_live(self) -> None:
        overlay, client = self.overlay()
        self.assertEqual(overlay.get_file(OAC_APPS_REPOSITORY, "values/new-infra/hcp-config.yaml"), "new")
        self.assertEqual(overlay.get_file(OAC_APPS_REPOSITORY, "values/old-infra/hcp-config.yaml"), "old")
        self.assertEqual(client.reads, [
            (ENVIRONMENTS, "new-infra/values/new-infra/hcp-config.yaml"),
            (OAC_APPS_REPOSITORY, "values/old-infra/hcp-config.yaml"),
        ])
        self.assertEqual(
            overlay.locate(OAC_APPS_REPOSITORY, "charts/x/Chart.yaml"),
            (OAC_APPS_REPOSITORY, "charts/x/Chart.yaml"),
        )

    def test_attributes_are_delegated_to_the_wrapped_client(self) -> None:
        overlay, client = self.overlay()
        overlay.timeout = 7
        self.assertEqual(client.timeout, 7)
        self.assertEqual(overlay.timeout, 7)

    def test_not_configured_returns_the_client_unchanged(self) -> None:
        client = DictClient({})
        self.assertIs(environments_overlay.with_environments(client), client)  # type: ignore[arg-type]

    def test_status_is_unchanged_and_points_at_the_environments_repository(self) -> None:
        environment = Environment("bu-ist-demo", issue_number=666)
        baseline = StatusChecker(
            client=FullyConfiguredFakeGitHubClient(), include_prs=False, clock=clock
        ).run(environment)
        migrated = StatusChecker(
            client=EnvironmentsOverlay(MigratedHubClient(), ENVIRONMENTS),  # type: ignore[arg-type]
            include_prs=False, clock=clock,
        ).run(environment)
        self.assertEqual(
            [(c.id, c.cluster, c.state) for c in baseline.checks],
            [(c.id, c.cluster, c.state) for c in migrated.checks],
        )
        moved = [c for c in migrated.checks if c.repository == ENVIRONMENTS]
        self.assertTrue(moved)
        self.assertTrue(all(c.path.startswith(f"{HUB}/") for c in moved))

    def test_list_includes_hubs_found_only_in_the_environments_repository(self) -> None:
        client = MigratedHubClient()
        original = client.get_tree

        def get_tree(repository, ref="main"):
            tree = original(repository, ref)
            if repository == ENVIRONMENTS:
                tree = {**tree, "moc-dev-infra/values/moc-dev-infra/hcp-config.yaml": {}}
            return tree

        client.get_tree = get_tree  # type: ignore[method-assign]
        rows = list_environments(EnvironmentsOverlay(client, ENVIRONMENTS))  # type: ignore[arg-type]
        hub = next(row for row in rows if row["cluster"] == "moc-dev-infra")
        self.assertEqual(hub["source_repository"], ENVIRONMENTS)
        self.assertEqual(hub["source_path"], "moc-dev-infra/")
        self.assertIn(HUB, {row["cluster"] for row in rows})


if __name__ == "__main__":
    unittest.main()
