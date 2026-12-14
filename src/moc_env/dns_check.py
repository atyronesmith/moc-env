"""Compare declared DNS names with live answers and build `Finding`s.

This is the only module that calls the resolvers (see AGENTS.md). Resolvers
are injected, so everything here runs without network access.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Any

from .dns_expected import DelegationExpectation, Expectation, attach_delegated_zone
from .dns_resolver import Dig, DigAnswer, Lookup, Resolver
from .findings import Finding
from .repositories import MOC_DNS_REPOSITORY

WORKERS = 8
RESOLVE = "DNS resolution"
AUTHORITATIVE = "DNS authoritative answer"
DELEGATION = "DNS delegation"
VIEW = "DNS view"
SEVERITY_ORDER = {"blocking": 0, "advisory": 1, "info": 2}
DEFAULT_PROBE = lambda: secrets.token_hex(4)  # noqa: E731


@dataclass(frozen=True)
class ViewDetection:
    view: str                       # the view used to classify: "internal" | "external"
    detected: str                   # "internal" | "external" | "unknown" | "forced"
    canary: str | None
    status: str | None              # the canary lookup status
    finding: Finding


def visible(view: str, expectation_view: str) -> bool:
    """The internal view sees everything; the external view sees external and `any` names."""
    return view == "internal" or expectation_view in ("external", "any")


def canary_name(expectations: Sequence[Expectation], override: str | None = None) -> str | None:
    if override:
        return override
    return next((item.name for item in expectations if item.scope == "hub" and item.role == "api-int"), None)


def detect_view(requested: str, canary: str | None, system: Resolver) -> ViewDetection:
    def finding(state: str, reason: str, evidence: dict[str, Any]) -> Finding:
        return Finding(id="dns.view", check=VIEW, scope="environment", cluster=None, state=state,
                       severity="info", reason=reason, evidence=evidence)

    if requested != "auto":
        return ViewDetection(requested, "forced", canary, None, finding(
            "requested", f"view forced to {requested} with --view; no canary lookup", {"view": requested, "forced": True}))
    if canary is None:
        return ViewDetection("external", "unknown", None, None, finding(
            "unknown", "no canary name is declared; treating this machine as external", {"view": "external", "forced": False}))
    lookup = system.addresses(canary)
    evidence = {"canary": canary, "canary_status": lookup.status, "forced": False}
    if lookup.status == "ok":
        return ViewDetection("internal", "internal", canary, lookup.status, finding(
            "matches", f"internal view: canary {canary} resolved", {**evidence, "view": "internal"}))
    if lookup.status in ("nxdomain", "no_data"):
        return ViewDetection("external", "external", canary, lookup.status, finding(
            "matches", f"external view: canary {canary} did not resolve ({lookup.status})", {**evidence, "view": "external"}))
    return ViewDetection("external", "unknown", canary, lookup.status, finding(
        "unknown", f"view unknown: canary {canary} lookup {lookup.status}; treating this machine as external",
        {**evidence, "view": "external", "detail": lookup.detail}))


def classify_resolve(expectation: Expectation, lookup: Lookup, view: str) -> tuple[str, str, str, str | None]:
    """(state, severity, reason, next_action) for one resolution result."""
    name = expectation.name
    if lookup.status == "ok":
        resolved, wanted = set(lookup.addresses), set(expectation.expected)
        shown = ", ".join(lookup.addresses)
        if not wanted:
            return "matches", "info", f"{name} resolves to {shown}; no address is declared to compare", None
        absent = sorted(wanted - resolved)
        if absent:
            return ("value_mismatch", "blocking",
                    f"{name} resolves to {shown}, but the declaration gives {', '.join(sorted(wanted))}",
                    f"Compare {name} with its declaration in {expectation.source.get('repository')}; "
                    "fix the record or the declared address")
        extra = sorted(resolved - wanted)
        if extra:
            return "value_mismatch", "advisory", f"{name} also resolves to {', '.join(extra)}, which is not declared", None
        return "matches", "info", f"{name} resolves to the declared {shown}", None
    if lookup.status in ("nxdomain", "no_data"):
        if visible(view, expectation.view):
            return ("missing", "blocking", f"{name} does not resolve ({lookup.status})",
                    f"Publish {name}, or fix its declaration in {expectation.source.get('repository')}")
        return ("unknown", "advisory",
                f"{name} is not visible from this resolver (internal name, {view} view); "
                "rerun on the VPN or with --view internal", None)
    return "unreachable", "advisory", f"{name} lookup failed ({lookup.status}): {lookup.detail or 'no detail'}", None


def _probe_name(expectation: Expectation, probe: str) -> str:
    return f"{probe}.{expectation.suffix}" if expectation.wildcard else expectation.name


def _servers(answer: DigAnswer) -> list[str]:
    return sorted({data.lower() for owner, kind, data in answer.records if kind == "NS"})


def _address(value: str) -> str:
    """dig text as a canonical address, so `2001:DB8:0::1` and `2001:db8::1` compare equal."""
    try:
        return str(ip_address(value))
    except ValueError:
        return value


@dataclass(frozen=True)
class ServerResult:
    server: str
    state: str                      # "match" | "differs" | "nxdomain" | "cname" | "unavailable"
    addresses: tuple[str, ...]
    rcode: str
    detail: str


def classify_authoritative(expectation: Expectation, answers: dict[str, list[DigAnswer]]) -> tuple[
        str, str, str, str | None, list[ServerResult]]:
    """Compare every name server's authoritative answer with the zonefile or, in a delegated zone, the declaration."""
    wanted = set(expectation.zone_expected)
    zonefile = expectation.zone_origin == "zonefile"
    label = "the zonefile" if zonefile else "the declaration"
    results: list[ServerResult] = []
    for server, parts in sorted(answers.items()):
        addresses = tuple(sorted({_address(data) for answer in parts for owner, kind, data in answer.records
                                  if kind in ("A", "AAAA")}))
        aliases = tuple(sorted({data for answer in parts for owner, kind, data in answer.records
                                if kind == "CNAME"}))
        first = parts[0]
        failed = next((answer for answer in parts if answer.rcode not in ("NOERROR", "NXDOMAIN")), None)
        if failed is not None:
            results.append(ServerResult(server, "unavailable", (), failed.rcode, failed.detail or failed.rcode))
        elif not all(answer.authoritative for answer in parts):
            results.append(ServerResult(server, "unavailable", addresses, first.rcode, "answered without the authoritative flag"))
        elif first.rcode == "NXDOMAIN":
            results.append(ServerResult(server, "nxdomain", (), "NXDOMAIN", "NXDOMAIN"))
        elif not addresses and aliases:
            # A CNAME is a legitimate publication; an authoritative server returns
            # only the alias, so its target's address is left to the resolver.
            results.append(ServerResult(server, "cname", (), "NOERROR", f"answers a CNAME to {', '.join(aliases)}"))
        elif set(addresses) == wanted:
            results.append(ServerResult(server, "match", addresses, "NOERROR", "matches"))
        else:
            results.append(ServerResult(server, "differs", addresses, "NOERROR",
                                        f"answers {', '.join(addresses) or 'no addresses'}"))
    name = expectation.name
    declared = ", ".join(sorted(wanted))
    differing = [item for item in results if item.state in ("differs", "nxdomain")]
    unavailable = [item for item in results if item.state == "unavailable"]
    aliased = [item for item in results if item.state == "cname"]
    matching = [item for item in results if item.state == "match"]
    if differing:
        state = "missing" if all(item.state == "nxdomain" for item in differing) else "value_mismatch"
        names = "; ".join(f"{item.server} {item.detail}" for item in differing)
        servers = ", ".join(item.server for item in differing)
        cause = ("zonefile change not published, or a name server is stale" if zonefile
                 else "record not published to the delegated zone, or a name server is stale")
        action = (f"Check that the {expectation.zone} zonefile change was published to {servers}" if zonefile
                  else f"Check the publisher of {name} (the hosted cluster's DNS records) and the {expectation.zone} "
                       f"zone on {servers}")
        return (state, "blocking", f"{name}: {label} gives {declared} but {names} ({cause})", action, results)
    if matching and not unavailable and not aliased:
        return "matches", "info", f"{name}: every name server answers {declared}, as {label} gives", None, results
    if matching:
        names = ", ".join(item.server for item in (*unavailable, *aliased))
        return ("partial", "advisory",
                f"{name}: {len(matching)} of {len(results)} name servers match {label}; {names} could not be compared", None, results)
    if aliased:
        # The zone publishes an alias instead of the declared address. Resolution
        # follows it, so this is advisory: the address itself was not compared.
        names = "; ".join(f"{item.server} {item.detail}" for item in (*aliased, *unavailable))
        return ("unknown", "advisory",
                f"{name}: {label} gives {declared}, but {names}; the address was not compared", None, results)
    unreachable = any(item.rcode in ("TIMEOUT", "ERROR") for item in unavailable)
    names = ", ".join(f"{item.server} ({item.detail})" for item in unavailable)
    return ("unreachable" if unreachable else "unknown", "advisory",
            f"{name}: no name server gave an authoritative answer: {names}", None, results)


def classify_delegation(expectation: DelegationExpectation, answer: DigAnswer, view: str) -> tuple[
        str, str, str, str | None, list[str]]:
    live = _servers(answer)
    zone = expectation.zone
    if answer.rcode in ("TIMEOUT", "ERROR", "SERVFAIL", "REFUSED"):
        return "unreachable", "advisory", f"NS lookup for {zone} failed ({answer.rcode})", None, live
    declared = sorted(expectation.nameservers)
    if not live:
        if not visible(view, expectation.view):
            return ("unknown", "advisory",
                    f"{zone} returns no NS from this resolver (internal zone, {view} view); "
                    "rerun on the VPN or with --view internal", None, live)
        return ("missing", "blocking", f"{zone} is declared as delegated but returns no NS records",
                f"Publish the {zone} delegation declared in {expectation.source['repository']}", live)
    if not declared:
        return ("unknown", "advisory",
                f"{zone} is delegated in {expectation.source['repository']} without literal name servers to compare; "
                f"live NS: {', '.join(live)}", None, live)
    if live == declared:
        return "matches", "info", f"{zone} delegates to the declared {', '.join(live)}", None, live
    return ("value_mismatch", "blocking",
            f"{zone} delegates to {', '.join(live)}; the declaration gives {', '.join(declared)}",
            f"Update the {zone} delegation in {expectation.source['repository']} or at the registrar", live)


@dataclass(frozen=True)
class DnsCheckResult:
    view: ViewDetection
    findings: tuple[Finding, ...]
    rows: tuple[dict[str, Any], ...]


def _worst(findings: Sequence[Finding]) -> Finding:
    return min(findings, key=lambda item: SEVERITY_ORDER[item.severity])


def run_dns_check(expectations: Sequence[Expectation], delegations: Sequence[DelegationExpectation], *,
                  system: Resolver, dig: Dig, requested_view: str = "auto", canary: str | None = None,
                  probe_token: Callable[[], str] | None = None) -> DnsCheckResult:
    detection = detect_view(requested_view, canary_name(expectations, canary), system)
    view = detection.view
    probe = f"moc-env-probe-{(probe_token or DEFAULT_PROBE)()}"
    delegated_zones = [item.zone for item in delegations]
    expectations = [attach_delegated_zone(item, delegated_zones) for item in expectations]
    zones = sorted({item.zone for item in expectations if item.zone})
    ns_zones = sorted({*zones, *delegated_zones})

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        ns_answers = dict(zip(ns_zones, pool.map(lambda zone: dig.query(zone, "NS", None), ns_zones)))
        servers = {zone: _servers(answer) for zone, answer in ns_answers.items()}

        def authoritative(expectation: Expectation) -> dict[str, list[DigAnswer]]:
            query = _probe_name(expectation, probe)
            types = ("A", "AAAA") if any(":" in address for address in expectation.zone_expected) else ("A",)
            return {server: [dig.query(query, rtype, server, recurse=False) for rtype in types]
                    for server in servers[expectation.zone or ""]}

        def one(expectation: Expectation) -> tuple[Finding, Finding | None, dict[str, Any]]:
            query = _probe_name(expectation, probe)
            lookup = system.addresses(query)
            state, severity, reason, action = classify_resolve(expectation, lookup, view)
            evidence: dict[str, Any] = {
                "expected": list(expectation.expected), "resolved": list(lookup.addresses),
                "lookup": lookup.status, "queried": query, "view": view, "expectation_view": expectation.view}
            if lookup.detail:
                evidence["detail"] = lookup.detail
            if lookup.status != "ok":
                explained = dig.query(query, "A", None)
                evidence.update({"dig_rcode": explained.rcode, "server": explained.server})
            resolve = Finding(id=f"dns.{expectation.cluster}.{expectation.name}.resolve", check=RESOLVE,
                              scope=expectation.scope, cluster=expectation.cluster, state=state, severity=severity,
                              reason=reason, evidence=evidence, next_action=action, source=expectation.source)
            auth: Finding | None = None
            auth_addresses: tuple[str, ...] | None = None
            if expectation.zone:
                source = ({"repository": MOC_DNS_REPOSITORY, "path": expectation.zone_path or "", "field": expectation.name}
                          if expectation.zone_origin == "zonefile" else expectation.source)
                if servers[expectation.zone]:
                    answers = authoritative(expectation)
                    a_state, a_severity, a_reason, a_action, results = classify_authoritative(expectation, answers)
                    seen = {address for item in results if item.state != "unavailable" for address in item.addresses}
                    auth_addresses = tuple(sorted(seen))
                    auth = Finding(
                        id=f"dns.{expectation.cluster}.{expectation.name}.authoritative", check=AUTHORITATIVE,
                        scope=expectation.scope, cluster=expectation.cluster, state=a_state, severity=a_severity,
                        reason=a_reason, next_action=a_action, source=source,
                        evidence={"expected": list(expectation.zone_expected), "queried": query, "view": view,
                                  "zone": expectation.zone, "zone_origin": expectation.zone_origin,
                                  "servers": [{"server": item.server, "state": item.state, "rcode": item.rcode,
                                               "addresses": list(item.addresses), "detail": item.detail}
                                              for item in results]})
            shown = _worst([resolve, auth] if auth else [resolve])
            row = {"cluster": expectation.cluster, "name": expectation.name, "role": expectation.role,
                   "expected": list(expectation.expected), "resolved": list(lookup.addresses) if lookup.status == "ok" else None,
                   "authoritative": list(auth_addresses) if auth_addresses else None,
                   "result": shown.state, "resolve": resolve.state,
                   "authoritative_state": auth.state if auth else None, "view": expectation.view}
            return resolve, auth, row

        outcomes = list(pool.map(one, expectations))

        def delegated(expectation: DelegationExpectation) -> Finding:
            answer = ns_answers[expectation.zone]
            state, severity, reason, action, live = classify_delegation(expectation, answer, view)
            return Finding(id=f"dns.{expectation.zone}.delegation", check=DELEGATION, scope="environment",
                           cluster=None, state=state, severity=severity, reason=reason, next_action=action,
                           source=expectation.source,
                           evidence={"expected": list(expectation.nameservers), "live": live,
                                     "dig_rcode": answer.rcode, "server": answer.server, "view": view})

        delegation_findings = list(pool.map(delegated, delegations))

    findings = [detection.finding]
    zonefile_zones = {item.zone for item in expectations if item.zone_origin == "zonefile"}
    for zone in zones:
        if not servers[zone]:
            findings.append(Finding(
                id=f"dns.{zone}.ns", check=AUTHORITATIVE, scope="environment", cluster=None, state="unknown",
                severity="advisory",
                source={"repository": MOC_DNS_REPOSITORY, "field": f"NS {zone}"} if zone in zonefile_zones else None,
                reason=f"no name servers found for zone {zone} ({ns_answers[zone].rcode}); "
                       "authoritative answers were not compared"))
    rows = []
    for resolve, auth, row in sorted(outcomes, key=lambda item: (item[2]["cluster"], item[2]["name"], item[2]["role"])):
        findings.append(resolve)
        if auth is not None:
            findings.append(auth)
        rows.append(row)
    findings.extend(sorted(delegation_findings, key=lambda item: item.id))
    return DnsCheckResult(detection, tuple(findings), tuple(rows))
