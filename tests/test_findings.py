"""The shared finding model, its exit rule and renderer, and the frozen moc-env/v1 schema."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from moc_env import cli
from moc_env.findings import (SCHEMA, SEVERITIES, STATES, Finding, envelope, fail_on_exit,
                            render_findings)
from moc_env.verify_live import LocalRepositories, live_findings, render_live_report, verify_live
from moc_env.live_source import SnapshotLiveSource

import test_cli
from test_targets import GOOD_URL, OTHER_URL, ROWS, FakeOc

SCHEMA_FILE = Path(__file__).parent.parent / "docs/schema/moc-env-v1.json"
FIXTURES = Path(__file__).parent / "fixtures/live"
REPOS = FIXTURES / "repos"


def validate(value, schema, root, path="$"):
    """The small subset of JSON Schema the v1 document uses; returns a list of problems."""
    if "$ref" in schema:
        schema = root["$defs"][schema["$ref"].rsplit("/", 1)[1]]
    problems = []
    kinds = {"string": str, "integer": int, "object": dict, "array": list, "null": type(None)}
    expected = schema.get("type")
    if expected and not any(isinstance(value, kinds[kind]) for kind in ([expected] if isinstance(expected, str) else expected)):
        return [f"{path}: expected {expected}, got {type(value).__name__}"]
    if "const" in schema and value != schema["const"]:
        problems.append(f"{path}: expected {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path}: {value!r} not in {schema['enum']}")
    if isinstance(value, dict):
        problems += [f"{path}: missing {key}" for key in schema.get("required", []) if key not in value]
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            problems += [f"{path}: unexpected {key}" for key in value if key not in properties]
        for key, item in value.items():
            extra = schema.get("additionalProperties")
            sub = properties.get(key) or (extra if isinstance(extra, dict) else None)
            if sub:
                problems += validate(item, sub, root, f"{path}.{key}")
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            problems += validate(item, schema["items"], root, f"{path}[{index}]")
    return problems


class SchemaTest(unittest.TestCase):
    def setUp(self):
        self.schema = json.loads(SCHEMA_FILE.read_text())

    def check(self, document, command):
        self.assertEqual(validate(document, self.schema, self.schema), [])
        self.assertEqual(document["command"], command)
        self.assertEqual(document["finding_counts"]["total"], len(document["findings"]))
        self.assertTrue(document["findings"])

    def test_schema_document_matches_the_module_constants(self):
        finding = self.schema["$defs"]["Finding"]["properties"]
        self.assertEqual(self.schema["properties"]["schema"]["const"], SCHEMA)
        self.assertEqual(tuple(finding["state"]["enum"]), STATES)
        self.assertEqual(tuple(finding["severity"]["enum"]), SEVERITIES)
        self.assertEqual(set(finding), set(Finding.__dataclass_fields__))

    def test_validator_rejects_bad_documents(self):
        good = envelope("status", [Finding("a", "A", "hub", None, "matches", "info", "ok")])
        self.assertEqual(validate(good, self.schema, self.schema), [])
        for mutate in (lambda d: d.pop("findings"), lambda d: d["findings"][0].update(state="bogus"),
                    lambda d: d["findings"][0].update(extra=1), lambda d: d.update(schema="moc-env/v2")):
            document = json.loads(json.dumps(good))
            mutate(document)
            self.assertTrue(validate(document, self.schema, self.schema))

    def test_status_output(self):
        case = test_cli.CliDispatchTest()
        case.setUp()
        self.addCleanup(case.doCleanups)
        with patch.dict(os.environ, {"GITHUB_TOKEN": ""}):
            _, output, _ = case.run_cli(["status", "bu-ist-demo", "--format", "json", "--no-prs"])
        document = json.loads(output)
        self.check(document, "status")
        self.assertIn("checks", document)
        self.assertEqual(len(document["findings"]),
                        len([c for c in document["checks"] if not c.get("deferred")]))

    def test_verify_live_output(self):
        report = verify_live(LocalRepositories(REPOS), "test-env", "test-env-workload0",
                            SnapshotLiveSource(FIXTURES / "workload0"))
        document = json.loads(render_live_report(report, "json"))
        self.check(document, "verify-live")
        self.assertEqual(document["snapshot"]["source"], "snapshot")
        verdicts = {finding["evidence"]["verdict"] for finding in document["findings"]}
        self.assertLessEqual(verdicts, {"match", "drift", "expected-absent", "unverifiable", "forbidden"})
        self.assertTrue({"match", "drift"} <= verdicts)
        self.assertEqual({f["cluster"] for f in document["findings"]}, {"test-env-workload0"})
        self.assertEqual({f["source"]["live"] for f in document["findings"]},
                        {"Charts", "Nodes", "Quotas", "OpenShift AI", "Health"})

    def test_targets_output(self):
        with tempfile.TemporaryDirectory() as directory:
            targets = Path(directory) / "targets.yaml"
            targets.write_text("clusters:\n  test-env-workload0:\n    context: gpu-ctx\n"
                            "  test-env-workload1:\n    context: lost-ctx\n")
            oc = FakeOc({"gpu-ctx": {"url": GOOD_URL}, "lost-ctx": "login"})
            stdout = io.StringIO()
            with (contextlib.redirect_stdout(stdout), patch.dict(os.environ, {"MOC_ENV_TARGETS": str(targets)}),
                patch("subprocess.run", side_effect=oc),
                patch.object(cli, "_resolve_github_token", return_value=None),
                patch.object(cli, "_new_github_client", return_value=LocalRepositories(REPOS)),
                patch("moc_env.targets_cli.list_environments", return_value=ROWS)):
                code = cli.main(["targets", "--format", "json"])
        document = json.loads(stdout.getvalue())
        self.check(document, "targets")
        self.assertEqual(code, 1)
        by_cluster = {f["cluster"]: (f["state"], f["severity"]) for f in document["findings"]}
        self.assertEqual(by_cluster, {"test-env-infra": ("missing", "info"),
                                    "test-env-workload0": ("matches", "info"),
                                    "test-env-workload1": ("unreachable", "blocking")})


class FailOnTest(unittest.TestCase):
    def verify(self, *options):
        arguments = ["verify-live", "test-env", "--workload", "workload0", "--snapshot",
                    str(FIXTURES / "workload0"), "--repository-root", str(REPOS), *options]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return cli.main(arguments)

    def test_verify_live_exit_codes(self):
        self.assertEqual(self.verify(), 1)
        self.assertEqual(self.verify("--fail-on", "advisory"), 1)
        self.assertEqual(self.verify("--fail-on", "blocking"), 1)
        self.assertEqual(self.verify("--fail-on", "never"), 0)

    def targets(self, *options, behaviour):
        with (contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()),
            tempfile.TemporaryDirectory() as directory):
            path = Path(directory) / "targets.yaml"
            path.write_text("clusters:\n  test-env-infra:\n    context: ctx\n")
            with (patch.dict(os.environ, {"MOC_ENV_TARGETS": str(path)}),
                patch("subprocess.run", side_effect=FakeOc({"ctx": behaviour})),
                patch.object(cli, "_resolve_github_token", return_value=None),
                patch.object(cli, "_new_github_client", return_value=LocalRepositories(REPOS)),
                patch("moc_env.targets_cli.list_environments", return_value=ROWS)):
                return cli.main(["targets", *options])

    def test_targets_exit_codes(self):
        self.assertEqual(self.targets(behaviour="login"), 1)
        self.assertEqual(self.targets("--fail-on", "never", behaviour="login"), 0)
        unverified = {"url": OTHER_URL}  # hub identity cannot be compared: advisory only
        self.assertEqual(self.targets(behaviour=unverified), 0)
        self.assertEqual(self.targets("--fail-on", "advisory", behaviour=unverified), 1)


class ModelTest(unittest.TestCase):
    def test_from_check_maps_shared_scope_and_source(self):
        check = SimpleNamespace(id="x.y", check="Title", scope="shared", cluster=None, state="partial",
                                severity="advisory", reason="r", evidence={"k": 1}, next_action="do it",
                                repository="owner/repo", path="a/b.yaml", ref="main")
        finding = Finding.from_check(check)
        self.assertEqual((finding.scope, finding.source), ("environment", {
            "repository": "owner/repo", "path": "a/b.yaml", "ref": "main"}))
        self.assertEqual(finding.to_dict()["next_action"], "do it")

    def test_fail_on_exit(self):
        info, advisory, blocking = (SimpleNamespace(severity=s) for s in ("info", "advisory", "blocking"))
        deferred = SimpleNamespace(severity="blocking", deferred=True)
        cases = {"never": (0, 0, 0), "advisory": (0, 1, 1), "blocking": (0, 0, 1)}
        for fail_on, expected in cases.items():
            with self.subTest(fail_on=fail_on):
                self.assertEqual(tuple(fail_on_exit([item], fail_on) for item in (info, advisory, blocking)), expected)
                self.assertEqual(fail_on_exit([deferred], fail_on), 0)

    def test_envelope_counts(self):
        findings = [Finding("a", "A", "hub", "c", "matches", "info", "ok"),
                    Finding("b", "B", "hub", "c", "value_mismatch", "blocking", "bad")]
        document = envelope("verify-live", findings, generated_at="2026-12-11T00:00:00Z", extra=1)
        self.assertEqual(document["finding_counts"], {
            "total": 2, "severity": {"blocking": 1, "info": 1}, "state": {"matches": 1, "value_mismatch": 1}})
        self.assertEqual((document["extra"], document["generated_at"]), (1, "2026-12-11T00:00:00Z"))

    def test_generic_renderer_groups_by_cluster_and_collapses_info(self):
        findings = [Finding("a", "Nodes", "hub", "hub-1", "value_mismatch", "blocking", "1 node missing"),
                    Finding("b", "Pods", "hub", "hub-1", "matches", "info", "ok"),
                    Finding("c", "Pods", "hub", "hub-1", "matches", "info", "ok"),
                    Finding("d", "DNS", "workload", "work-1", "unknown", "advisory", "unreadable"),
                    Finding("e", "Shared", "environment", None, "missing", "advisory", "no entry")]
        self.assertEqual(render_findings(findings), "\n".join([
            "hub-1", "", "  blocking Nodes | 1 node missing", "  2 info findings", "",
            "work-1", "", "  advisory DNS | unreadable", "",
            "(environment)", "", "  advisory Shared | no entry", ""]))
        markdown = render_findings(findings, "markdown")
        self.assertIn("## hub-1\n\n- blocking Nodes | 1 node missing\n- 2 info findings", markdown)
        self.assertEqual(render_findings([]), "No findings.\n")
        with self.assertRaises(ValueError):
            render_findings(findings, "json")

    def test_verify_live_findings_follow_the_verdict_mapping(self):
        report = {"scope": "hub", "hub": "hub-1", "sections": {"Charts": [
            {"name": n, "verdict": v, "declared": None, "live": None, "detail": "why"}
            for n, v in (("a", "match"), ("b", "drift"), ("c", "unverifiable"), ("d", "forbidden"),
                        ("e", "expected-absent"))]}}
        self.assertEqual([(f.state, f.severity) for f in live_findings(report)], [
            ("matches", "info"), ("value_mismatch", "blocking"), ("unknown", "advisory"),
            ("unknown", "info"), ("not_applicable", "info")])
        self.assertEqual(live_findings(report)[0].id, "live.charts.a")


if __name__ == "__main__":
    unittest.main()
