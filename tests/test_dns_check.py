from __future__ import annotations

import threading
import unittest
from typing import Any

from moc_env.dns_check import (canary_name, classify_authoritative, classify_delegation, classify_resolve,
                               detect_view, run_dns_check, visible)
from moc_env.dns_expected import DelegationExpectation, Expectation
from moc_env.dns_resolver import DigAnswer, Lookup

SOURCE = {"repository": "org/decl", "path": "vars.yml", "field": "api_ip"}


def expectation(name="api.hub.example.test", expected=("192.0.2.10",), view="external", wildcard=False,
                role="api", zone=None, zone_expected=(), cluster="ex-infra", scope="hub") -> Expectation:
    return Expectation(cluster=cluster, scope=scope, name=name, role=role, expected=expected, view=view,
                       wildcard=wildcard, zone=zone, source=SOURCE,
                       zone_path=f"zonefiles/{zone}.zone" if zone else None, zone_expected=zone_expected)


def ok(*addresses: str) -> Lookup:
    return Lookup("ok", addresses)


class FakeSystem:
    def __init__(self, table: dict[str, Lookup] | None = None, default: Lookup | None = None) -> None:
        self.table, self.default, self.queries = table or {}, default or Lookup("nxdomain"), []
        self.lock = threading.Lock()

    def addresses(self, name: str) -> Lookup:
        with self.lock:
            self.queries.append(name)
        return self.table.get(name, self.default)


def answer(rcode="NOERROR", records=(), aa=True, server="default", detail=None) -> DigAnswer:
    return DigAnswer(rcode, tuple(records), aa, server, detail)


def a_records(name: str, *addresses: str):
    return [(name, "A", address) for address in addresses]


class FakeDig:
    """Answers by (name, type, server); unknown queries are NXDOMAIN with aa."""

    def __init__(self, table: dict[tuple[str, str, str | None], DigAnswer] | None = None) -> None:
        self.table, self.queries = table or {}, []
        self.lock = threading.Lock()

    def query(self, name: str, rtype: str, server: str | None, recurse: bool = True) -> DigAnswer:
        with self.lock:
            self.queries.append((name, rtype, server, recurse))
        return self.table.get((name, rtype, server), answer("NXDOMAIN", server=server or "default"))


class ClassifyResolveTest(unittest.TestCase):
    def check(self, lookup, view="internal", **kwargs):
        state, severity, _reason, action = classify_resolve(expectation(**kwargs), lookup, view)
        return state, severity, action is not None

    def test_every_row(self) -> None:
        self.assertEqual(self.check(ok("192.0.2.10")), ("matches", "info", False))
        self.assertEqual(self.check(ok("192.0.2.10", "192.0.2.99")), ("value_mismatch", "advisory", False))
        self.assertEqual(self.check(ok("192.0.2.99")), ("value_mismatch", "blocking", True))
        self.assertEqual(self.check(ok("192.0.2.10"), expected=("192.0.2.10", "192.0.2.11")), ("value_mismatch", "blocking", True))
        self.assertEqual(self.check(ok("192.0.2.5"), expected=()), ("matches", "info", False))
        for status in ("nxdomain", "no_data"):
            self.assertEqual(self.check(Lookup(status)), ("missing", "blocking", True))
            self.assertEqual(self.check(Lookup(status), view="external"), ("missing", "blocking", True))
            self.assertEqual(classify_resolve(expectation(view="internal"), Lookup(status), "external")[:2],
                             ("unknown", "advisory"))
        for status in ("timeout", "error"):
            self.assertEqual(self.check(Lookup(status, (), "boom")), ("unreachable", "advisory", False))

    def test_visibility(self) -> None:
        self.assertTrue(visible("internal", "internal"))
        self.assertTrue(visible("internal", "external"))
        self.assertTrue(visible("external", "any"))
        self.assertTrue(visible("external", "external"))
        self.assertFalse(visible("external", "internal"))
        state, severity, reason, _ = classify_resolve(expectation(view="internal"), Lookup("nxdomain"), "external")
        self.assertIn("--view internal", reason)
        self.assertEqual((state, severity), ("unknown", "advisory"))
        # the same NXDOMAIN is blocking once the internal view is in effect
        self.assertEqual(classify_resolve(expectation(view="internal"), Lookup("nxdomain"), "internal")[:2],
                         ("missing", "blocking"))


class DetectViewTest(unittest.TestCase):
    def test_auto(self) -> None:
        resolves = detect_view("auto", "api-int.hub.example.test", FakeSystem({"api-int.hub.example.test": ok("192.0.2.1")}))
        self.assertEqual((resolves.view, resolves.detected, resolves.status), ("internal", "internal", "ok"))
        for status, detected in (("nxdomain", "external"), ("no_data", "external"), ("timeout", "unknown"), ("error", "unknown")):
            result = detect_view("auto", "c.example.test", FakeSystem({"c.example.test": Lookup(status)}))
            self.assertEqual((result.view, result.detected), ("external", detected), status)
        self.assertEqual(result.finding.state, "unknown")
        self.assertEqual(result.finding.severity, "info")
        self.assertEqual(resolves.finding.id, "dns.view")
        self.assertEqual(resolves.finding.evidence["canary"], "api-int.hub.example.test")

    def test_forced_skips_the_canary(self) -> None:
        system = FakeSystem()
        for view in ("internal", "external"):
            result = detect_view(view, "c.example.test", system)
            self.assertEqual((result.view, result.detected, result.finding.state), (view, "forced", "requested"))
        self.assertEqual(system.queries, [])

    def test_no_canary(self) -> None:
        result = detect_view("auto", None, FakeSystem())
        self.assertEqual((result.view, result.detected), ("external", "unknown"))

    def test_canary_name(self) -> None:
        items = [expectation(), expectation(name="api-int.hub.example.test", role="api-int", view="internal")]
        self.assertEqual(canary_name(items), "api-int.hub.example.test")
        self.assertEqual(canary_name(items, "override.example.test"), "override.example.test")
        self.assertIsNone(canary_name([expectation()]))


NS = ["ns1.example.test", "ns2.example.test"]


def authoritative_case(per_server: dict[str, Any], expected=("192.0.2.10",)):
    item = expectation(zone="example.test", zone_expected=expected)
    return classify_authoritative(item, per_server)


def good(server, *addresses, aa=True, rcode="NOERROR"):
    return [answer(rcode, a_records("api.hub.example.test", *addresses), aa, server)]


class ClassifyAuthoritativeTest(unittest.TestCase):
    def test_every_row(self) -> None:
        all_match = authoritative_case({s: good(s, "192.0.2.10") for s in NS})
        self.assertEqual(all_match[:2], ("matches", "info"))
        differs = authoritative_case({"ns1.example.test": good("ns1.example.test", "192.0.2.10"),
                                      "ns2.example.test": good("ns2.example.test", "192.0.2.99")})
        self.assertEqual(differs[:2], ("value_mismatch", "blocking"))
        self.assertIn("ns2.example.test answers 192.0.2.99", differs[2])
        self.assertNotIn("ns1.example.test answers", differs[2])
        self.assertIsNotNone(differs[3])
        nodata = authoritative_case({"ns1.example.test": good("ns1.example.test")})
        self.assertEqual(nodata[:2], ("value_mismatch", "blocking"))
        self.assertIn("no addresses", nodata[2])
        gone = authoritative_case({s: good(s, rcode="NXDOMAIN") for s in NS})
        self.assertEqual(gone[:2], ("missing", "blocking"))
        mixed = authoritative_case({"ns1.example.test": good("ns1.example.test", rcode="NXDOMAIN"),
                                    "ns2.example.test": good("ns2.example.test", "192.0.2.99")})
        self.assertEqual(mixed[:2], ("value_mismatch", "blocking"))
        stale = authoritative_case({"ns1.example.test": good("ns1.example.test", "192.0.2.10"),
                                    "ns2.example.test": good("ns2.example.test", rcode="NXDOMAIN")})
        self.assertEqual(stale[:2], ("missing", "blocking"))
        self.assertIn("ns2.example.test NXDOMAIN", stale[2])

    def test_unavailable_servers(self) -> None:
        refused = [answer("REFUSED", server="ns2.example.test")]
        timeout = [answer("TIMEOUT", server="ns2.example.test", detail="no servers could be reached")]
        no_aa = good("ns2.example.test", "192.0.2.10", aa=False)
        partial = authoritative_case({"ns1.example.test": good("ns1.example.test", "192.0.2.10"), "ns2.example.test": refused})
        self.assertEqual(partial[:2], ("partial", "advisory"))
        self.assertIn("ns2.example.test", partial[2])
        for outcome, case in ((("unknown", "advisory"), {"ns2.example.test": refused}),
                              (("unknown", "advisory"), {"ns2.example.test": no_aa}),
                              (("unreachable", "advisory"), {"ns2.example.test": timeout})):
            self.assertEqual(authoritative_case(case)[:2], outcome)
        # a differing server is still blocking when another one is unreachable
        self.assertEqual(authoritative_case({"ns1.example.test": good("ns1.example.test", "192.0.2.99"),
                                             "ns2.example.test": timeout})[:2], ("value_mismatch", "blocking"))

    def test_second_record_type_must_also_be_authoritative(self) -> None:
        v6 = authoritative_case({"ns1.example.test": [
            answer("NOERROR", a_records("api.hub.example.test", "192.0.2.10"), True, "ns1.example.test"),
            answer("NOERROR", [("api.hub.example.test", "AAAA", "2001:db8::10")], True, "ns1.example.test")]},
            expected=("192.0.2.10", "2001:db8::10"))
        self.assertEqual(v6[:2], ("matches", "info"))
        no_aa = authoritative_case({"ns1.example.test": [
            answer("NOERROR", a_records("api.hub.example.test", "192.0.2.10"), True, "ns1.example.test"),
            answer("NOERROR", [], False, "ns1.example.test")]})
        self.assertEqual(no_aa[:2], ("unknown", "advisory"))

    def test_cname_answer_is_advisory_not_a_mismatch(self) -> None:
        alias = [answer("NOERROR", [("api.hub.example.test", "CNAME", "lb.example.test")], True, "ns1.example.test")]
        only_aliases = authoritative_case({server: alias for server in NS})
        self.assertEqual(only_aliases[:2], ("unknown", "advisory"))
        self.assertIn("a CNAME to lb.example.test", only_aliases[2])
        self.assertIsNone(only_aliases[3])
        self.assertEqual([item.state for item in only_aliases[4]], ["cname", "cname"])
        # one server matching and one publishing a CNAME cannot be fully compared
        mixed = authoritative_case({"ns1.example.test": good("ns1.example.test", "192.0.2.10"),
                                    "ns2.example.test": alias})
        self.assertEqual(mixed[:2], ("partial", "advisory"))
        self.assertIn("ns2.example.test", mixed[2])
        # a differing server still wins over an alias
        differing = authoritative_case({"ns1.example.test": good("ns1.example.test", "192.0.2.99"),
                                        "ns2.example.test": alias})
        self.assertEqual(differing[:2], ("value_mismatch", "blocking"))
        # an alias next to an unreachable server still explains both
        unreachable = authoritative_case({"ns1.example.test": alias,
                                          "ns2.example.test": [answer("REFUSED", server="ns2.example.test")]})
        self.assertEqual(unreachable[:2], ("unknown", "advisory"))
        self.assertIn("ns1.example.test", unreachable[2])


class ClassifyDelegationTest(unittest.TestCase):
    def check(self, answer_, nameservers=("ns1.example.test", "ns2.example.test"), view="internal", zone_view="any"):
        item = DelegationExpectation("hcp.example.test", tuple(nameservers), {"repository": "org/dns", "path": "p", "field": "f"}, zone_view)
        return classify_delegation(item, answer_, view)

    def ns(self, *servers, rcode="NOERROR"):
        return answer(rcode, [("hcp.example.test", "NS", s.upper()) for s in servers])

    def test_every_row(self) -> None:
        self.assertEqual(self.check(self.ns("ns2.example.test", "ns1.example.test"))[:2], ("matches", "info"))
        differs = self.check(self.ns("ns1.example.test", "ns9.example.test"))
        self.assertEqual(differs[:2], ("value_mismatch", "blocking"))
        self.assertIsNotNone(differs[3])
        self.assertEqual(self.check(answer("NOERROR"))[:2], ("missing", "blocking"))
        self.assertEqual(self.check(answer("NXDOMAIN"))[:2], ("missing", "blocking"))
        self.assertEqual(self.check(self.ns("ns1.example.test"), nameservers=())[:2], ("unknown", "advisory"))

    def test_view_and_failures(self) -> None:
        self.assertEqual(self.check(answer("NXDOMAIN"), view="external", zone_view="internal")[:2], ("unknown", "advisory"))
        self.assertEqual(self.check(answer("NXDOMAIN"), view="internal", zone_view="internal")[:2], ("missing", "blocking"))
        for rcode in ("TIMEOUT", "ERROR", "SERVFAIL", "REFUSED"):
            self.assertEqual(self.check(answer(rcode))[:2], ("unreachable", "advisory"), rcode)


def hub_items():
    return [
        expectation(),
        expectation(name="api-int.hub.example.test", role="api-int", view="internal"),
        expectation(name="*.apps.hub.example.test", role="apps-wildcard", wildcard=True, expected=("192.0.2.11",)),
    ]


class RunTest(unittest.TestCase):
    def run_check(self, items, system, dig, delegations=(), **kwargs):
        return run_dns_check(items, delegations, system=system, dig=dig, probe_token=lambda: "cafe0123", **kwargs)

    def test_internal_view_end_to_end(self) -> None:
        system = FakeSystem({"api.hub.example.test": ok("192.0.2.10"), "api-int.hub.example.test": ok("192.0.2.10"),
                             "moc-env-probe-cafe0123.apps.hub.example.test": ok("192.0.2.12")})
        dig = FakeDig()
        result = self.run_check(hub_items(), system, dig)
        self.assertEqual(result.view.view, "internal")
        states = {row["name"]: row["result"] for row in result.rows}
        self.assertEqual(states, {"api-int.hub.example.test": "matches", "api.hub.example.test": "matches",
                                  "*.apps.hub.example.test": "value_mismatch"})
        self.assertIn("moc-env-probe-cafe0123.apps.hub.example.test", system.queries)
        self.assertNotIn("*.apps.hub.example.test", system.queries)
        self.assertEqual(dig.queries, [])  # everything resolved and no zonefile names: dig is not needed
        self.assertEqual([row["name"] for row in result.rows], sorted(row["name"] for row in result.rows))
        self.assertEqual(result.findings[0].id, "dns.view")

    def test_hub_api_missing_is_blocking_in_both_views(self) -> None:
        for view in ("internal", "external"):
            result = self.run_check(hub_items()[:1], FakeSystem(), FakeDig(), requested_view=view)
            self.assertEqual(result.findings[1].state, "missing", view)
            self.assertEqual(result.findings[1].severity, "blocking", view)
            self.assertEqual(result.findings[1].evidence["dig_rcode"], "NXDOMAIN")

    def test_internal_name_from_outside_is_advisory_then_blocking(self) -> None:
        items = hub_items()[1:2]
        outside = self.run_check(items, FakeSystem(), FakeDig(), requested_view="external")
        self.assertEqual((outside.findings[1].state, outside.findings[1].severity), ("unknown", "advisory"))
        inside = self.run_check(items, FakeSystem(), FakeDig(), requested_view="internal")
        self.assertEqual((inside.findings[1].state, inside.findings[1].severity), ("missing", "blocking"))

    def test_authoritative_blocks_even_when_the_local_resolver_cannot_see_the_name(self) -> None:
        item = expectation(name="api-int.hub.example.test", role="api-int", view="internal", zone="example.test",
                           zone_expected=("192.0.2.10",))
        table = {
            ("example.test", "NS", None): answer("NOERROR", [("example.test", "NS", s) for s in NS], False),
            ("api-int.hub.example.test", "A", "ns1.example.test"): answer("NOERROR", a_records("api-int.hub.example.test", "192.0.2.10"), True),
            ("api-int.hub.example.test", "A", "ns2.example.test"): answer("NOERROR", a_records("api-int.hub.example.test", "192.0.2.77"), True),
        }
        dig = FakeDig(table)
        result = self.run_check([item], FakeSystem(), dig, requested_view="external")
        resolve, auth = result.findings[1], result.findings[2]
        self.assertEqual((resolve.state, resolve.severity), ("unknown", "advisory"))
        self.assertEqual((auth.id, auth.state, auth.severity), ("dns.ex-infra.api-int.hub.example.test.authoritative", "value_mismatch", "blocking"))
        self.assertIn("ns2.example.test", auth.reason)
        self.assertNotIn("ns1.example.test answers", auth.reason)
        self.assertEqual(auth.source, {"repository": auth.source["repository"], "path": "zonefiles/example.test.zone",
                                       "field": "api-int.hub.example.test"})
        self.assertEqual({entry["server"]: entry["state"] for entry in auth.evidence["servers"]},
                         {"ns1.example.test": "match", "ns2.example.test": "differs"})
        self.assertEqual(result.rows[0]["result"], "value_mismatch")
        self.assertEqual(result.rows[0]["authoritative"], ["192.0.2.10", "192.0.2.77"])
        self.assertIn(("api-int.hub.example.test", "A", "ns2.example.test", False), dig.queries)

    def test_wildcard_authoritative_uses_the_probe_label(self) -> None:
        item = expectation(name="*.apps.hub.example.test", role="apps-wildcard", wildcard=True, expected=("192.0.2.11",),
                           zone="example.test", zone_expected=("192.0.2.11",))
        probe = "moc-env-probe-cafe0123.apps.hub.example.test"
        dig = FakeDig({
            ("example.test", "NS", None): answer("NOERROR", [("example.test", "NS", "ns1.example.test")], False),
            (probe, "A", "ns1.example.test"): answer("NOERROR", a_records(probe, "192.0.2.11"), True)})
        result = self.run_check([item], FakeSystem({probe: ok("192.0.2.11")}), dig, requested_view="internal")
        self.assertEqual([f.state for f in result.findings[1:]], ["matches", "matches"])
        self.assertEqual(result.rows[0]["authoritative"], ["192.0.2.11"])

    def test_zone_without_name_servers_is_one_finding(self) -> None:
        items = [expectation(zone="example.test", zone_expected=("192.0.2.10",)),
                 expectation(name="api2.hub.example.test", zone="example.test", zone_expected=("192.0.2.10",), role="r2")]
        system = FakeSystem({item.name: ok("192.0.2.10") for item in items})
        result = self.run_check(items, system, FakeDig({("example.test", "NS", None): answer("SERVFAIL")}), requested_view="internal")
        zone = [f for f in result.findings if f.id == "dns.example.test.ns"]
        self.assertEqual(len(zone), 1)
        self.assertEqual((zone[0].state, zone[0].severity, zone[0].cluster, zone[0].scope), ("unknown", "advisory", None, "environment"))
        self.assertFalse([f for f in result.findings if f.id.endswith(".authoritative")])

    def test_delegation_findings(self) -> None:
        delegation = DelegationExpectation("hcp.example.test", tuple(NS), {"repository": "org/dns", "path": "p", "field": "f"})
        dig = FakeDig({("hcp.example.test", "NS", None): answer("NOERROR", [("hcp.example.test", "NS", s) for s in NS], False)})
        result = self.run_check([], FakeSystem(), dig, [delegation], requested_view="internal")
        found = result.findings[-1]
        self.assertEqual((found.id, found.state, found.scope, found.cluster), ("dns.hcp.example.test.delegation", "matches", "environment", None))
        self.assertEqual(found.evidence["live"], NS)

    def test_row_result_is_the_most_severe_finding(self) -> None:
        item = expectation(zone="example.test", zone_expected=("192.0.2.10",))
        table = {("example.test", "NS", None): answer("NOERROR", [("example.test", "NS", "ns1.example.test")], False),
                 ("api.hub.example.test", "A", "ns1.example.test"): answer("NXDOMAIN", [], True)}
        result = self.run_check([item], FakeSystem({"api.hub.example.test": ok("192.0.2.10")}), FakeDig(table), requested_view="internal")
        self.assertEqual(result.rows[0]["result"], "missing")
        self.assertEqual(result.rows[0]["resolve"], "matches")
        self.assertEqual(result.rows[0]["authoritative_state"], "missing")

    def test_hosted_names_are_compared_in_the_delegated_zone(self) -> None:
        delegation = DelegationExpectation("hcp.example.test", tuple(NS), {"repository": "org/dns", "path": "p", "field": "f"})
        name = "api-external-wl0.hcp.example.test"
        item = expectation(name=name, expected=("203.0.113.5",), cluster="wl0", scope="workload")
        dig = FakeDig({
            ("hcp.example.test", "NS", None): answer("NOERROR", [("hcp.example.test", "NS", s) for s in NS], False),
            (name, "A", "ns1.example.test"): answer("NOERROR", a_records(name, "203.0.113.5"), True),
            (name, "A", "ns2.example.test"): answer("NOERROR", a_records(name, "203.0.113.9"), True)})
        result = self.run_check([item], FakeSystem({name: ok("203.0.113.5")}), dig, [delegation], requested_view="internal")
        auth = next(f for f in result.findings if f.id.endswith(".authoritative"))
        self.assertEqual((auth.state, auth.severity), ("value_mismatch", "blocking"))
        self.assertEqual(auth.source, SOURCE)
        self.assertEqual((auth.evidence["zone"], auth.evidence["zone_origin"]), ("hcp.example.test", "delegated"))
        self.assertIn("the declaration gives 203.0.113.5", auth.reason)
        self.assertNotIn("zonefile", auth.reason)
        # the delegation and the authoritative comparison share one NS lookup
        self.assertEqual([q for q in dig.queries if q[1] == "NS"], [("hcp.example.test", "NS", None, True)])
        self.assertEqual(result.findings[-1].state, "matches")

    def test_names_outside_delegated_zones_or_without_addresses_are_not_compared(self) -> None:
        delegation = DelegationExpectation("hcp.example.test", tuple(NS), {"repository": "org/dns", "path": "p", "field": "f"})
        items = [expectation(name="api.other.example.test", role="a"),
                 expectation(name="s3.wl0.hcp.example.test", expected=(), role="b")]
        system = FakeSystem({item.name: ok("192.0.2.10") for item in items})
        result = self.run_check(items, system, FakeDig(), [delegation], requested_view="internal")
        self.assertFalse([f for f in result.findings if f.id.endswith(".authoritative")])

    def test_cname_published_name_is_not_blocking(self) -> None:
        delegation = DelegationExpectation("hcp.example.test", tuple(NS), {"repository": "org/dns", "path": "p", "field": "f"})
        name = "api-external-wl0.hcp.example.test"
        dig = FakeDig({
            ("hcp.example.test", "NS", None): answer("NOERROR", [("hcp.example.test", "NS", "ns1.example.test")], False),
            (name, "A", "ns1.example.test"): answer("NOERROR", [(name, "CNAME", "lb.example.test")], True)})
        item = expectation(name=name, expected=("203.0.113.5",), cluster="wl0", scope="workload")
        result = self.run_check([item], FakeSystem({name: ok("203.0.113.5")}), dig, [delegation],
                                requested_view="internal")
        auth = next(f for f in result.findings if f.id.endswith(".authoritative"))
        self.assertEqual((auth.state, auth.severity), ("unknown", "advisory"))
        self.assertEqual(auth.evidence["servers"][0]["state"], "cname")
        self.assertEqual(result.rows[0]["result"], "unknown")

    def test_unresolved_row_columns(self) -> None:
        result = self.run_check(hub_items()[:1], FakeSystem(), FakeDig(), requested_view="internal")
        row = result.rows[0]
        self.assertEqual((row["resolved"], row["authoritative"], row["result"]), (None, None, "missing"))


if __name__ == "__main__":
    unittest.main()
