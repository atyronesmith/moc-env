"""The fleet target map and the targets command, offline with a fake oc."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from moc_env import cli
from moc_env.targets import (TargetsError, context_for, load_targets, probe, probe_all,
                            targets_path)
from moc_env.verify_live import LocalRepositories

FIXTURES = Path(__file__).parent / "fixtures/live"
REPOS = FIXTURES / "repos"
HUB = {"environment": "test-env", "cluster": "test-env-infra", "type": "hub"}
WORKLOAD0 = {"environment": "test-env", "cluster": "test-env-workload0", "type": "workload"}
WORKLOAD1 = {"environment": "test-env", "cluster": "test-env-workload1", "type": "workload"}
ROWS = [HUB, WORKLOAD0, WORKLOAD1]
GOOD_URL = "https://api-internal-test-env-workload0.internal.synthetic.invalid:6443"
OTHER_URL = "https://api.other.invalid:6443"
ENVIRONMENT_KEYS = ("MOC_ENV_TARGETS", "XDG_CONFIG_HOME", "HOME")


def done(command, code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(command, code, stdout, stderr)


class FakeOc:
    """Behaviour per context: a dict for a healthy cluster, or a failure name."""

    def __init__(self, contexts):
        self.contexts = contexts
        self.commands = []

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        assert command[:2] == ["oc", "--context"] and command[3] == "get", command
        behaviour = self.contexts[command[2]]
        if behaviour == "login":
            return done(command, 1, "", "error: You must be logged in to the server (Unauthorized)")
        if behaviour == "unknown":
            return done(command, 1, "", f"error: context was not found for specified context: {command[2]}")
        if behaviour == "timeout":
            raise subprocess.TimeoutExpired(command, 10)
        if behaviour == "failed":
            return done(command, 1, "", "dial tcp: connection refused")
        if command[4] == "users.user.openshift.io":
            return done(command, 0, json.dumps({"metadata": {"name": behaviour.get("user", "fixture-reader")}}))
        assert command[4] == "infrastructures.config.openshift.io", command
        return done(command, 0, json.dumps({"items": [{
            "metadata": {"name": "cluster"}, "status": {"apiServerURL": behaviour["url"]}}]}))


class TargetsFileTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def write(self, text):
        path = self.directory / "targets.yaml"
        path.write_text(text)
        return path

    def test_path_precedence(self):
        environment = {"MOC_ENV_TARGETS": "/synthetic/explicit.yaml",
                    "XDG_CONFIG_HOME": "/synthetic/xdg", "HOME": "/synthetic/home"}
        with patch.dict(os.environ, environment):
            self.assertEqual(targets_path(), Path("/synthetic/explicit.yaml"))
            del os.environ["MOC_ENV_TARGETS"]
            self.assertEqual(targets_path(), Path("/synthetic/xdg/moc-env/targets.yaml"))
            del os.environ["XDG_CONFIG_HOME"]
            self.assertEqual(targets_path(), Path("/synthetic/home/.config/moc-env/targets.yaml"))

    def test_missing_and_empty_files_mean_no_targets(self):
        self.assertEqual(load_targets(self.directory / "absent.yaml"), {})
        self.assertEqual(load_targets(self.write("")), {})
        self.assertEqual(load_targets(self.write("clusters:\n  # test-env-infra:\n  #   context: x\n")), {})

    def test_valid_file_and_context_for(self):
        path = self.write("clusters:\n  test-env-infra:\n    context: hub-ctx\n"
                        "  test-env-workload0:\n    context: gpu-ctx\n")
        self.assertEqual(load_targets(path), {"test-env-infra": "hub-ctx", "test-env-workload0": "gpu-ctx"})
        with patch.dict(os.environ, {"MOC_ENV_TARGETS": str(path)}):
            self.assertEqual(context_for("test-env-workload0"), "gpu-ctx")
            self.assertIsNone(context_for("unknown-cluster"))

    def test_invalid_files_are_rejected_with_the_reason(self):
        cases = {
            "clusters:\n  a:\n    context: x\n    token: secret\n": "only `context` is allowed",
            "clusters:\n  a:\n    token: secret\n": "only `context` is allowed",
            "clusters:\n  a: {}\n": "only `context` is allowed",
            "clusters:\n  a: ctx\n": "only `context` is allowed",
            "clusters:\n  a:\n    context: 5\n": "non-empty oc context",
            "clusters:\n  a:\n    context: ''\n": "non-empty oc context",
            "clusters:\n  a:\n    context: --token=x\n": "non-empty oc context",
            "clusters:\n  5:\n    context: x\n": "must be a non-empty string",
            "clusters: [a]\n": "`clusters` must map",
            "- a\n": "top level",
            "other: 1\n": "top level",
            "clusters: {}\nkubeconfig: x\n": "top level",
            "clusters: [\n": "cannot read",
        }
        for text, message in cases.items():
            with self.subTest(text=text):
                with self.assertRaisesRegex(TargetsError, message):
                    load_targets(self.write(text))


class ProbeTest(unittest.TestCase):
    def setUp(self):
        self.client = LocalRepositories(REPOS)

    def run_probe(self, row, context, behaviour, **kwargs):
        oc = FakeOc({context: behaviour} if context else {})
        with patch("subprocess.run", side_effect=oc):
            return probe(row, context, self.client, **kwargs), oc

    def test_unmapped_runs_no_oc(self):
        result, oc = self.run_probe(WORKLOAD0, None, None)
        self.assertEqual((result["state"], result["context"], oc.commands), ("unmapped", None, []))

    def test_not_logged_in_and_unknown_context(self):
        for behaviour in ("login", "unknown"):
            with self.subTest(behaviour=behaviour):
                result, oc = self.run_probe(WORKLOAD0, "synthetic-ctx", behaviour)
                self.assertEqual(result["state"], "not-logged-in")
                self.assertIsNone(result["identity"])

    def test_unreachable(self):
        for behaviour in ("timeout", "failed"):
            with self.subTest(behaviour=behaviour):
                result, _ = self.run_probe(WORKLOAD0, "synthetic-ctx", behaviour)
                self.assertEqual(result["state"], "unreachable")
                self.assertTrue(result["reason"])

    def test_reachable_verified_reports_user_and_host(self):
        result, oc = self.run_probe(WORKLOAD0, "synthetic-ctx", {"url": GOOD_URL})
        self.assertEqual((result["state"], result["identity"], result["user"]), ("reachable", "verified", "fixture-reader"))
        self.assertEqual(result["api_host"], "api-internal-test-env-workload0.internal.synthetic.invalid")
        self.assertIsNone(result["reason"])
        self.assertEqual([command[4] for command in oc.commands],
                        ["users.user.openshift.io", "infrastructures.config.openshift.io"])

    def test_wrong_context_is_a_mismatch(self):
        result, _ = self.run_probe(WORKLOAD0, "synthetic-ctx", {"url": OTHER_URL})
        self.assertEqual((result["state"], result["identity"]), ("reachable", "mismatch"))
        self.assertIn("does not match declared API hosts", result["reason"])

    def test_undeclared_address_is_unverified_with_reason(self):
        result, _ = self.run_probe(HUB, "synthetic-hub", {"url": OTHER_URL})
        self.assertEqual((result["state"], result["identity"]), ("reachable", "unverified"))
        self.assertIn("declared API address unavailable", result["reason"])

    def test_every_command_is_a_read_only_get_with_the_context_and_short_timeout(self):
        _, oc = self.run_probe(WORKLOAD0, "synthetic-ctx", {"url": GOOD_URL})
        for command in oc.commands:
            self.assertEqual(command[:4], ["oc", "--context", "synthetic-ctx", "get"])
            self.assertIn("--request-timeout=10s", command)
            self.assertNotIn("--as", command)

    def test_probe_all_keeps_input_order_while_running_concurrently(self):
        contexts = {"slow-ctx": {"url": GOOD_URL}, "slower-ctx": "login"}
        calls = FakeOc(contexts)

        def oc(command, **kwargs):
            if command[4] == "users.user.openshift.io":
                time.sleep(0.2)
            return calls(command, **kwargs)

        rows = [WORKLOAD0, WORKLOAD1, HUB]
        started = time.monotonic()
        with patch("subprocess.run", side_effect=oc):
            results = probe_all(rows, {"test-env-workload0": "slow-ctx", "test-env-workload1": "slower-ctx"},
                                self.client)
        self.assertEqual([r["cluster"] for r in results], [r["cluster"] for r in rows])
        self.assertEqual([r["state"] for r in results], ["reachable", "not-logged-in", "unmapped"])
        self.assertLess(time.monotonic() - started, 0.35)


class TargetsCommandTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.file = self.directory / "targets.yaml"

    def targets(self, **mapping):
        lines = ["clusters:"]
        for cluster, context in mapping.items():
            lines.extend([f"  {cluster.replace('_', '-')}:", f"    context: {context}"])
        self.file.write_text("\n".join(lines) + "\n")

    def run_cli(self, *options, contexts=None):
        oc = FakeOc(contexts or {})
        stdout, stderr = io.StringIO(), io.StringIO()
        with (contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr),
            patch.dict(os.environ, {"MOC_ENV_TARGETS": str(self.file)}),
            patch("subprocess.run", side_effect=oc),
            patch.object(cli, "_resolve_github_token", return_value=None),
            patch.object(cli, "_new_github_client", return_value=LocalRepositories(REPOS)),
            patch("moc_env.targets_cli.list_environments", return_value=ROWS)):
            code = cli.main(["targets", *options])
        return code, stdout.getvalue(), stderr.getvalue(), oc

    def test_json_shape_and_clean_exit(self):
        self.targets(test_env_infra="hub-ctx", test_env_workload0="gpu-ctx")
        code, stdout, stderr, oc = self.run_cli(
            "--format", "json", contexts={"hub-ctx": {"url": OTHER_URL}, "gpu-ctx": {"url": GOOD_URL}})
        self.assertEqual((code, stderr), (0, ""))
        document = json.loads(stdout)
        self.assertEqual((document["schema"], document["command"]), ("moc-env/v1", "targets"))
        results = document["targets"]
        self.assertEqual([r["cluster"] for r in results], [r["cluster"] for r in ROWS])
        self.assertEqual(set(results[0]), {"environment", "cluster", "type", "context", "state",
                                            "user", "api_host", "identity", "reason"})
        self.assertEqual([r["state"] for r in results], ["reachable", "reachable", "unmapped"])
        self.assertEqual([r["identity"] for r in results], ["unverified", "verified", None])
        self.assertTrue(all(command[:2] == ["oc", "--context"] for command in oc.commands))

    def test_text_table_lists_every_cluster(self):
        self.targets(test_env_workload0="gpu-ctx")
        code, stdout, _, _ = self.run_cli(contexts={"gpu-ctx": {"url": GOOD_URL}})
        self.assertEqual(code, 0)
        for text in ("test-env-infra", "test-env-workload0", "gpu-ctx", "unmapped", "verified",
                    "fixture-reader", "api-internal-test-env-",
                    "2 clusters unmapped"):
            self.assertIn(text, stdout)

    def test_unmapped_alone_is_not_a_failure(self):
        code, stdout, _, oc = self.run_cli()
        self.assertEqual((code, oc.commands), (0, []))
        self.assertIn("3 clusters unmapped", stdout)

    def test_failures_exit_one(self):
        for behaviour in ("login", "unknown", "timeout", "failed"):
            with self.subTest(behaviour=behaviour):
                self.targets(test_env_workload0="gpu-ctx")
                self.assertEqual(self.run_cli(contexts={"gpu-ctx": behaviour})[0], 1)
        self.targets(test_env_workload0="gpu-ctx")
        self.assertEqual(self.run_cli(contexts={"gpu-ctx": {"url": OTHER_URL}})[0], 1)

    def test_invalid_targets_file_and_unknown_environment_exit_two(self):
        self.file.write_text("clusters:\n  a:\n    token: secret\n")
        code, stdout, stderr, _ = self.run_cli()
        self.assertEqual((code, stdout), (2, ""))
        self.assertIn("only `context` is allowed", stderr)
        code, _, stderr, _ = self.run_cli("no-such-env")
        self.assertEqual(code, 2)
        self.assertIn("unknown environment: no-such-env", stderr)

    def test_environment_filter(self):
        self.targets()
        code, stdout, _, _ = self.run_cli("test-env", "--format", "json")
        self.assertEqual((code, len(json.loads(stdout)["targets"])), (0, 3))

    def test_template_runs_no_oc_and_prints_a_valid_but_empty_file(self):
        self.targets(test_env_workload0="gpu-ctx")
        code, stdout, _, oc = self.run_cli("--template", contexts={})
        self.assertEqual((code, oc.commands), (0, []))
        for row in ROWS:
            self.assertIn(f"# {row['cluster']}:", stdout)
        self.file.write_text(stdout)
        self.assertEqual(load_targets(self.file), {})
        self.file.write_text(stdout.replace("  # ", "  ").replace("CONTEXT", "filled-ctx"))
        self.assertEqual(set(load_targets(self.file)), {row["cluster"] for row in ROWS})


class CaptureUsesTargetsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.file = self.directory / "targets.yaml"
        self.file.write_text("clusters:\n  test-env-workload0:\n    context: mapped-ctx\n")

    def capture(self, *options, cluster="workload0"):
        manifest = {"resources": {}, "forbidden": []}
        stdout, stderr = io.StringIO(), io.StringIO()
        with (contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr),
            patch.dict(os.environ, {"MOC_ENV_TARGETS": str(self.file)}),
            patch("shutil.which", return_value="/fixture/oc"),
            patch("moc_env.live_cli.capture_live", return_value=manifest) as capture):
            code = cli.main(["capture-live", "test-env", "--workload", cluster, "--out",
                            str(self.directory / "out"), "--repository-root", str(REPOS), *options])
        return code, capture, stdout.getvalue(), stderr.getvalue()

    def test_mapped_context_is_used_when_context_is_omitted(self):
        code, capture, stdout, stderr = self.capture()
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(capture.call_args.kwargs["context"], "mapped-ctx")
        self.assertNotIn("mapped-ctx", stdout)

    def test_explicit_context_wins_and_unmapped_clusters_use_the_current_context(self):
        self.assertEqual(self.capture("--context", "explicit-ctx")[1].call_args.kwargs["context"], "explicit-ctx")
        self.assertIsNone(self.capture(cluster="workload1")[1].call_args.kwargs["context"])


if __name__ == "__main__":
    unittest.main()
