"""The `dns-check` command: do the declared DNS names resolve to the declared addresses?"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .checks import Clock, list_environments
from .cli_support import (ALL_WORKLOADS, add_credential_arguments, add_fail_on_argument, add_format_argument,
                          add_output, parse_repository_refs, print_unknown_environment, resolve_output_format,
                          resolve_workload_argument, write_output)
from .completion import mark_environment_argument, mark_workload_argument
from .dns_check import AUTHORITATIVE, DELEGATION, DnsCheckResult, ViewDetection, canary_name, run_dns_check
from .dns_expected import build_expectations, delegation_expectations, read_dns_inputs
from .dns_resolver import DIG_MISSING, DigResolver, SystemResolver, find_dig
from .findings import Finding, envelope, fail_on_exit, now_iso, render_findings
from .github import GitHubError, RateLimitError
from .model import Environment
from .observed import discover_workload_clusters
from .registry import EnvironmentRegistry
from .report import REPORT_TEXT_WIDTH, markdown_table, report_text_width
from .repositories import short_name
from .text_table import append_text_table

VIEWS = ("auto", "internal", "external")
DEFAULT_DNS_TIMEOUT = 3.0
FORMATS = ("text", "markdown", "json")


def configure_dns_check(parser: argparse.ArgumentParser) -> None:
    mark_environment_argument(parser.add_argument("environment", help="Environment name, such as oac-prod"))
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--hub", action="store_true", help="Check only the hub cluster's names")
    mark_workload_argument(scope.add_argument(
        "--workload", nargs="?", const=ALL_WORKLOADS, metavar="NAME",
        help="Check only workload-cluster names; name one workload, such as workload1, or omit NAME for all"))
    parser.add_argument("--view", choices=VIEWS, default="auto",
                        help="Which DNS view this machine has: detect it with a canary lookup (auto), or force it")
    parser.add_argument("--ref", action="append", default=[], metavar="REPO=REF",
                        help="Read declarations from a branch or pull-request head, for example "
                             "--ref moc-dns=pull/42/head (repeatable)")
    parser.add_argument("--dns-timeout", type=float, default=DEFAULT_DNS_TIMEOUT, metavar="SECONDS",
                        help=f"Timeout per DNS query in seconds (default: {DEFAULT_DNS_TIMEOUT:g})")
    parser.add_argument("--details", action="store_true",
                        help="Add zone name servers, per-server answers and delegations to text output "
                             "(JSON always has them)")
    add_format_argument(parser, FORMATS)
    add_fail_on_argument(parser, "blocking")
    add_output(parser, "Write the report to this file instead of stdout", infers_format=True)
    add_credential_arguments(parser)


def _origin(finding: Finding) -> str:
    return "moc-dns zonefile" if finding.evidence.get("zone_origin", "zonefile") == "zonefile" else "delegated zone"


def _zone_groups(findings: tuple[Finding, ...]) -> dict[str, list[Finding]]:
    """The authoritative findings grouped by the zone they were compared in."""
    zones: dict[str, list[Finding]] = {}
    for item in findings:
        if item.check == AUTHORITATIVE and "zone" in item.evidence:
            zones.setdefault(item.evidence["zone"], []).append(item)
    return zones


def _zone_label(finding: Finding) -> str:
    return finding.id.removeprefix(f"dns.{finding.cluster}.").removesuffix(".authoritative")


def _zone_servers(items: list[Finding]) -> list[str]:
    return sorted({entry["server"] for item in items for entry in item.evidence["servers"]})


def _zone_rows(items: list[Finding]) -> list[list[str]]:
    rows = []
    for item in items:
        entries = item.evidence["servers"]
        agree = sum(entry["state"] == "match" for entry in entries)
        rows.append([_zone_label(item), ", ".join(item.evidence["expected"]), f"{agree}/{len(entries)}", item.state])
    return rows


def _zone_notes(items: list[Finding]) -> list[str]:
    return [f"{_zone_label(item)}: {entry['server']} {entry['detail']}"
            for item in items for entry in item.evidence["servers"] if entry["state"] != "match"]


def _missing_ns(findings: tuple[Finding, ...]) -> list[Finding]:
    return [item for item in findings if item.id.endswith(".ns") and item.check == AUTHORITATIVE]


def _delegations(findings: tuple[Finding, ...]) -> list[Finding]:
    return [item for item in findings if item.check == DELEGATION and "live" in item.evidence]


def _delegation_zone(finding: Finding) -> str:
    return finding.id.removeprefix("dns.").removesuffix(".delegation")


ZONE_HEADERS = ["Name", "Expected", "Servers agreeing", "Result"]


def render_details(findings: tuple[Finding, ...], width: int) -> list[str]:
    """Zones with their name servers and per-name agreement, then delegations, from the findings' evidence."""
    zones = _zone_groups(findings)
    missing_ns = _missing_ns(findings)
    lines = ["Zones"]
    for zone, items in sorted(zones.items()):
        # One zone can hold both zonefile-declared and delegated-zone names.
        origin = " and ".join(sorted({_origin(item) for item in items}))
        lines.extend([f"  {zone} ({origin})", f"    Name servers: {', '.join(_zone_servers(items))}"])
        append_text_table(lines, ZONE_HEADERS, _zone_rows(items), indent=4, max_width=width, wrap=False)
        notes = _zone_notes(items)
        if notes:
            lines.extend(f"    {note}" for note in notes)
            lines.append("")
    lines.extend(f"  {item.reason}" for item in missing_ns)
    if not zones and not missing_ns:
        lines.append("  No authoritative comparisons were made.")
    delegations = _delegations(findings)
    if delegations:
        lines.extend(["Delegations"] if lines[-1] == "" else ["", "Delegations"])
        for item in delegations:
            lines.extend([f"  {_delegation_zone(item)}: {item.state}",
                          f"    Declared: {', '.join(item.evidence['expected']) or '(not literal)'}",
                          f"    Live:     {', '.join(item.evidence['live']) or '(none)'}"])
    return [*lines, ""]


def render_details_markdown(findings: tuple[Finding, ...]) -> list[str]:
    """The same zone and delegation detail as `render_details`, as Markdown."""
    zones = _zone_groups(findings)
    missing_ns = _missing_ns(findings)
    lines = ["## Zones", ""]
    for zone, items in sorted(zones.items()):
        origin = " and ".join(sorted({_origin(item) for item in items}))
        lines.extend([f"### {zone} ({origin})", "", f"Name servers: {', '.join(_zone_servers(items))}", ""])
        lines.extend(markdown_table(ZONE_HEADERS, _zone_rows(items)))
        notes = _zone_notes(items)
        if notes:
            lines.extend(f"- {note}" for note in notes)
            lines.append("")
    lines.extend(f"- {item.reason}" for item in missing_ns)
    if not zones and not missing_ns:
        lines.extend(["No authoritative comparisons were made.", ""])
    delegations = _delegations(findings)
    if delegations:
        lines.extend(["## Delegations", ""])
        for item in delegations:
            lines.extend([f"### {_delegation_zone(item)}: {item.state}", "",
                          f"Declared: {', '.join(item.evidence['expected']) or '(not literal)'}", "",
                          f"Live: {', '.join(item.evidence['live']) or '(none)'}", ""])
    return lines


def describe_view(detection: ViewDetection) -> str:
    if detection.detected == "forced":
        return f"view: {detection.view} (forced)"
    if detection.canary is None:
        return f"view: {detection.view} (no canary)"
    if detection.detected == "internal":
        return f"view: internal, canary {detection.canary} resolved"
    if detection.detected == "external":
        return f"view: external, canary {detection.canary} did not resolve"
    return f"view: {detection.view} (unknown: canary {detection.canary} lookup {detection.status})"


def ref_notes(refs: dict[str, str]) -> list[str]:
    return [f"Declarations from {short_name(repository)}@{ref} (not main)"
            for repository, ref in sorted(refs.items()) if ref != "main"]


def _cell(values: Any, empty: str = "-") -> str:
    return ", ".join(values) if values else empty


def render_text(environment: str, result: DnsCheckResult, generated_at: str, refs: dict[str, str],
                width: int, details: bool = False) -> str:
    lines = [f"DNS check: {environment} ({describe_view(result.view)})",
             f"Results reflect this machine's resolver at {generated_at}."]
    notes = ref_notes(refs)
    if notes:
        lines.extend(f"{note}; a mismatch may be a pending change, not drift." for note in notes)
    lines.append("")
    clusters: dict[str, list[list[str]]] = {}
    for row in result.rows:
        clusters.setdefault(row["cluster"], []).append(
            [row["name"], _cell(row["expected"], "(any)"), _cell(row["resolved"]),
             _cell(row["authoritative"]), row["result"]])
    # DNS names and addresses are unreadable when broken mid-token, so the
    # table keeps natural widths and lets the terminal handle overflow.
    for cluster, rows in clusters.items():
        lines.append(cluster)
        append_text_table(lines, ["Name", "Expected", "Resolved", "Authoritative", "Result"],
                          rows, max_width=width, wrap=False)
    if not clusters:
        lines.extend(["No DNS names are declared for this scope.", ""])
    if details:
        lines.extend(render_details(result.findings, width))
    lines.append(render_findings([item for item in result.findings if item.id != "dns.view"]).rstrip("\n"))
    return "\n".join(lines).rstrip() + "\n"


def render_markdown(environment: str, result: DnsCheckResult, generated_at: str, refs: dict[str, str],
                    details: bool = False) -> str:
    """The text report as Markdown: one table per cluster, then details and findings."""
    view = describe_view(result.view).removeprefix("view: ")
    lines = [f"# DNS check: {environment}", "",
             f"**View:** {view}",
             f"Results reflect this machine's resolver at {generated_at}."]
    notes = ref_notes(refs)
    if notes:
        lines.extend(f"{note}; a mismatch may be a pending change, not drift." for note in notes)
    lines.append("")
    clusters: dict[str, list[list[str]]] = {}
    for row in result.rows:
        clusters.setdefault(row["cluster"], []).append(
            [row["name"], _cell(row["expected"], "(any)"), _cell(row["resolved"]),
             _cell(row["authoritative"]), row["result"]])
    for cluster, rows in clusters.items():
        lines.extend([f"## {cluster}", ""])
        lines.extend(markdown_table(["Name", "Expected", "Resolved", "Authoritative", "Result"], rows))
    if not clusters:
        lines.extend(["No DNS names are declared for this scope.", ""])
    if details:
        lines.extend(render_details_markdown(result.findings))
    lines.extend(["## Findings", "",
                  render_findings([item for item in result.findings if item.id != "dns.view"],
                                  "markdown", heading=3).rstrip("\n")])
    return "\n".join(lines).rstrip() + "\n"


def _scopes(args: argparse.Namespace) -> tuple[str, ...]:
    if args.hub:
        return ("hub",)
    if args.workload is not None:
        return ("workload",)
    return ("hub", "workload")


def dns_check_handler(args: argparse.Namespace, registry: EnvironmentRegistry | None = None,
                      clock: Clock | None = None, **_context: Any) -> int:
    from .cli import _new_github_client, _resolve_github_token

    args.format = resolve_output_format(args, default="text", supported=FORMATS)
    if args.dns_timeout <= 0:
        args.parser.error("--dns-timeout must be greater than zero")
    dig_path = find_dig()
    if dig_path is None:
        print(DIG_MISSING, file=sys.stderr)
        return 2
    registry = registry or EnvironmentRegistry.load()
    refs = parse_repository_refs(args)
    scopes = _scopes(args)
    environment = Environment(name=args.environment)
    try:
        client = _new_github_client(args, _resolve_github_token(args), refs)
        rows = list_environments(client, registry)
        known = sorted({row["environment"] for row in rows if row["type"] == "hub"})
        if args.environment not in known:
            print_unknown_environment(args.environment, known)
            return 2
        workloads = list(discover_workload_clusters(client, environment))
        if args.workload not in (None, ALL_WORKLOADS):
            try:
                workloads = [resolve_workload_argument(args.environment, args.workload, workloads)]
            except ValueError:
                return 2
        else:
            workloads = [name for name in workloads if name not in registry.test_clusters]
        inputs = read_dns_inputs(client, environment.infra_cluster, tuple(workloads),
                                 read_delegations="workload" in scopes)
        everything = build_expectations(inputs)
        selected = build_expectations(inputs, scopes)
        sources = client.sources()
    except (GitHubError, RateLimitError) as exc:
        print(f"moc-env: {exc}", file=sys.stderr)
        return 2
    canary = canary_name(everything.expectations, registry.dns_canary(args.environment))
    dig = DigResolver(dig_path, args.dns_timeout)
    result = run_dns_check(
        selected.expectations,
        delegation_expectations(inputs) if "workload" in scopes else (),
        system=SystemResolver(args.dns_timeout), dig=dig, requested_view=args.view, canary=canary)
    inputs_findings: list[Finding] = [*selected.findings]
    if inputs.zone_error:
        inputs_findings.append(Finding(
            id="dns.zonefiles", check="DNS authoritative answer", scope="environment", cluster=None,
            state="unknown", severity="advisory", reason=inputs.zone_error))
    if "workload" in scopes and inputs.delegation_error:
        inputs_findings.append(Finding(
            id="dns.delegations", check="DNS delegation", scope="environment", cluster=None,
            state="unknown", severity="advisory", reason=inputs.delegation_error))
    findings = [result.findings[0], *inputs_findings, *result.findings[1:]]
    result = DnsCheckResult(result.view, tuple(findings), result.rows)
    generated_at = now_iso(clock)
    if args.format == "json":
        rendered = json.dumps(envelope("dns-check", findings, generated_at=generated_at, dns={
            "environment": args.environment, "view": result.view.view, "detected": result.view.detected,
            "canary": result.view.canary, "refs": {short_name(repo): ref for repo, ref in sorted(refs.items())},
            "dig": {"path": dig_path, "version": dig.version()}, "results": list(result.rows),
        }, sources=sources), indent=2, sort_keys=True) + "\n"
    elif args.format == "markdown":
        rendered = render_markdown(args.environment, result, generated_at, refs, details=args.details)
    else:
        rendered = render_text(args.environment, result, generated_at, refs,
                               REPORT_TEXT_WIDTH if args.output else report_text_width(default=REPORT_TEXT_WIDTH),
                               details=args.details)
    code = write_output(args, rendered, f"{args.format} DNS report")
    return code or fail_on_exit(findings, args.fail_on)
