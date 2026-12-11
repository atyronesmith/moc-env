"""LiveSource implementations and the verify-live --context path, all offline."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from moc_env import cli
from moc_env.capture_live import IDENTITY_KINDS, open_live
from moc_env.live_source import (LOGIN_MESSAGE, CaptureError, OcLiveSource, SnapshotLiveSource,
                                native_resources, reduce_object)
from moc_env.verify_live import LocalRepositories, required_kinds, verify_live

FIXTURES = Path(__file__).parent / "fixtures/live"
REPOS = FIXTURES / "repos"
WORKLOAD = "test-env-workload0"
API_URL = f"https://api-internal-{WORKLOAD}.internal.synthetic.invalid:6443"
USER_KEY, INFRASTRUCTURE_KEY, CRD_KEY = "users.user.openshift.io", *IDENTITY_KINDS


def done(command, code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(command, code, stdout, stderr)


def source_for(resources, **kwargs):
    source = OcLiveSource({}, **kwargs)
    source.resources = resources
    return source


class OcLiveSourceTest(unittest.TestCase):
    def run_read(self, result, key="pods", **kwargs):
        source = source_for({key: {"kind": "Pod", "namespaced": True, "group": ""}}, **kwargs)
        with patch("subprocess.run", return_value=result) as run:
            return source, source.read(key), run

    def test_read_reduces_objects_and_caches(self):
        pod = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "a", "namespace": "n"},
            "spec": {"nodeName": "node-1", "containers": [{"env": [{"name": "SECRET"}]}]},
            "status": {"phase": "Running", "conditions": []}}
        source, (items, error), run = self.run_read(done([], 0, json.dumps({"items": [pod]})))
        self.assertEqual(error, "")
        self.assertEqual(items, [reduce_object(pod)])
        self.assertNotIn("containers", items[0]["spec"])
        with patch("subprocess.run", side_effect=AssertionError("cached")):
            self.assertEqual(source.read("pods"), (items, ""))
        self.assertEqual(run.call_count, 1)
        command = run.call_args.args[0]
        self.assertEqual(command[:4], ["oc", "get", "pods", "--all-namespaces"])
        self.assertIn("--request-timeout=30s", command)
        self.assertNotIn("env", run.call_args.kwargs)
        self.assertFalse(run.call_args.kwargs.get("shell"))

    def test_context_and_impersonation_placement(self):
        _, _, run = self.run_read(done([], 0, '{"items": []}'), context="synthetic-ctx", as_user="someone")
        command = run.call_args.args[0]
        self.assertEqual(command[:6], ["oc", "--context", "synthetic-ctx", "get", "pods", "--all-namespaces"])
        self.assertEqual(command[-2:], ["--as", "someone"])

    def test_error_classification(self):
        cases = {
            "Error from server (Forbidden): nope": (None, "pods: Forbidden"),
            "error: the server doesn't have a resource type": ([], ""),
            "Error from server (NotFound)": ([], ""),
            "boom": (None, "pods: oc get failed"),
        }
        for stderr, expected in cases.items():
            with self.subTest(stderr=stderr):
                _, result, _ = self.run_read(done([], 1, "", stderr))
                self.assertEqual(result, expected)
        _, result, _ = self.run_read(done([], 0, "not json"))
        self.assertEqual(result, (None, "pods: invalid JSON from oc get"))
        _, result, _ = self.run_read(done([], 0, json.dumps({"items": [], "metadata": {"continue": "x"}})))
        self.assertEqual(result, (None, "pods: invalid or incomplete resource list"))
        _, result, _ = self.run_read(done([], 0, json.dumps({"items": ["x"]})))
        self.assertEqual(result, (None, "pods: invalid or incomplete resource list"))

    def test_timeout_is_a_failed_read_not_empty(self):
        source = source_for({"pods": {"kind": "Pod", "namespaced": True}})
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("oc", 60)):
            self.assertEqual(source.read("pods"), (None, "pods: request timed out"))

    def test_login_problems_raise_the_login_message(self):
        for stderr in ("Unauthorized", "Missing or incomplete configuration info", "credentials expired"):
            with self.subTest(stderr=stderr):
                with self.assertRaises(CaptureError) as raised:
                    self.run_read(done([], 1, "", stderr))
                self.assertEqual(str(raised.exception), LOGIN_MESSAGE)
        source = source_for({"pods": {"kind": "Pod", "namespaced": True}})
        with patch("subprocess.run", side_effect=FileNotFoundError("oc")):
            with self.assertRaises(CaptureError):
                source.read("pods")

    def test_progress_events_and_unknown_key(self):
        events = []
        source = source_for({"nodes": {"kind": "Node", "namespaced": False}}, progress=events.append)
        source.total = 1
        with patch("subprocess.run", return_value=done([], 0, '{"items": [{}, {}]}')):
            source.read("nodes")
        self.assertEqual([event["event"] for event in events], ["oc_start", "oc_end"])
        self.assertEqual((events[1]["outcome"], events[1]["count"]), ("captured", 2))
        self.assertEqual(events[0]["position"], 1)
        self.assertEqual(source.read("secrets"), (None, "secrets: not captured"))
        self.assertEqual(source.kind_keys("Node"), ["nodes"])


class SnapshotLiveSourceTest(unittest.TestCase):
    def test_snapshot_written_before_source_key_still_loads(self):
        manifest = json.loads((FIXTURES / "workload0/manifest.json").read_text())
        self.assertNotIn("source", manifest)
        source = SnapshotLiveSource(FIXTURES / "workload0")
        self.assertEqual((source.manifest["source"], source.manifest["context"]), ("snapshot", None))
        items, error = source.read("nodes")
        self.assertEqual(error, "")
        self.assertTrue(items)
        self.assertEqual(source.read("dnses.operator.openshift.io"), (None, "dnses.operator.openshift.io: Forbidden"))
        self.assertEqual(source.read("kueues.kueue.openshift.io"), ([], ""))
        self.assertEqual(source.kind_keys("Node"), ["nodes"])

    def test_both_sources_find_tracked_objects(self):
        snapshot = SnapshotLiveSource(FIXTURES / "workload0")
        application = f"{WORKLOAD}-restrict-tenant-networks"
        expected = snapshot.tracked(application)
        self.assertEqual(expected, ["BaselineAdminNetworkPolicy:/default"])
        known = native_resources()
        live = source_for({key: known[key] for key in snapshot.resources})
        with patch("subprocess.run", side_effect=lambda command, **kwargs: done(
                command, 0, (FIXTURES / "workload0" / f"{command[2]}.json").read_text()
                if (FIXTURES / "workload0" / f"{command[2]}.json").exists() else '{"items": []}')):
            self.assertEqual(live.tracked(application), expected)


class FakeCluster:
    """Serves the workload0 fixture files through a fake subprocess.run."""

    def __init__(self, api_url=API_URL):
        self.api_url = api_url
        self.keys: list[str] = []
        self.commands: list[list[str]] = []
        self.manifest = json.loads((FIXTURES / "workload0/manifest.json").read_text())

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        key = command[command.index("get") + 1]
        self.keys.append(key)
        if key == USER_KEY:
            return done(command, 0, json.dumps({"metadata": {"name": "fixture-reader"}}))
        if key == INFRASTRUCTURE_KEY:
            return done(command, 0, json.dumps({"items": [{"metadata": {"name": "cluster"},
                                                        "status": {"apiServerURL": self.api_url}}]}))
        if key == CRD_KEY:
            return done(command, 0, '{"items": []}')
        status = self.manifest["resources"].get(key, {}).get("status", "not-served")
        if status == "Forbidden":
            return done(command, 1, "", "Error from server (Forbidden)")
        if status == "not-served":
            return done(command, 1, "", "the server doesn't have a resource type")
        return done(command, 0, (FIXTURES / "workload0" / f"{key}.json").read_text())


class VerifyLiveContextTest(unittest.TestCase):
    def run_cli(self, *options, cluster=None, which="/fixture/oc"):
        cluster = cluster or FakeCluster()
        stdout, stderr = io.StringIO(), io.StringIO()
        arguments = ["verify-live", "test-env", "--workload", "workload0", "--repository-root", str(REPOS), *options]
        with (contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr),
            patch("shutil.which", return_value=which),
            patch("subprocess.run", side_effect=cluster),
            patch.object(cli, "_resolve_github_token", side_effect=AssertionError("no credentials"))):
            code = cli.main(arguments)
        return code, stdout.getvalue(), stderr.getvalue(), cluster

    @staticmethod
    def verdicts(report):
        return {section: [(row["name"], row["verdict"]) for row in rows]
                for section, rows in report["sections"].items()}

    def test_context_report_matches_snapshot_report_verdicts(self):
        code, stdout, stderr, cluster = self.run_cli("--context", "synthetic-ctx", "--format", "json")
        self.assertEqual((code, stderr), (1, ""))
        live = json.loads(stdout)
        self.assertEqual(live["snapshot"]["source"], "live")
        self.assertEqual(live["snapshot"]["context"], "synthetic-ctx")
        self.assertTrue(live["snapshot"]["identity_verified"])
        self.assertTrue(all(command[:4] == ["oc", "--context", "synthetic-ctx", "get"]
                            for command in cluster.commands))
        self.assertEqual(len(cluster.keys), len(set(cluster.keys)))
        snapshot = verify_live(LocalRepositories(REPOS), "test-env", WORKLOAD,
                            SnapshotLiveSource(FIXTURES / "workload0"))
        self.assertEqual(self.verdicts(live), self.verdicts(snapshot))
        self.assertEqual(live["summary"], snapshot["summary"])

    def test_live_text_report_titles_and_closing_line(self):
        code, stdout, _, _ = self.run_cli("--context", "synthetic-ctx")
        lines = stdout.splitlines()
        self.assertEqual(code, 1)
        self.assertRegex(lines[0], r"^test-env-workload0 · live verification · live synthetic-ctx · 20\d\d-")
        self.assertTrue(lines[-1].startswith("Live evidence only; "))
        _, snapshot_text, _, _ = self.run_cli("--snapshot", str(FIXTURES / "workload0"))
        self.assertIn("· snapshot 2026-11-23T12:00:00+00:00", snapshot_text.splitlines()[0])
        self.assertTrue(snapshot_text.splitlines()[-1].startswith("Snapshot evidence only; "))

    def test_identity_mismatch_aborts_before_any_other_read(self):
        cluster = FakeCluster("https://api.other.invalid:6443")
        code, stdout, stderr, cluster = self.run_cli("--context", "synthetic-ctx", cluster=cluster)
        self.assertEqual((code, stdout), (2, ""))
        self.assertIn("does not match declared API hosts", stderr)
        self.assertEqual(cluster.keys, [USER_KEY, INFRASTRUCTURE_KEY])

    def test_skip_identity_check_continues_past_a_mismatch(self):
        cluster = FakeCluster("https://api.other.invalid:6443")
        code, stdout, _, _ = self.run_cli("--context", "synthetic-ctx", "--skip-identity-check", cluster=cluster)
        self.assertEqual(code, 1)
        self.assertIn("Live cluster identity was not verified: skipped with --skip-identity-check.", stdout)

    def test_open_live_reads_only_declared_kinds_lazily(self):
        cluster = FakeCluster()
        with patch("shutil.which", return_value="/fixture/oc"), patch("subprocess.run", side_effect=cluster):
            source = open_live("test-env", WORKLOAD, client=LocalRepositories(REPOS), context="synthetic-ctx")
            self.assertEqual(cluster.keys, [USER_KEY, INFRASTRUCTURE_KEY, CRD_KEY])
            self.assertTrue({*IDENTITY_KINDS, *required_kinds()} <= set(source.resources))
            self.assertEqual(source.manifest["source"], "live")
            source.read("nodes")
        self.assertEqual(cluster.keys[-1], "nodes")

    def test_snapshot_only_option_and_missing_oc(self):
        code, _, stderr, _ = self.run_cli("--snapshot", str(FIXTURES / "workload0"), "--skip-identity-check")
        self.assertEqual((code, stderr), (2, "moc-env: --skip-identity-check requires --context\n"))
        code, _, stderr, cluster = self.run_cli("--context", "synthetic-ctx", which=None)
        self.assertEqual((code, stderr, cluster.keys), (2, LOGIN_MESSAGE + "\n", []))

    def test_context_and_snapshot_are_mutually_exclusive_and_one_is_required(self):
        for options in (("--context", "ctx", "--snapshot", str(FIXTURES / "workload0")), ()):
            with self.subTest(options=options):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
                    cli.main(["verify-live", "test-env", "--workload", "workload0", *options])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("--context" if options else "one of the arguments", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
