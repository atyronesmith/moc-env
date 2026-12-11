"""The live-cluster boundary: open_live reads identity and discovery; capture persists a snapshot."""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable
from datetime import datetime, timezone
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from .charts import ChartInventoryError, collect_chart_inventory
from .cross_repo import nested_value
from .github import GitHubClient, GitHubError
from .live_source import LOGIN_MESSAGE, CaptureError, OcLiveSource, native_resources
from .model import Environment
from .observed import effective_hcp_external_domain
from .verify_live import APPS, chart_templates, required_kinds, template_kinds

EXCLUDED = frozenset({"Secret", "Event", "Endpoints", "ReplicaSet", "ReplicationController"})


class IdentityMismatch(CaptureError):
    """The live API host differs from the declared one."""


# Infrastructure supplies the API URL for cluster identity without reading
# kubeconfig or credentials. The current user is a separate named User GET.
USER_KEY = "users.user.openshift.io"
INFRASTRUCTURE_KEY = "infrastructures.config.openshift.io"
CRD_KEY = "customresourcedefinitions.apiextensions.k8s.io"
IDENTITY_KINDS = (INFRASTRUCTURE_KEY, CRD_KEY)


def _target_cluster(client: GitHubClient, environment: str, workload: str | None,
                    hub: str | None, *, progress: Callable[..., None] | None = None):
    inventory = collect_chart_inventory(client, environment, workload, progress=progress)
    target: str | None
    if hub is not None:
        matches = [cluster for cluster in inventory.clusters
                   if cluster.kind == "hub" and cluster.name == hub]
        target = hub
    else:
        matches = [cluster for cluster in inventory.clusters
                   if cluster.kind == "workload" and cluster.name == workload]
        target = workload
    if len(matches) != 1:
        raise ChartInventoryError(f"declared cluster {target} was not found exactly once")
    cluster = matches[0]
    if cluster.error:
        raise ChartInventoryError(cluster.error)
    return cluster


def declared_resources(client: GitHubClient, environment: str, workload: str | None,
                    crds: dict[str, Any], *, hub: str | None = None,
                    progress: Callable[..., None] | None = None) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Resolve only the target's declared kinds, including local dependencies."""
    cluster = _target_cluster(client, environment, workload, hub, progress=progress)
    tree = client.get_tree(APPS)
    known = native_resources()
    for crd in crds.get("items", []):
        spec = crd.get("spec", {})
        group = spec.get("group", "")
        names = spec.get("names", {})
        plural, kind = names.get("plural", ""), names.get("kind", "")
        if group and plural and kind and re.fullmatch(r"[a-z0-9.-]+", f"{plural}.{group}"):
            known[f"{plural}.{group}"] = {"kind": kind, "group": group,
                                        "namespaced": spec.get("scope") == "Namespaced"}
    selected = {key: known[key] for key in (*IDENTITY_KINDS, *required_kinds())}
    unresolved: list[str] = []
    for row in cluster.rows:
        kinds, dynamic = template_kinds(chart_templates(client, tree, row["chart"]))
        if dynamic:
            unresolved.append(f"{row['chart']}: dynamic or unresolved template kind")
        for group, kind in sorted(kinds, key=str):
            if kind in EXCLUDED:
                unresolved.append(f"{row['chart']}: {kind} excluded from capture")
                continue
            matches = {key: entry for key, entry in known.items()
                    if entry["kind"] == kind and (group is None or entry["group"] == group)}
            if not matches or (group is None and len(matches) != 1):
                unresolved.append(f"{row['chart']}: {group or '?'}/{kind} unresolvable")
                continue
            selected.update(matches)
    return selected, sorted(set(unresolved))


def _write_json(path: Path, value: Any) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write("\n")


def _api_host(address: Any) -> str | None:
    if not isinstance(address, str) or not address or any(char.isspace() for char in address):
        return None
    try:
        return str(ip_address(address))
    except ValueError:
        try:
            return (urlsplit(address if "://" in address else f"//{address}").hostname or "").lower().rstrip(".") or None
        except ValueError:
            return None


def _dns_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.removesuffix(".").lower()
    if not name or len(name) > 253:
        return None
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    return name if all(re.fullmatch(label, part) for part in name.split(".")) else None


def _verify_identity(manifest: dict[str, Any], client: GitHubClient,
                    environment: str, workload: str | None, hub: str | None,
                    skip: bool) -> None:
    manifest["identity_verified"] = False
    if skip:
        manifest["identity_reason"] = "skipped with --skip-identity-check"
        return

    def unverified(reason: str) -> None:
        if hub is not None:
            raise CaptureError(reason)
        manifest["identity_reason"] = reason

    live_host = _api_host(manifest["api_url"])
    if live_host is None:
        return unverified(manifest.get("api_url_error", "Infrastructure status.apiServerURL has no valid host"))
    if hub is not None:
        path = f"values/{hub}/local-cluster/cluster-certificates.yaml"
        try:
            values = yaml.safe_load(client.get_file(APPS, path))
        except (OSError, ValueError, GitHubError, yaml.YAMLError):
            return unverified(f"declared API address unavailable: {path}")
        if _ip_address(live_host):
            return unverified(
                f"live API host is an IP address ({live_host}) while the declaration at {path} gives a DNS name")
        api_name = _dns_name(nested_value(values, ("clusterAPIDomainName",)))
        cluster_domain = _dns_name(nested_value(values, ("clusterDomain",)))
        hub_candidates = [api_name] if api_name else ([f"api.{cluster_domain}"] if cluster_domain else [])
        if not hub_candidates:
            return unverified(f"declared API name cannot be derived: clusterAPIDomainName/clusterDomain in {path}")
        if live_host not in hub_candidates:
            raise IdentityMismatch(f"cluster API host {live_host} does not match declared API hosts {', '.join(hub_candidates)} for {hub}")
        manifest["identity_verified"] = True
        return

    path = f"hosted-clusters/{Environment(environment).infra_cluster}/{workload}/values.yaml"
    try:
        values = yaml.safe_load(client.get_file(APPS, path))
    except (OSError, ValueError, GitHubError, yaml.YAMLError):
        manifest["identity_reason"] = f"declared API address unavailable: {path}"
        return
    try:
        live_ip = ip_address(live_host)
    except ValueError:
        live_ip = None
    candidates: list[str] = []
    if live_ip is not None:
        live_host = str(live_ip)
        for field in ("ipAddress", "externalIpAddress"):
            address = nested_value(values, ("services", "APIServer", field))
            if address in (None, ""):
                continue
            try:
                if not isinstance(address, str):
                    raise ValueError("address is not a string")
                candidates.append(str(ip_address(address)))
            except ValueError:
                manifest["identity_reason"] = f"declared services.APIServer.{field} is not an IP address: {path}"
                return
        if not candidates:
            manifest["identity_reason"] = f"declared services.APIServer.ipAddress and externalIpAddress missing: {path}"
            return
    else:
        hub_path = f"hosted-clusters/{Environment(environment).infra_cluster}/values.yaml"
        try:
            hub_values = yaml.safe_load(client.get_file(APPS, hub_path))
        except (OSError, ValueError, GitHubError, yaml.YAMLError):
            manifest["identity_reason"] = f"declared API domains unavailable: {hub_path}"
            return
        # Mirror hosted-cluster's hcpInternalDomain, hcpExternalDomain,
        # serviceDefaults/serviceHostname, and kubeAPIServerDNSName helpers.
        internal = _dns_name(nested_value(hub_values, ("hcpInternalDomain",)))
        external = _dns_name(effective_hcp_external_domain(hub_values))
        cluster_name = _dns_name(nested_value(values, ("clusterName",)))
        if internal is None or external is None or cluster_name is None:
            manifest["identity_reason"] = f"declared API names cannot be derived: clusterName in {path}; hcpInternalDomain/hcpExternalDomain in {hub_path}"
            return
        candidates = [f"api-internal-{cluster_name}.{internal}",
                        f"api-external-{cluster_name}.{external}"]
    if live_host not in candidates:
        raise IdentityMismatch(f"cluster API host {live_host} does not match declared API hosts {', '.join(candidates)} for {workload}")
    manifest["identity_verified"] = True


def _ip_address(value: str):
    try:
        return ip_address(value)
    except ValueError:
        return None


def infrastructure_api_url(data: Any, error: str) -> tuple[str | None, str | None]:
    """The cluster's apiServerURL from a raw Infrastructure list, or why it is unavailable."""
    if data is not None and (
        not isinstance(data, dict)
        or not isinstance(data.get("items"), list)
        or not all(isinstance(item, dict) for item in data["items"])
        or (data.get("metadata") or {}).get("continue")
    ):
        data, error = None, "invalid or incomplete resource list"
    infrastructure: dict[str, Any] = next((item for item in (data or {}).get("items", [])
                            if (item.get("metadata") or {}).get("name") == "cluster"), {})
    api_url = (infrastructure.get("status") or {}).get("apiServerURL")
    return api_url, None if api_url else error or "Infrastructure status.apiServerURL missing"


def open_live(environment: str, workload: str | None, *, hub: str | None = None,
            context: str | None = None, as_user: str | None = None,
            client: GitHubClient | None = None, skip_identity_check: bool = False,
            progress: Callable[[dict[str, Any]], None] | None = None) -> OcLiveSource:
    """Verify identity before any other read, then resolve the declared kinds.

    Discovery events have total=None until CRDs resolve the complete query plan.
    Chart events forward the inventory reader's progress. The returned source
    fetches each kind lazily on read() and never persists anything.
    """
    _require_scope(workload, hub)
    manifest: dict[str, Any] = {
        "schema_version": 1, "environment": environment, "scope": "hub" if hub else "workload",
        "workload": workload, "hub": hub, "source": "live", "context": context,
        "timestamp": datetime.now(timezone.utc).isoformat(), "api_url": None,
        "user": None, "impersonated_user": as_user, "forbidden": [],
        "discovery_complete": True, "discovery_errors": [], "unresolved_kinds": [],
    }
    source = OcLiveSource(manifest, context, as_user, progress)

    def emit(event: str, **details: Any) -> None:
        if progress is not None:
            progress({"event": event, **details})

    def chart_progress(stage: str, action: str, repository: str, path: str) -> None:
        emit("chart", stage=stage, action=action, repository=repository, path=path)

    emit("declarations", message="Reading chart declarations")
    identity, identity_error = source.get_raw(USER_KEY, "~")
    if isinstance(identity, dict):
        manifest["user"] = (identity.get("metadata") or {}).get("name")
    if identity_error:
        manifest["user_error"] = identity_error
    manifest["api_url"], api_url_error = infrastructure_api_url(*source.get_raw(INFRASTRUCTURE_KEY))
    if api_url_error:
        manifest["api_url_error"] = api_url_error
    client = client if client is not None else GitHubClient(token=None)
    try:
        _verify_identity(manifest, client, environment, workload, hub, skip_identity_check)
    except CaptureError as exc:
        emit("identity", verified=False, reason=str(exc))
        raise
    crds, crd_error = source.get_raw(CRD_KEY)
    if crds is not None and (not isinstance(crds, dict) or not isinstance(crds.get("items"), list)
                            or (crds.get("metadata") or {}).get("continue")):
        crds, crd_error = None, "invalid or incomplete resource list"
    if crd_error:
        manifest["discovery_errors"].append(f"{CRD_KEY}: {crd_error}")
    try:
        resources, unresolved = declared_resources(client, environment, workload, crds or {}, hub=hub,
                                                    progress=chart_progress if progress is not None else None)
    except (OSError, ValueError, GitHubError, ChartInventoryError, yaml.YAMLError):
        if not manifest.get("identity_reason", "").startswith("declared API address unavailable:"):
            raise
        # The same unavailable values can prevent chart selection. Preserve
        # required evidence, but never claim complete discovery in that case.
        known = native_resources()
        resources = {key: known[key] for key in (*IDENTITY_KINDS, *required_kinds())}
        unresolved = ["declared chart resources unavailable: hosted-cluster values unreadable"]
        manifest["discovery_errors"].extend(unresolved)
    manifest["unresolved_kinds"] = unresolved
    manifest["discovery_complete"] = not manifest["discovery_errors"]
    # Every kind is queried once; user identity is the one additional GET.
    # CRDs and Infrastructure were already read and are reused from the cache.
    source.resources = resources
    source.total = len(resources) + 1
    return source


def _require_scope(workload: str | None, hub: str | None) -> None:
    if (workload is None) == (hub is None):
        raise CaptureError("capture requires exactly one of a workload or a hub")
    if shutil.which("oc") is None:
        raise CaptureError(LOGIN_MESSAGE)


def capture_live(environment: str, workload: str | None, output: Path, as_user: str | None = None,
                *, client: GitHubClient | None = None,
                hub: str | None = None, context: str | None = None,
                skip_identity_check: bool = False,
                progress: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Read every declared kind through open_live and persist the reduced snapshot.

    Each oc_start has an oc_end with outcome/count/elapsed. Identity completion
    is reported last.
    """
    _require_scope(workload, hub)
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise CaptureError("capture output must be a new or empty directory")
    source = open_live(environment, workload, hub=hub, context=context, as_user=as_user,
                        client=client, skip_identity_check=skip_identity_check, progress=progress)
    manifest: dict[str, Any] = {**source.manifest, "source": "snapshot", "resources": {},
                                "forbidden": []}
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    output.chmod(0o700)
    for key, description in sorted(source.resources.items()):
        items, error = source.fetch(key)
        status = error or "captured"
        if error == "Forbidden":
            manifest["forbidden"].append(key)
        reduced = {"apiVersion": "v1", "kind": "List", "items": items} if items is not None else {
            "apiVersion": "v1", "kind": "Status", "status": "Failure", "reason": status}
        _write_json(output / f"{key}.json", reduced)
        manifest["resources"][key] = {**description, "status": status, "file": f"{key}.json"}
    manifest["commands"] = source.commands
    _write_json(output / "manifest.json", manifest)
    if progress is not None:
        progress({"event": "identity", "verified": manifest["identity_verified"],
                    "reason": manifest.get("identity_reason")})
    return manifest
