"""Cluster-health checks over a LiveSource. Pure functions: no oc, no GitHub, one kind list each."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .findings import Finding
from .live_source import LiveSource

CLUSTER_VERSIONS = "clusterversions.config.openshift.io"
CLUSTER_OPERATORS = "clusteroperators.config.openshift.io"
APPLICATIONS = "applications.argoproj.io"
CERTIFICATES = "certificates.cert-manager.io"
KINDS = {
    "cluster_version": (CLUSTER_VERSIONS,),
    "cluster_operators": (CLUSTER_OPERATORS,),
    "argo_applications": (APPLICATIONS,),
    "certificates": (CERTIFICATES,),
}
CERTIFICATE_BLOCKING_DAYS = 7
CERTIFICATE_ADVISORY_DAYS = 30
MAX_UPDATES_LISTED = 5
MAX_MESSAGE = 300
RECAPTURE = "snapshot predates status capture; recapture"


def required_kinds() -> tuple[str, ...]:
    return tuple(sorted({kind for kinds in KINDS.values() for kind in kinds}))


def _short(text: Any) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= MAX_MESSAGE else text[:MAX_MESSAGE - 3] + "..."


def _condition(obj: dict[str, Any], type: str) -> dict[str, Any]:
    conditions = (obj.get("status") or {}).get("conditions") or []
    return next((item for item in conditions if item.get("type") == type), {})


def _detail(condition: dict[str, Any]) -> str:
    return ": ".join(filter(None, (condition.get("reason"), _short(condition.get("message")))))


def _parse(value: Any) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _name(obj: dict[str, Any]) -> tuple[str, str]:
    metadata = obj.get("metadata") or {}
    return metadata.get("namespace") or "", metadata.get("name") or "unnamed"


class _Check:
    """Finding construction and the read/unreadable/predates handling shared by every check."""

    def __init__(self, source: LiveSource, key: str, scope: str, cluster: str | None, name: str):
        self.source, self.key, self.scope, self.cluster, self.name = source, key, scope, cluster, name

    def finding(self, suffix: str, check: str, state: str, severity: str, reason: str,
                **evidence: Any) -> Finding:
        return Finding(id=f"live.{self.name}" + (f".{suffix}" if suffix else ""), check=check,
                    scope=self.scope, cluster=self.cluster, state=state, severity=severity,
                    reason=reason, evidence=evidence, source={"live": self.key})

    def read(self, label: str, predates: Any) -> tuple[list[dict[str, Any]], list[Finding]]:
        """Items to evaluate, or the one finding that explains why there are none."""
        if self.key not in self.source.resources:
            return [], [self.finding("", label, "unknown", "info", f"{self.key} not captured; recapture")]
        items, error = self.source.read(self.key)
        if items is None:
            return [], [self.finding("", label, "unknown", "advisory", error)]
        if any(predates(item) for item in items):
            return [], [self.finding("", label, "unknown", "info", RECAPTURE)]
        return items, []


def _version_key(version: str) -> tuple[Any, ...]:
    return tuple((0, int(part)) if part.isdigit() else (1, part) for part in version.replace("-", ".").split("."))


def cluster_version(source: LiveSource, scope: str, cluster: str | None) -> list[Finding]:
    check = _Check(source, CLUSTER_VERSIONS, scope, cluster, "clusterversion")
    items, problem = check.read("ClusterVersion", lambda obj: "conditions" not in (obj.get("status") or {}))
    if not items:
        return problem
    findings: list[Finding] = []
    for obj in items:
        name = _name(obj)[1]
        status = obj.get("status") or {}
        version = (status.get("desired") or {}).get("version")
        title = f"ClusterVersion {name}"
        failing, available, progressing = (_condition(obj, kind) for kind in ("Failing", "Available", "Progressing"))
        start = len(findings)
        if failing.get("status") == "True":
            findings.append(check.finding(f"{name}.failing", title, "value_mismatch", "blocking",
                                        f"Failing: {_detail(failing)}", version=version))
        if available.get("status") == "False":
            findings.append(check.finding(f"{name}.available", title, "value_mismatch", "blocking",
                                        f"Not available: {_detail(available)}", version=version))
        if progressing.get("status") == "True":
            findings.append(check.finding(f"{name}.progressing", title, "partial", "info",
                                        f"Upgrade in progress to {version}: {_detail(progressing)}", version=version))
        updates = sorted({u["version"] for u in status.get("availableUpdates") or [] if u.get("version")},
                        key=_version_key, reverse=True)
        if updates:
            listed = updates[:MAX_UPDATES_LISTED]
            more = f" (and {len(updates) - len(listed)} more)" if len(updates) > len(listed) else ""
            findings.append(check.finding(f"{name}.updates", title, "matches", "info",
                                        f"{len(updates)} updates available from {version}: {', '.join(listed)}{more}",
                                        version=version, available_updates=listed))
        if len(findings) == start:
            findings.append(check.finding(name, title, "matches", "info", f"version {version}", version=version))
    return findings


def cluster_operators(source: LiveSource, scope: str, cluster: str | None) -> list[Finding]:
    check = _Check(source, CLUSTER_OPERATORS, scope, cluster, "clusteroperator")
    items, problem = check.read("ClusterOperators", lambda obj: "status" not in obj)
    if not items:
        return problem
    findings = []
    for obj in sorted(items, key=_name):
        name = _name(obj)[1]
        degraded, available = _condition(obj, "Degraded"), _condition(obj, "Available")
        reasons = []
        if degraded.get("status") == "True":
            reasons.append(f"Degraded: {_detail(degraded)}")
        if available.get("status") == "False":
            reasons.append(f"Not available: {_detail(available)}")
        if reasons:
            findings.append(check.finding(name, f"ClusterOperator {name}", "value_mismatch", "blocking",
                                        "; ".join(reasons)))
    findings.append(check.finding("summary", "ClusterOperators", "matches", "info",
                                f"{len(items) - len(findings)} of {len(items)} operators healthy"))
    return findings


def argo_applications(source: LiveSource, scope: str, cluster: str | None) -> list[Finding]:
    check = _Check(source, APPLICATIONS, scope, cluster, "application")
    items, problem = check.read("Argo CD Applications", lambda obj: "status" not in obj)
    if not items:
        return problem
    findings = []
    for obj in sorted(items, key=_name):
        namespace, name = _name(obj)
        status = obj.get("status") or {}
        sync = (status.get("sync") or {}).get("status")
        health = (status.get("health") or {}).get("status")
        operation = status.get("operationState") or {}
        phase = operation.get("phase")
        blocking, advisory, info = [], [], []
        if phase in ("Failed", "Error"):
            blocking.append(f"last operation {phase}: {_short(operation.get('message'))}")
        if health in ("Degraded", "Missing"):
            blocking.append(f"health {health}")
        if sync == "OutOfSync":
            advisory.append("OutOfSync")
        if health in ("Progressing", "Suspended"):
            info.append(f"health {health}")
        severity = "blocking" if blocking else "advisory" if advisory else "info" if info else None
        if severity:
            findings.append(check.finding(
                f"{namespace}.{name}", f"Application {name}",
                "partial" if severity == "info" else "value_mismatch", severity,
                "; ".join(blocking or advisory or info), sync=sync, health=health, operation_phase=phase,
                finished_at=operation.get("finishedAt"), namespace=namespace))
    findings.append(check.finding("summary", "Argo CD Applications", "matches", "info",
                                f"{len(items) - len(findings)} of {len(items)} applications synced and healthy"))
    return findings


def certificates(source: LiveSource, scope: str, cluster: str | None) -> list[Finding]:
    check = _Check(source, CERTIFICATES, scope, cluster, "certificate")
    items, problem = check.read("Certificates", lambda obj: "status" not in obj)
    if not items:
        return problem
    now = _parse(source.manifest.get("timestamp")) or datetime.now().astimezone()
    findings = []
    for obj in sorted(items, key=_name):
        namespace, name = _name(obj)
        status = obj.get("status") or {}
        ready = _condition(obj, "Ready")
        expires = _parse(status.get("notAfter"))
        blocking, advisory = [], []
        if ready.get("status") == "False":
            blocking.append(f"not Ready: {_detail(ready)}")
        days = None
        if expires is not None:
            days = (expires - now) / timedelta(days=1)
            if days < 0:
                blocking.append(f"expired {status['notAfter']}")
            elif days <= CERTIFICATE_BLOCKING_DAYS:
                blocking.append(f"expires {status['notAfter']} ({days:.1f} days)")
            elif days <= CERTIFICATE_ADVISORY_DAYS:
                advisory.append(f"expires {status['notAfter']} ({days:.0f} days)")
        if blocking or advisory:
            findings.append(check.finding(
                f"{namespace}.{name}", f"Certificate {namespace}/{name}", "value_mismatch",
                "blocking" if blocking else "advisory", "; ".join(blocking + advisory),
                not_after=status.get("notAfter"), renewal_time=status.get("renewalTime"),
                days_remaining=None if days is None else round(days, 1), namespace=namespace))
    findings.append(check.finding("summary", "Certificates", "matches", "info",
                                f"{len(items) - len(findings)} of {len(items)} certificates ready and not near expiry"))
    return findings


CHECKS = (cluster_version, cluster_operators, argo_applications, certificates)


def run_all(source: LiveSource, scope: str, cluster: str | None) -> list[Finding]:
    return [finding for check in CHECKS for finding in check(source, scope, cluster)]
