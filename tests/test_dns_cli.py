"""The dns-check command end to end with fake repositories and fake resolvers."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import yaml

from moc_env import cli
from moc_env.dns_check import AUTHORITATIVE
from moc_env.dns_cli import render_details
from moc_env.findings import Finding
from moc_env.github import GitHubError, RateLimitError
from moc_env.registry import EnvironmentRegistry
from moc_env.repositories import MOC_DNS_REPOSITORY, OAC_APPS_REPOSITORY, OAC_INFRA_REPOSITORY
from moc_env.text_table import render_text_table

from test_dns_check import FakeDig, FakeSystem, a_records, answer, ok
from test_findings import SCHEMA_FILE, validate

HUB = "ex-infra"
NS = ["ns1.example.test", "ns2.example.test"]
VARS = {"cluster_domain_name": "hub", "base_domain": "example.test", "api_ip": "192.0.2.10", "ingress_ip": "192.0.2.11"}
DEFAULTS = {"baseDomain": "apps.example.test", "hcpInternalDomain": "hcp-int.example.test",
            "hcpExternalDomain": "hcp.example.test"}
WORKLOAD = {"clusterName": "ex-wl0", "services": {"APIServer": {"ipAddress": "198.51.100.5", "externalIpAddress": "203.0.113.5"}},
            "ingress": {"externalIpAddress": "203.0.113.6"}, "dns": {"enabled": True, "autoGenerate": True}}
ZONE = """example.test. 900 IN SOA ns1.example.test. host.example.test. 1 2 3 4 5
api.hub.example.test. 300 IN A 192.0.2.10
api-int.hub.example.test. 300 IN A 192.0.2.10
*.apps.hub.example.test. 300 IN A 192.0.2.11
hcp.example.test. 172800 IN NS ns1.example.test.
hcp.example.test. 172800 IN NS ns2.example.test.
"""
FILES = {
    (OAC_INFRA_REPOSITORY, f"hub-images/group_vars/{HUB}/vars.yml"): yaml.safe_dump(VARS),
    (OAC_APPS_REPOSITORY, f"hosted-clusters/{HUB}/values.yaml"): yaml.safe_dump(DEFAULTS),
    (OAC_APPS_REPOSITORY, f"hosted-clusters/{HUB}/ex-wl0/values.yaml"): yaml.safe_dump(WORKLOAD),
    (MOC_DNS_REPOSITORY, "zonefiles/example.test.zone"): ZONE,
}
ROWS = [{"environment": "ex", "cluster": HUB, "type": "hub"}]
CLOCK = lambda: datetime(2026, 12, 10, 15, 4, 5, tzinfo=timezone.utc)  # noqa: E731
PROBE = "moc-env-probe-cafe0123"
HUB_NAMES = {"api.hub.example.test": ok("192.0.2.10"), "api-int.hub.example.test": ok("192.0.2.10"),
             f"{PROBE}.apps.hub.example.test": ok("192.0.2.11")}
WL_NAMES = {"api-internal-ex-wl0.hcp-int.example.test": ok("198.51.100.5"),
            "api-external-ex-wl0.hcp.example.test": ok("203.0.113.5"),
            f"{PROBE}.apps.ex-wl0.apps.example.test": ok("203.0.113.6")}


class FakeClient:
    def __init__(self, refs, files=None, failure=None):
        self.refs, self.files, self.failure, self.reads = refs or {}, FILES if files is None else files, failure, []
        self.authenticated = False

    def _check(self):
        if self.failure:
            raise self.failure

    def get_tree(self, repository):
        self._check()
        return {path: {} for repo, path in self.files if repo == repository}

    def get_file(self, repository, path):
        self._check()
        self.reads.append((repository, path, self.refs.get(repository, "main")))
        if (repository, path) not in self.files:
            raise GitHubError(f"{path} missing")
        return self.files[(repository, path)]

    def sources(self):
        return [{"repository": repo, "ref": self.refs.get(repo, "main"), "sha": "0" * 40}
                for repo in (OAC_APPS_REPOSITORY, MOC_DNS_REPOSITORY)]


class VersionedDig(FakeDig):
    def version(self):
        return "DiG 9.99.0"


def good_dig():
    table = {("hcp.example.test", "NS", None): answer("NOERROR", [("hcp.example.test", "NS", s) for s in NS], False),
             ("example.test", "NS", None): answer("NOERROR", [("example.test", "NS", s) for s in NS], False)}
    for server in NS:
        for name, address in (("api.hub.example.test", "192.0.2.10"), ("api-int.hub.example.test", "192.0.2.10"),
                              (f"{PROBE}.apps.hub.example.test", "192.0.2.11"),
                              ("api-external-ex-wl0.hcp.example.test", "203.0.113.5")):
            table[(name, "A", server)] = answer("NOERROR", a_records(name, address), True)
    return VersionedDig(table)


class DnsCheckCommandTest(unittest.TestCase):
    def setUp(self):
        self.client = None
        self.factory_calls = []
        self.registry = EnvironmentRegistry.from_document({"defaults": {
            "required_local_cluster_components": ["a.yaml"], "optional_local_cluster_components": []},
            "environments": {"ex": {}}})

    def run_cli(self, *options, system=None, dig=None, files=None, failure=None, dig_path="/usr/bin/dig",
                rows=ROWS, workloads=("ex-wl0",), registry=None, list_failure=None):
        system = system or FakeSystem({**HUB_NAMES, **WL_NAMES})
        dig = dig or good_dig()
        timeouts = []

        def factory(args, token, refs=None):
            self.factory_calls.append(refs)
            self.client = FakeClient(refs, files, failure)
            return self.client

        def make_system(timeout):
            timeouts.append(timeout)
            return system

        stdout, stderr = io.StringIO(), io.StringIO()
        with (contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr),
              patch.object(cli, "_new_github_client", side_effect=factory),
              patch.object(cli, "_resolve_github_token", return_value=None),
              patch("moc_env.dns_cli.list_environments", return_value=rows, side_effect=list_failure),
              patch("moc_env.dns_cli.discover_workload_clusters", return_value=tuple(workloads)),
              patch("moc_env.dns_cli.find_dig", return_value=dig_path),
              patch("moc_env.dns_cli.SystemResolver", side_effect=make_system),
              patch("moc_env.dns_cli.DigResolver", side_effect=lambda path, timeout: dig),
              patch("moc_env.dns_check.DEFAULT_PROBE", lambda: "cafe0123"),
              patch.object(cli.EnvironmentRegistry, "load", return_value=registry or self.registry)):
            try:
                code = cli.main(["dns-check", *options], clock=CLOCK)
            except SystemExit as exc:
                code = exc.code
        self.timeouts = timeouts
        return code, stdout.getvalue(), stderr.getvalue()

    def test_text_report(self):
        code, out, _ = self.run_cli("ex", "--view", "internal")
        self.assertEqual(code, 0, out)
        self.assertIn("DNS check: ex (view: internal (forced))", out)
        self.assertIn("Results reflect this machine's resolver at 2026-12-10T15:04:05Z.", out)
        for header in ("Name", "Expected", "Resolved", "Authoritative", "Result"):
            self.assertIn(header, out)
        self.assertNotIn("Cluster", out)
        self.assertIn("\nex-infra\n", out)
        self.assertIn("api-external-ex-wl0.hcp.example.test", out)
        self.assertIn("*.apps.hub.example.test", out)
        self.assertNotIn("not main", out)

    def test_details_lists_zones_servers_and_delegations(self):
        code, plain, _ = self.run_cli("ex", "--view", "internal")
        self.assertEqual(code, 0, plain)
        self.assertNotIn("Zones", plain)
        code, out, _ = self.run_cli("ex", "--view", "internal", "--details")
        self.assertEqual(code, 0, out)
        self.assertIn("  example.test (moc-dns zonefile)", out)
        self.assertIn("  hcp.example.test (delegated zone)", out)
        self.assertIn("    Name servers: ns1.example.test, ns2.example.test", out)
        self.assertIn("*.apps.hub.example.test", out.split("Zones")[1])
        self.assertNotIn(PROBE, out)
        self.assertRegex(out, r"api-external-ex-wl0\.hcp\.example\.test\s+203\.0\.113\.5\s+2/2\s+matches")
        self.assertIn("Delegations\n  hcp.example.test: matches", out)
        self.assertIn("    Live:     ns1.example.test, ns2.example.test", out)

    def test_details_notes_disagreeing_servers(self):
        dig = good_dig()
        dig.table[("api-external-ex-wl0.hcp.example.test", "A", "ns2.example.test")] = answer(
            "NOERROR", a_records("api-external-ex-wl0.hcp.example.test", "203.0.113.9"), True)
        code, out, _ = self.run_cli("ex", "--view", "internal", "--details", dig=dig)
        self.assertEqual(code, 1)
        self.assertRegex(out, r"api-external-ex-wl0\.hcp\.example\.test\s+203\.0\.113\.5\s+1/2\s+value_mismatch")
        self.assertIn("    api-external-ex-wl0.hcp.example.test: ns2.example.test answers 203.0.113.9", out)

    def test_table_never_wraps_names(self):
        name = "api-internal-a-very-long-cluster-name.hcp-int.example.test"
        lines = render_text_table(["Name", "Result"], [[name, "matches"]], max_width=20, wrap=False)
        self.assertEqual(len(lines), 3)
        self.assertIn(name, lines[2])

    def test_zone_with_both_origins_names_both(self):
        def finding(name, cluster, origin):
            return Finding(id=f"dns.{cluster}.{name}.authoritative", check=AUTHORITATIVE,
                           scope="workload", cluster=cluster, state="matches", severity="info", reason="",
                           evidence={"zone": "hcp.example.test", "zone_origin": origin,
                                     "expected": ["203.0.113.5"],
                                     "servers": [{"server": "ns1.example.test", "state": "match", "rcode": "NOERROR",
                                                  "addresses": ["203.0.113.5"], "detail": "matches"}]})

        lines = render_details((finding("a.hcp.example.test", "ex-infra", "zonefile"),
                                finding("b.hcp.example.test", "ex-wl0", "delegated")), 120)
        self.assertIn("  hcp.example.test (delegated zone and moc-dns zonefile)", lines)
        only_delegated = render_details((finding("b.hcp.example.test", "ex-wl0", "delegated"),), 120)
        self.assertIn("  hcp.example.test (delegated zone)", only_delegated)

    def test_auto_view_uses_the_canary(self):
        code, out, _ = self.run_cli("ex")
        self.assertEqual(code, 0)
        self.assertIn("view: internal, canary api-int.hub.example.test resolved", out)

    def test_json_validates_against_the_schema(self):
        code, out, _ = self.run_cli("ex", "--format", "json", "--view", "internal")
        self.assertEqual(code, 0)
        document = json.loads(out)
        schema = json.loads(SCHEMA_FILE.read_text())
        self.assertEqual(validate(document, schema, schema), [])
        self.assertEqual(document["command"], "dns-check")
        dns = document["dns"]
        self.assertEqual((dns["view"], dns["canary"], dns["refs"]), ("internal", "api-int.hub.example.test", {}))
        self.assertEqual(dns["dig"], {"path": "/usr/bin/dig", "version": "DiG 9.99.0"})
        self.assertEqual({row["result"] for row in dns["results"]}, {"matches"})
        self.assertEqual(len(dns["results"]), 6)
        self.assertEqual(document["sources"][0]["ref"], "main")
        self.assertEqual(document["generated_at"], "2026-12-10T15:04:05Z")
        ids = [finding["id"] for finding in document["findings"]]
        self.assertIn("dns.hcp.example.test.delegation", ids)
        self.assertIn("dns.ex-infra.api.hub.example.test.authoritative", ids)

    def test_missing_dig_exits_before_any_query(self):
        system = FakeSystem()
        code, out, err = self.run_cli("ex", dig_path=None, system=system)
        self.assertEqual(code, 2)
        self.assertIn("requires dig", err)
        self.assertIn("dnf install bind-utils", err)
        self.assertEqual((out, system.queries, self.factory_calls), ("", [], []))

    def test_blocking_finding_and_fail_on(self):
        system = FakeSystem({**HUB_NAMES, **WL_NAMES, "api.hub.example.test": ok("192.0.2.99")})
        code, out, _ = self.run_cli("ex", "--view", "internal", system=system)
        self.assertEqual(code, 1)
        self.assertIn("value_mismatch", out)
        self.assertIn("blocking DNS resolution", out)
        self.assertEqual(self.run_cli("ex", "--view", "internal", "--fail-on", "never", system=system)[0], 0)
        advisory = FakeSystem({**HUB_NAMES, **WL_NAMES, "api.hub.example.test": ok("192.0.2.10", "192.0.2.99")})
        self.assertEqual(self.run_cli("ex", "--view", "internal", system=advisory)[0], 0)
        self.assertEqual(self.run_cli("ex", "--view", "internal", "--fail-on", "advisory", system=advisory)[0], 1)

    def test_outside_the_vpn_internal_names_do_not_fail(self):
        system = FakeSystem({"api.hub.example.test": ok("192.0.2.10"),
                             f"{PROBE}.apps.hub.example.test": ok("192.0.2.11"),
                             "api-external-ex-wl0.hcp.example.test": ok("203.0.113.5"),
                             f"{PROBE}.apps.ex-wl0.apps.example.test": ok("203.0.113.6")})
        code, out, _ = self.run_cli("ex", system=system)
        self.assertEqual(code, 0, out)
        self.assertIn("view: external, canary api-int.hub.example.test did not resolve", out)
        self.assertIn("not visible from this resolver", out)
        forced = self.run_cli("ex", "--view", "internal", system=system)
        self.assertEqual(forced[0], 1)
        self.assertIn("missing", forced[1])

    def test_scopes_keep_the_hub_canary(self):
        code, out, _ = self.run_cli("ex", "--workload")
        self.assertEqual(code, 0)
        self.assertIn("canary api-int.hub.example.test resolved", out)
        self.assertNotIn("api.hub.example.test ", out)
        self.assertIn("ex-wl0", out)
        code, out, _ = self.run_cli("ex", "--hub")
        self.assertEqual(code, 0)
        self.assertNotIn("ex-wl0", out)
        self.assertNotIn("delegation", out)
        code, out, _ = self.run_cli("ex", "--workload", "wl0", "--format", "json")
        self.assertEqual({row["cluster"] for row in json.loads(out)["dns"]["results"]}, {"ex-wl0"})

    def test_unknown_inputs_exit_2(self):
        code, _, err = self.run_cli("nope")
        self.assertEqual(code, 2)
        self.assertIn("unknown environment: nope", err)
        code, _, err = self.run_cli("ex", "--workload", "missing")
        self.assertEqual(code, 2)
        self.assertIn("unknown workload cluster", err)
        code, _, err = self.run_cli("ex", list_failure=GitHubError("down"))
        self.assertEqual((code, "moc-env: down" in err), (2, True))
        code, _, err = self.run_cli("ex", failure=RateLimitError("limit"))
        self.assertEqual((code, "moc-env: limit" in err), (2, True))

    def test_refs_reach_the_reader_and_the_output(self):
        code, out, _ = self.run_cli("ex", "--ref", "moc-dns=pull/42/head", "--view", "internal")
        self.assertEqual(self.factory_calls, [{MOC_DNS_REPOSITORY: "pull/42/head"}])
        self.assertIn(("CCI-MOC/moc-dns", "zonefiles/example.test.zone", "pull/42/head"),
                      [(r, p, ref) for r, p, ref in self.client.reads])
        self.assertIn("Declarations from moc-dns@pull/42/head (not main)", out)
        code, out, _ = self.run_cli("ex", "--ref", "moc-dns=pull/42/head", "--format", "json", "--view", "internal")
        document = json.loads(out)
        self.assertEqual(document["dns"]["refs"], {"moc-dns": "pull/42/head"})
        self.assertEqual({source["repository"]: source["ref"] for source in document["sources"]}[MOC_DNS_REPOSITORY],
                         "pull/42/head")

    def test_argument_errors(self):
        self.assertEqual(self.run_cli("ex", "--ref", "bogus")[0], 2)
        self.assertEqual(self.run_cli("ex", "--ref", "nonexistent=main")[0], 2)
        self.assertEqual(self.run_cli("ex", "--dns-timeout", "0")[0], 2)
        self.assertEqual(self.run_cli("ex", "--view", "sideways")[0], 2)
        self.assertEqual(self.run_cli("ex", "--format", "yaml")[0], 2)
        self.assertEqual(self.run_cli()[0], 2)

    def test_dns_timeout_reaches_the_resolver(self):
        self.run_cli("ex", "--dns-timeout", "1.5")
        self.assertEqual(self.timeouts, [1.5])
        self.run_cli("ex")
        self.assertEqual(self.timeouts, [3.0])

    def test_canary_override_from_the_registry(self):
        registry = EnvironmentRegistry.from_document({"defaults": {
            "required_local_cluster_components": ["a.yaml"], "optional_local_cluster_components": []},
            "environments": {"ex": {"dns_canary": "canary.example.test"}}})
        system = FakeSystem({**HUB_NAMES, **WL_NAMES, "canary.example.test": ok("192.0.2.1")})
        code, out, _ = self.run_cli("ex", system=system, registry=registry)
        self.assertIn("canary canary.example.test resolved", out)
        self.assertIn("canary.example.test", system.queries)

    def test_output_file_infers_json(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "report.json"
            code, out, err = self.run_cli("ex", "--output", str(target), "--view", "internal")
            self.assertEqual((code, out), (0, ""))
            self.assertEqual(json.loads(target.read_text())["command"], "dns-check")
            self.assertIn("wrote json DNS report", err)

    def test_markdown_report(self):
        code, out, _ = self.run_cli("ex", "--view", "internal", "--format", "markdown")
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("# DNS check: ex\n"), out)
        self.assertIn("**View:** internal (forced)", out)
        self.assertIn("## ex-infra", out)
        self.assertIn("## ex-wl0", out)
        self.assertIn("| Name | Expected | Resolved | Authoritative | Result |", out)
        self.assertIn("| `api.hub.example.test` | `192.0.2.10` | `192.0.2.10` | `192.0.2.10` | `matches` |", out)
        self.assertIn("## Findings", out)
        self.assertIn("- 6 info findings", out)
        self.assertNotIn("Zones", out)
        self.assertNotIn("Delegations", out)

    def test_markdown_details(self):
        code, out, _ = self.run_cli("ex", "--view", "internal", "--format", "markdown", "--details")
        self.assertEqual(code, 0, out)
        self.assertIn("## Zones", out)
        self.assertIn("### example.test (moc-dns zonefile)", out)
        self.assertIn("### hcp.example.test (delegated zone)", out)
        self.assertIn("Name servers: ns1.example.test, ns2.example.test", out)
        self.assertIn("| Name | Expected | Servers agreeing | Result |", out)
        self.assertIn("| `api-external-ex-wl0.hcp.example.test` | `203.0.113.5` | `2/2` | `matches` |", out)
        self.assertIn("## Delegations", out)
        self.assertIn("### hcp.example.test: matches", out)
        self.assertIn("Live: ns1.example.test, ns2.example.test", out)

    def test_markdown_details_note_disagreeing_servers(self):
        dig = good_dig()
        dig.table[("api-external-ex-wl0.hcp.example.test", "A", "ns2.example.test")] = answer(
            "NOERROR", a_records("api-external-ex-wl0.hcp.example.test", "203.0.113.9"), True)
        code, out, _ = self.run_cli("ex", "--view", "internal", "--format", "markdown", "--details", dig=dig)
        self.assertEqual(code, 1)
        self.assertIn("- api-external-ex-wl0.hcp.example.test: ns2.example.test answers 203.0.113.9", out)
        self.assertIn("`value_mismatch`", out)

    def test_output_file_infers_markdown(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "report.md"
            code, out, err = self.run_cli("ex", "--output", str(target), "--view", "internal")
            self.assertEqual((code, out), (0, ""))
            self.assertTrue(target.read_text().startswith("# DNS check: ex"))
            self.assertIn("wrote markdown DNS report", err)

    def test_unreadable_declarations_are_findings(self):
        files = {key: value for key, value in FILES.items() if key[0] != MOC_DNS_REPOSITORY}
        files[(OAC_APPS_REPOSITORY, f"hosted-clusters/{HUB}/ex-wl0/values.yaml")] = "- nope"
        code, out, _ = self.run_cli("ex", "--view", "internal", files=files)
        self.assertEqual(code, 0, out)
        self.assertIn("advisory DNS resolution", out)
        self.assertIn("not a mapping", out)

    def test_nothing_declared(self):
        code, out, _ = self.run_cli("ex", "--hub", "--view", "internal", files={})
        self.assertEqual(code, 0)
        self.assertIn("No DNS names are declared for this scope.", out)

    def test_zonefile_and_delegation_read_failures_are_reported(self):
        client_class = FakeClient

        class NoTree(client_class):
            def get_tree(self, repository):
                raise GitHubError("tree down")

        with patch(f"{__name__}.FakeClient", NoTree):
            code, out, _ = self.run_cli("ex", "--view", "internal")
        self.assertEqual(code, 0, out)
        self.assertIn("moc-dns zonefiles unavailable", out)
        self.assertIn("delegation declarations unavailable", out)


if __name__ == "__main__":
    unittest.main()
