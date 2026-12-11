"""Cluster-health checks over a LiveSource, plus their verify-live wiring. Synthetic data only."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from moc_env import cli, live_checks
from moc_env.capture_live import IDENTITY_KINDS, open_live
from moc_env.findings import fail_on_exit
from moc_env.live_checks import (APPLICATIONS, CERTIFICATES, CLUSTER_OPERATORS, CLUSTER_VERSIONS,
                                argo_applications, certificates, cluster_operators, cluster_version)
from moc_env.live_source import LiveSource, SnapshotLiveSource, reduce_object
from moc_env.verify_live import LocalRepositories, live_findings, required_kinds, verify_live

FIXTURES = Path(__file__).parent / "fixtures/live"
REPOS = FIXTURES / "repos"
WORKLOAD = "test-env-workload0"
NOW = "2026-12-01T00:00:00+00:00"


class FakeSource(LiveSource):
    """items: kind -> list of objects, or an error string for an unreadable kind."""

    def __init__(self, items, timestamp=NOW):
        self.data = items
        self.manifest = {"timestamp": timestamp}
        self.resources = {key: {} for key in items}

    def read(self, key):
        value = self.data[key]
        return (None, f"{key}: {value}") if isinstance(value, str) else (value, "")


def run(check, key, items, scope="workload", cluster=WORKLOAD):
    return check(FakeSource({key: items}), scope, cluster)


def condition(type, status, reason="", message=""):
    return {"type": type, "status": status, "reason": reason, "message": message}


def version(conditions=(), updates=(), name="version", desired="4.18.2"):
    return {"kind": "ClusterVersion", "metadata": {"name": name},
            "status": {"desired": {"version": desired}, "conditions": list(conditions),
                    "availableUpdates": [{"version": v} for v in updates]}}


def operator(name, *conditions):
    return {"kind": "ClusterOperator", "metadata": {"name": name}, "status": {"conditions": list(conditions)}}


def application(name, sync="Synced", health="Healthy", phase=None, message=""):
    status = {"sync": {"status": sync}, "health": {"status": health}}
    if phase:
        status["operationState"] = {"phase": phase, "message": message, "finishedAt": "2026-11-30T00:00:00Z"}
    return {"kind": "Application", "metadata": {"name": name, "namespace": "argocd"}, "status": status}


def certificate(name, days, ready="True", now="2026-12-01T00:00:00Z"):
    from datetime import datetime, timedelta
    expires = datetime.fromisoformat(now.replace("Z", "+00:00")) + timedelta(days=days)
    return {"kind": "Certificate", "metadata": {"name": name, "namespace": "certs"},
            "status": {"notAfter": expires.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "conditions": [condition("Ready", ready, "Issued" if ready == "True" else "Failed", "synthetic")]}}


def summary(findings):
    return [(f.id, f.severity, f.state) for f in findings]


class ClusterVersionTest(unittest.TestCase):
    def test_healthy_version_is_one_info_finding(self):
        findings = run(cluster_version, CLUSTER_VERSIONS, [version([condition("Available", "True")])])
        self.assertEqual(summary(findings), [("live.clusterversion.version", "info", "matches")])
        self.assertEqual(findings[0].reason, "version 4.18.2")
        self.assertEqual((findings[0].scope, findings[0].cluster), ("workload", WORKLOAD))
        self.assertEqual(findings[0].source, {"live": CLUSTER_VERSIONS})

    def test_failing_and_unavailable_are_blocking(self):
        findings = run(cluster_version, CLUSTER_VERSIONS, [version([
            condition("Failing", "True", "ClusterOperatorDegraded", "operator x is degraded"),
            condition("Available", "False", "Down", "not available")])])
        self.assertEqual(summary(findings), [
            ("live.clusterversion.version.failing", "blocking", "value_mismatch"),
            ("live.clusterversion.version.available", "blocking", "value_mismatch")])
        self.assertIn("operator x is degraded", findings[0].reason)

    def test_progressing_is_info_with_target_version(self):
        findings = run(cluster_version, CLUSTER_VERSIONS, [
            version([condition("Progressing", "True", "Working", "moving")], desired="4.18.5")])
        self.assertEqual(summary(findings), [("live.clusterversion.version.progressing", "info", "partial")])
        self.assertIn("4.18.5", findings[0].reason)

    def test_available_updates_are_newest_first_and_capped(self):
        updates = ["4.18.3", "4.18.10", "4.18.9", "4.18.4", "4.18.5", "4.18.6", "4.18.7"]
        findings = run(cluster_version, CLUSTER_VERSIONS, [version(updates=updates)])
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].evidence["available_updates"],
                        ["4.18.10", "4.18.9", "4.18.7", "4.18.6", "4.18.5"])
        self.assertIn("7 updates available", findings[0].reason)
        self.assertIn("and 2 more", findings[0].reason)


class ClusterOperatorTest(unittest.TestCase):
    def test_degraded_and_unavailable_are_blocking_per_operator(self):
        findings = run(cluster_operators, CLUSTER_OPERATORS, [
            operator("dns", condition("Available", "True"), condition("Degraded", "False")),
            operator("ingress", condition("Available", "True"), condition("Degraded", "True", "Bad", "pods crashing")),
            operator("storage", condition("Available", "False", "Gone", "no storage"))])
        self.assertEqual(summary(findings), [
            ("live.clusteroperator.ingress", "blocking", "value_mismatch"),
            ("live.clusteroperator.storage", "blocking", "value_mismatch"),
            ("live.clusteroperator.summary", "info", "matches")])
        self.assertEqual(findings[0].reason, "Degraded: Bad: pods crashing")
        self.assertEqual(findings[2].reason, "1 of 3 operators healthy")

    def test_all_healthy_is_one_summary(self):
        findings = run(cluster_operators, CLUSTER_OPERATORS, [operator("dns", condition("Available", "True"))])
        self.assertEqual(summary(findings), [("live.clusteroperator.summary", "info", "matches")])


class ApplicationTest(unittest.TestCase):
    def test_each_condition_maps_to_a_severity(self):
        findings = run(argo_applications, APPLICATIONS, [
            application("failed", phase="Failed", message="sync failed: boom"),
            application("errored", phase="Error", message="comparison error"),
            application("degraded", health="Degraded"),
            application("missing", sync="OutOfSync", health="Missing"),
            application("drifted", sync="OutOfSync"),
            application("rolling", health="Progressing"),
            application("paused", health="Suspended"),
            application("fine", phase="Succeeded")])
        severities = {f.check.split()[1]: f.severity for f in findings[:-1]}
        self.assertEqual(severities, {"degraded": "blocking", "drifted": "advisory", "errored": "blocking",
                                    "failed": "blocking", "missing": "blocking", "paused": "info",
                                    "rolling": "info"})
        self.assertIn("sync failed: boom", next(f for f in findings if "failed" in f.check).reason)
        self.assertEqual(findings[-1].reason, "1 of 8 applications synced and healthy")

    def test_all_healthy_is_one_summary(self):
        findings = run(argo_applications, APPLICATIONS, [application("a"), application("b")])
        self.assertEqual(summary(findings), [("live.application.summary", "info", "matches")])


class CertificateTest(unittest.TestCase):
    def severity(self, days, **kwargs):
        findings = run(certificates, CERTIFICATES, [certificate("c", days, **kwargs)])
        return [f.severity for f in findings if not f.id.endswith("summary")]

    def test_expiry_thresholds(self):
        self.assertEqual(self.severity(-1), ["blocking"])
        self.assertEqual(self.severity(6.9), ["blocking"])
        self.assertEqual(self.severity(7), ["blocking"])
        self.assertEqual(self.severity(7.1), ["advisory"])
        self.assertEqual(self.severity(30), ["advisory"])
        self.assertEqual(self.severity(30.1), [])
        self.assertEqual((live_checks.CERTIFICATE_BLOCKING_DAYS, live_checks.CERTIFICATE_ADVISORY_DAYS), (7, 30))

    def test_not_ready_is_blocking_even_when_far_from_expiry(self):
        findings = run(certificates, CERTIFICATES, [certificate("c", 90, ready="False")])
        self.assertEqual((findings[0].severity, findings[0].reason), ("blocking", "not Ready: Failed: synthetic"))
        self.assertEqual(findings[-1].reason, "0 of 1 certificates ready and not near expiry")

    def test_evaluation_is_relative_to_the_manifest_timestamp(self):
        item = certificate("c", 20)  # 20 days after 2026-12-01
        later = FakeSource({CERTIFICATES: [item]}, timestamp="2026-12-15T00:00:00+00:00")
        self.assertEqual(certificates(later, "hub", "hub-1")[0].severity, "blocking")
        self.assertEqual(certificates(FakeSource({CERTIFICATES: [item]}), "hub", "hub-1")[0].severity, "advisory")


class UnreadableTest(unittest.TestCase):
    CHECKS = ((cluster_version, CLUSTER_VERSIONS), (cluster_operators, CLUSTER_OPERATORS),
            (argo_applications, APPLICATIONS), (certificates, CERTIFICATES))

    def test_unreadable_kind_is_one_advisory_unknown_finding(self):
        for check, key in self.CHECKS:
            with self.subTest(key=key):
                findings = run(check, key, "Forbidden")
                self.assertEqual(len(findings), 1)
                self.assertEqual((findings[0].state, findings[0].severity), ("unknown", "advisory"))
                self.assertEqual(findings[0].reason, f"{key}: Forbidden")

    def test_not_served_kind_produces_nothing(self):
        for check, key in self.CHECKS:
            with self.subTest(key=key):
                self.assertEqual(run(check, key, []), [])

    def test_objects_without_status_are_an_info_recapture_hint(self):
        old = {CLUSTER_VERSIONS: [{"kind": "ClusterVersion", "metadata": {"name": "version"},
                                "status": {"desired": {"version": "4.18.2"}}}],
            CLUSTER_OPERATORS: [{"kind": "ClusterOperator", "metadata": {"name": "dns"}}],
            APPLICATIONS: [{"kind": "Application", "metadata": {"name": "a"}}],
            CERTIFICATES: [{"kind": "Certificate", "metadata": {"name": "c"}}]}
        for check, key in self.CHECKS:
            with self.subTest(key=key):
                findings = check(FakeSource({key: old[key]}), "hub", "hub-1")
                self.assertEqual([(f.state, f.severity, f.reason) for f in findings],
                                [("unknown", "info", live_checks.RECAPTURE)])

    def test_kind_missing_from_the_snapshot_is_info(self):
        findings = cluster_version(FakeSource({}), "hub", "hub-1")
        self.assertEqual((findings[0].state, findings[0].severity), ("unknown", "info"))
        self.assertIn("recapture", findings[0].reason)


class ReduceObjectTest(unittest.TestCase):
    def test_clusterversion_keeps_only_status_fields(self):
        reduced = reduce_object({
            "apiVersion": "config.openshift.io/v1", "kind": "ClusterVersion", "metadata": {"name": "version", "uid": "x"},
            "spec": {"clusterID": "secret-id", "channel": "stable"},
            "status": {"desired": {"version": "4.18.2", "image": "registry/img"}, "history": [{"x": 1}],
                    "availableUpdates": [{"version": "4.18.3", "image": "i", "url": "u"}],
                    "conditions": [{"type": "Failing", "status": "True", "reason": "R", "message": "M",
                                    "lastTransitionTime": "T", "extra": "no"}]}})
        self.assertEqual(reduced["status"], {
            "desired": {"version": "4.18.2"}, "availableUpdates": [{"version": "4.18.3"}],
            "conditions": [{"type": "Failing", "status": "True", "reason": "R", "message": "M",
                            "lastTransitionTime": "T"}]})
        self.assertNotIn("spec", reduced)

    def test_clusteroperator_application_and_certificate(self):
        operator_object = reduce_object({"kind": "ClusterOperator", "metadata": {"name": "dns"},
            "spec": {"x": 1}, "status": {"versions": [{"name": "op"}], "relatedObjects": [1], "conditions": [
                {"type": "Degraded", "status": "False", "reason": "R", "message": "M", "lastTransitionTime": "T"}]}})
        self.assertEqual(operator_object["status"], {"conditions": [
            {"type": "Degraded", "status": "False", "reason": "R", "message": "M"}]})
        app = reduce_object({"kind": "Application", "metadata": {"name": "a"},
            "spec": {"source": {"helm": {"values": "SECRET"}}},
            "status": {"sync": {"status": "Synced", "revision": "abc"}, "health": {"status": "Healthy", "message": "m"},
                    "operationState": {"phase": "Failed", "message": "boom", "finishedAt": "T",
                                        "syncResult": {"resources": []}}, "resources": [1], "summary": {"images": ["i"]}}})
        self.assertEqual(app["status"], {"sync": {"status": "Synced"}, "health": {"status": "Healthy"},
                                        "operationState": {"phase": "Failed", "message": "boom", "finishedAt": "T"}})
        self.assertNotIn("spec", app)
        cert = reduce_object({"kind": "Certificate", "metadata": {"name": "c"},
            "spec": {"secretName": "tls", "dnsNames": ["a.invalid"], "issuerRef": {"name": "i"}},
            "status": {"notAfter": "N", "notBefore": "B", "renewalTime": "R", "revision": 3, "conditions": [
                {"type": "Ready", "status": "True", "reason": "Issued", "message": "ok", "observedGeneration": 1}]}})
        self.assertEqual(cert["spec"], {"secretName": "tls"})
        self.assertEqual(cert["status"], {"notAfter": "N", "renewalTime": "R", "conditions": [
            {"type": "Ready", "status": "True", "reason": "Issued", "message": "ok"}]})

    def test_reduction_is_idempotent_and_statusless_objects_get_empty_status(self):
        app = reduce_object({"kind": "Application", "metadata": {"name": "a"}})
        self.assertEqual(app["status"], {})
        for obj in (version([condition("Available", "True")], ["4.18.3"]), operator("dns", condition("Available", "True")),
                    application("a", phase="Failed"), certificate("c", 40)):
            once = reduce_object(obj)
            self.assertEqual(reduce_object(once), once)


def write_snapshot(directory, resources):
    """workload0 fixture plus health data in the new status shape."""
    shutil.copytree(FIXTURES / "workload0", directory)
    manifest = json.loads((directory / "manifest.json").read_text())
    for key, items in resources.items():
        (directory / f"{key}.json").write_text(json.dumps({"apiVersion": "v1", "kind": "List", "items": items}))
        manifest["resources"][key] = {**manifest["resources"].get(key, {}), "status": "captured"}
    (directory / "manifest.json").write_text(json.dumps(manifest))


HEALTH = {
    CLUSTER_VERSIONS: [version([condition("Failing", "True", "Degraded", "operator ingress degraded")], ["4.18.3"])],
    CLUSTER_OPERATORS: [operator("ingress", condition("Degraded", "True", "Bad", "pods crashing")),
                        operator("dns", condition("Available", "True"))],
    APPLICATIONS: [application("sync-failed", phase="Failed", message="boom"), application("ok")],
    CERTIFICATES: [certificate("soon", 3650, now="2026-12-01T00:00:00Z"),
                {**certificate("old", 0), "status": {"notAfter": "2000-01-01T00:00:00Z",
                                                        "conditions": [condition("Ready", "True")]}}],
}


class VerifyLiveHealthTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.snapshot = self.directory / "snapshot"
        write_snapshot(self.snapshot, HEALTH)

    def cli(self, *options):
        stdout = io.StringIO()
        arguments = ["verify-live", "test-env", "--workload", "workload0", "--snapshot", str(self.snapshot),
                    "--repository-root", str(REPOS), *options]
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(arguments)
        return code, stdout.getvalue()

    def test_json_findings_include_the_health_checks(self):
        code, output = self.cli("--format", "json")
        document = json.loads(output)
        health = [f for f in document["findings"] if f["source"]["live"] in live_checks.required_kinds()]
        by_id = {f["id"]: f["severity"] for f in health}
        self.assertEqual(by_id["live.clusterversion.version.failing"], "blocking")
        self.assertEqual(by_id["live.clusteroperator.ingress"], "blocking")
        self.assertEqual(by_id["live.application.argocd.sync-failed"], "blocking")
        self.assertEqual(by_id["live.certificate.certs.old"], "blocking")
        self.assertNotIn("live.certificate.certs.soon", by_id)
        self.assertEqual(len(document["cluster_health"]), len(health))
        self.assertEqual(document["finding_counts"]["total"], len(document["findings"]))

    def test_text_and_markdown_have_a_cluster_health_section(self):
        _, text = self.cli()
        section = text.split("Cluster health\n", 1)[1].split("Sources:", 1)[0]
        self.assertIn(f"{WORKLOAD}\n", section)
        self.assertIn("  blocking ClusterOperator ingress | Degraded: Bad: pods crashing", section)
        self.assertIn("  blocking Application sync-failed | last operation Failed: boom", section)
        self.assertIn("info finding", section)
        _, markdown = self.cli("--format", "markdown")
        self.assertIn("## Cluster health\n\n### test-env-workload0\n\n- blocking ClusterVersion version | Failing: Degraded: operator ingress degraded\n- blocking ClusterOperator ingress", markdown)

    def test_fail_on_covers_health_findings(self):
        self.assertEqual(self.cli("--fail-on", "never")[0], 0)
        self.assertEqual(self.cli("--fail-on", "blocking")[0], 1)

    def test_health_findings_alone_decide_the_exit_code(self):
        report = verify_live(LocalRepositories(REPOS), "test-env", WORKLOAD, SnapshotLiveSource(self.snapshot))
        report["sections"] = {name: [row for row in rows if row["verdict"] in ("match", "expected-absent")]
                            for name, rows in report["sections"].items()}
        self.assertEqual(fail_on_exit(live_findings(report), "blocking"), 1)
        report["cluster_health"] = [item for item in report["cluster_health"] if item["severity"] == "info"]
        self.assertEqual(fail_on_exit(live_findings(report), "advisory"), 0)

    def test_old_snapshot_does_not_change_the_exit_code(self):
        report = verify_live(LocalRepositories(REPOS), "test-env", WORKLOAD,
                            SnapshotLiveSource(FIXTURES / "workload0"))
        self.assertEqual([f["severity"] for f in report["cluster_health"]], [])
        old = self.directory / "old"
        write_snapshot(old, {CLUSTER_OPERATORS: [{"kind": "ClusterOperator", "metadata": {"name": "dns"}}]})
        report = verify_live(LocalRepositories(REPOS), "test-env", WORKLOAD, SnapshotLiveSource(old))
        self.assertEqual({(f["severity"], f["reason"]) for f in report["cluster_health"]
                        if "clusteroperator" in f["id"]}, {("info", live_checks.RECAPTURE)})

    def test_capture_requires_the_health_kinds(self):
        self.assertTrue(set(live_checks.required_kinds()) <= set(required_kinds()))
        self.assertTrue({"nodes", "pods", "resourcequotas"} <= set(required_kinds()))


class LiveEqualsSnapshotTest(unittest.TestCase):
    def test_live_source_gives_the_same_health_findings_as_the_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "snapshot"
            write_snapshot(snapshot, HEALTH)
            manifest = json.loads((snapshot / "manifest.json").read_text())
            url = f"https://api-internal-{WORKLOAD}.internal.synthetic.invalid:6443"

            def oc(command, **kwargs):
                key = command[command.index("get") + 1]
                if key == "users.user.openshift.io":
                    return subprocess.CompletedProcess(command, 0, '{"metadata": {"name": "fixture-reader"}}', "")
                if key == IDENTITY_KINDS[0]:
                    data = {"items": [{"metadata": {"name": "cluster"}, "status": {"apiServerURL": url}}]}
                    return subprocess.CompletedProcess(command, 0, json.dumps(data), "")
                if key in IDENTITY_KINDS or manifest["resources"].get(key, {}).get("status") == "not-served" \
                        or key not in manifest["resources"]:
                    return subprocess.CompletedProcess(command, 0, '{"items": []}', "")
                if manifest["resources"][key]["status"] == "Forbidden":
                    return subprocess.CompletedProcess(command, 1, "", "Forbidden")
                return subprocess.CompletedProcess(command, 0, (snapshot / f"{key}.json").read_text(), "")

            with patch("shutil.which", return_value="/fixture/oc"), patch("subprocess.run", side_effect=oc):
                live = open_live("test-env", WORKLOAD, client=LocalRepositories(REPOS), context="synthetic-ctx")
                from_live = live_checks.run_all(live, "workload", WORKLOAD)
            from_snapshot = live_checks.run_all(SnapshotLiveSource(snapshot), "workload", WORKLOAD)
        self.assertTrue(from_snapshot)
        # Relative evidence (days remaining) depends on when each source was opened.
        def comparable(findings):
            return [(f.id, f.check, f.state, f.severity, f.reason, f.source) for f in findings]
        self.assertEqual(comparable(from_live), comparable(from_snapshot))


if __name__ == "__main__":
    unittest.main()
