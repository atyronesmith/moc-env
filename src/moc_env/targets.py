"""The fleet target map (cluster -> oc context) and read-only reachability probes."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import yaml

from .capture_live import (INFRASTRUCTURE_KEY, USER_KEY, IdentityMismatch, _api_host,
                        _verify_identity, infrastructure_api_url)
from .github import GitHubClient
from .live_source import CaptureError, OcLiveSource

PROBE_TIMEOUT = 10
PROBE_WORKERS = 8
UNREACHABLE_ERRORS = ("request timed out", "oc get failed", "invalid JSON from oc get")


class TargetsError(ValueError):
    """The targets file is unreadable or invalid."""


def targets_path() -> Path:
    if os.environ.get("MOC_ENV_TARGETS"):
        return Path(os.environ["MOC_ENV_TARGETS"]).expanduser()
    config_home = os.environ.get("XDG_CONFIG_HOME")
    base = Path(config_home).expanduser() if config_home else Path.home() / ".config"
    return base / "moc-env" / "targets.yaml"


def load_targets(path: Path | None = None) -> dict[str, str]:
    """Cluster name -> oc context. A missing file means no targets; anything else invalid is an error."""
    path = path or targets_path()
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, yaml.YAMLError) as exc:
        raise TargetsError(f"cannot read targets file {path}: {exc}") from exc

    def invalid(message: str) -> TargetsError:
        return TargetsError(f"invalid targets file {path}: {message}")

    if document is None:
        return {}
    if not isinstance(document, dict) or set(document) - {"clusters"}:
        raise invalid("the top level may only contain `clusters`")
    clusters = document.get("clusters")
    if clusters is None:
        return {}
    if not isinstance(clusters, dict):
        raise invalid("`clusters` must map cluster names to settings")
    targets: dict[str, str] = {}
    for name, settings in clusters.items():
        if not isinstance(name, str) or not name:
            raise invalid(f"cluster name {name!r} must be a non-empty string")
        if not isinstance(settings, dict) or set(settings) != {"context"}:
            raise invalid(f"{name}: only `context` is allowed (never store credentials here)")
        context = settings["context"]
        if not isinstance(context, str) or not context.strip() or context.startswith("-"):
            raise invalid(f"{name}: `context` must be a non-empty oc context name")
        targets[name] = context
    return targets


def context_for(cluster: str, targets: dict[str, str] | None = None) -> str | None:
    return (load_targets() if targets is None else targets).get(cluster)


def observe(context: str, timeout: int = PROBE_TIMEOUT) -> dict[str, Any]:
    """Read the current user and Infrastructure over oc only; safe to run concurrently."""
    source = OcLiveSource({}, context, timeout=timeout)
    try:
        user_data, user_error = source.get_raw(USER_KEY, "~")
        if user_error == "request timed out":
            return {"state": "unreachable", "reason": user_error}
        infrastructure = source.get_raw(INFRASTRUCTURE_KEY)
    except CaptureError:
        return {"state": "not-logged-in", "reason": "oc login required, or the context is unknown"}
    if infrastructure[1] in UNREACHABLE_ERRORS:
        return {"state": "unreachable", "reason": infrastructure[1]}
    user = (user_data.get("metadata") or {}).get("name") if isinstance(user_data, dict) else None
    api_url, api_url_error = infrastructure_api_url(*infrastructure)
    return {"state": "reachable", "user": user, "api_url": api_url, "api_url_error": api_url_error}


def assess(row: dict[str, Any], context: str | None, observation: dict[str, Any] | None,
        client: GitHubClient) -> dict[str, Any]:
    """Classify one cluster, comparing the live API host with its declaration."""
    result: dict[str, Any] = {
        "environment": row["environment"], "cluster": row["cluster"], "type": row["type"],
        "context": context, "state": observation["state"] if observation else "unmapped",
        "user": None, "api_host": None, "identity": None, "reason": None,
    }
    if observation is None or observation["state"] != "reachable":
        result["reason"] = observation["reason"] if observation else "no context in the targets file"
        return result
    result["user"] = observation["user"]
    result["api_host"] = _api_host(observation["api_url"])
    manifest: dict[str, Any] = {"api_url": observation["api_url"]}
    if observation["api_url_error"]:
        manifest["api_url_error"] = observation["api_url_error"]
    hub = row["cluster"] if row["type"] == "hub" else None
    workload = None if hub else row["cluster"]
    try:
        _verify_identity(manifest, client, row["environment"], workload, hub, False)
    except IdentityMismatch as exc:
        result["identity"], result["reason"] = "mismatch", str(exc)
    except CaptureError as exc:
        result["identity"], result["reason"] = "unverified", str(exc)
    else:
        verified = manifest["identity_verified"]
        result["identity"] = "verified" if verified else "unverified"
        result["reason"] = None if verified else manifest.get("identity_reason")
    return result


def probe(row: dict[str, Any], context: str | None, client: GitHubClient,
        *, timeout: int = PROBE_TIMEOUT) -> dict[str, Any]:
    return assess(row, context, None if context is None else observe(context, timeout), client)


def probe_all(rows: list[dict[str, Any]], targets: dict[str, str], client: GitHubClient,
            *, workers: int = PROBE_WORKERS, timeout: int = PROBE_TIMEOUT) -> list[dict[str, Any]]:
    """Probe in input order. Only the oc reads run concurrently; the shared repository client does not."""
    contexts = [targets.get(row["cluster"]) for row in rows]
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        observations = list(pool.map(
            lambda context: None if context is None else observe(context, timeout), contexts))
    return [assess(row, context, observation, client)
            for row, context, observation in zip(rows, contexts, observations)]
