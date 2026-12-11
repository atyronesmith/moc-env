"""The shared finding model: one shape, JSON envelope, exit rule, and renderer for every command."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from .model import CheckResult

SCHEMA = "moc-env/v1"
SCOPES = ("hub", "workload", "environment")
SEVERITIES = ("blocking", "advisory", "info")
# The states status checks already use, plus `unreachable` for live reads.
STATES = ("requested", "missing", "partial", "unknown", "pr_open", "pr_merged", "declared_in_main",
        "blocked", "value_mismatch", "not_applicable", "matches", "unreachable")
FAIL_ON = ("blocking", "advisory", "never")


@dataclass(frozen=True)
class Finding:
    """One result about one cluster or environment. These fields are frozen within v1."""

    id: str
    check: str
    scope: str
    cluster: str | None
    state: str
    severity: str
    reason: str
    evidence: dict[str, Any] = field(default_factory=dict)
    next_action: str | None = None
    source: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_check(cls, check: CheckResult) -> Finding:
        return cls(
            id=check.id, check=check.check,
            scope="environment" if check.scope == "shared" else check.scope,
            cluster=check.cluster, state=check.state, severity=check.severity, reason=check.reason,
            evidence=check.evidence, next_action=check.next_action,
            source={"repository": check.repository, "path": check.path, "ref": check.ref}
            if check.repository else None)


def now_iso(clock: Any = None) -> str:
    moment = clock() if clock else datetime.now(timezone.utc)
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def envelope(command: str, findings: Sequence[Finding], *, generated_at: str | None = None,
            **extra: Any) -> dict[str, Any]:
    counts: dict[str, dict[str, int]] = {"severity": {}, "state": {}}
    for finding in findings:
        for key, value in (("severity", finding.severity), ("state", finding.state)):
            counts[key][value] = counts[key].get(value, 0) + 1
    return {
        "schema": SCHEMA, "command": command, "generated_at": generated_at or now_iso(),
        "finding_counts": {"total": len(findings), "severity": dict(sorted(counts["severity"].items())),
                        "state": dict(sorted(counts["state"].items()))},
        "findings": [finding.to_dict() for finding in findings],
        **extra,
    }


def fail_on_exit(findings: Iterable[Any], fail_on: str) -> int:
    """Exit 1 when a finding is at or above `fail_on`, ignoring deferred checks.

    Deferred checks are excluded from the report state and severity counts, so
    they must not turn a "no gaps" run into exit 1.
    """
    severities = {"blocking": {"blocking"}, "advisory": {"blocking", "advisory"}}.get(fail_on, set())
    return int(any(item.severity in severities for item in findings if not getattr(item, "deferred", False)))


def render_findings(findings: Sequence[Finding], format: str = "text", heading: int = 2) -> str:
    """Findings grouped by cluster: one line per blocking/advisory finding, info collapsed to a count."""
    if format not in ("text", "markdown"):
        raise ValueError(f"unsupported findings format: {format}")
    markdown = format == "markdown"
    groups: dict[str, list[Finding]] = {}
    for finding in findings:
        groups.setdefault(finding.cluster or "(environment)", []).append(finding)
    lines: list[str] = []
    for cluster, items in groups.items():
        lines.extend([f"{'#' * heading} {cluster}" if markdown else cluster, ""])
        for item in items:
            if item.severity != "info":
                line = f"{item.severity} {item.check} | {item.reason}"
                lines.append(f"- {line}" if markdown else f"  {line}")
        quiet = sum(item.severity == "info" for item in items)
        if quiet:
            note = f"{quiet} info finding{'s' if quiet != 1 else ''}"
            lines.append(f"- {note}" if markdown else f"  {note}")
        lines.append("")
    if not findings:
        lines = ["No findings.", ""]
    return "\n".join(lines).rstrip() + "\n"
