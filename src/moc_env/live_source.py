"""Where live evidence comes from: a cluster via oc, or a captured snapshot directory."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from typing import Any

LOGIN_MESSAGE = "moc-env: install oc if needed and log in with oc login, then retry"
TRACKING = "argocd.argoproj.io/tracking-id"

RESOURCE_TYPES = {
    "nodes": ("Node", False), "pods": ("Pod", True), "namespaces": ("Namespace", False),
    "resourcequotas": ("ResourceQuota", True),
    "clusterversions.config.openshift.io": ("ClusterVersion", False),
    "clusteroperators.config.openshift.io": ("ClusterOperator", False),
    "infrastructures.config.openshift.io": ("Infrastructure", False),
    "datascienceclusters.datasciencecluster.opendatahub.io": ("DataScienceCluster", False),
    "hardwareprofiles.infrastructure.opendatahub.io": ("HardwareProfile", True),
    "applications.argoproj.io": ("Application", True),
    "certificates.cert-manager.io": ("Certificate", True),
    "dnses.operator.openshift.io": ("DNS", False),
    "baselineadminnetworkpolicies.policy.networking.k8s.io": ("BaselineAdminNetworkPolicy", False),
    "clusterrolebindings.rbac.authorization.k8s.io": ("ClusterRoleBinding", False),
    "subscriptions.operators.coreos.com": ("Subscription", True),
    "customresourcedefinitions.apiextensions.k8s.io": ("CustomResourceDefinition", False),
    "jobsetoperators.operator.openshift.io": ("JobSetOperator", False),
    "kueues.kueue.openshift.io": ("Kueue", False),
    "operatorgroups.operators.coreos.com": ("OperatorGroup", True),
    "configmaps": ("ConfigMap", True), "services": ("Service", True),
    "serviceaccounts": ("ServiceAccount", True), "limitranges": ("LimitRange", True),
    "persistentvolumeclaims": ("PersistentVolumeClaim", True),
    "persistentvolumes": ("PersistentVolume", False),
    "deployments.apps": ("Deployment", True), "daemonsets.apps": ("DaemonSet", True),
    "statefulsets.apps": ("StatefulSet", True), "jobs.batch": ("Job", True),
    "cronjobs.batch": ("CronJob", True),
    "roles.rbac.authorization.k8s.io": ("Role", True),
    "rolebindings.rbac.authorization.k8s.io": ("RoleBinding", True),
    "clusterroles.rbac.authorization.k8s.io": ("ClusterRole", False),
    "networkpolicies.networking.k8s.io": ("NetworkPolicy", True),
    "ingresses.networking.k8s.io": ("Ingress", True),
    "storageclasses.storage.k8s.io": ("StorageClass", False),
    "groups.user.openshift.io": ("Group", False), "routes.route.openshift.io": ("Route", True),
    "securitycontextconstraints.security.openshift.io": ("SecurityContextConstraints", False),
    "apiservers.config.openshift.io": ("APIServer", False),
    "oauths.config.openshift.io": ("OAuth", False),
    "images.config.openshift.io": ("Image", False),
    "networks.config.openshift.io": ("Network", False),
    "networks.operator.openshift.io": ("Network", False),
    "ingresscontrollers.operator.openshift.io": ("IngressController", True),
    "validatingadmissionpolicies.admissionregistration.k8s.io": ("ValidatingAdmissionPolicy", False),
    "validatingadmissionpolicybindings.admissionregistration.k8s.io": ("ValidatingAdmissionPolicyBinding", False),
}


class CaptureError(ValueError):
    """A live read cannot be completed safely."""


def native_resources() -> dict[str, dict[str, Any]]:
    """A resolver table, not a sweep list. Only selected entries are requested."""
    return {key: {"kind": kind, "namespaced": namespaced, "group": key.partition(".")[2]}
            for key, (kind, namespaced) in RESOURCE_TYPES.items()}


def reduce_object(obj: dict[str, Any]) -> dict[str, Any]:
    """Allowlist every object either source exposes, so checks see one shape."""
    kind = obj.get("kind")
    original_metadata = obj.get("metadata") or {}
    annotations = original_metadata.get("annotations") or {}
    annotation_keys = (TRACKING, "opendatahub.io/disabled") if kind == "HardwareProfile" else (TRACKING,)
    result: dict[str, Any] = {"apiVersion": obj.get("apiVersion"), "kind": kind,
            "metadata": {"name": original_metadata.get("name"),
                        "namespace": original_metadata.get("namespace"),
                        "annotations": {key: annotations[key] for key in annotation_keys if key in annotations}}}
    spec, status = obj.get("spec") or {}, obj.get("status") or {}
    if kind in {"Pod", "Node"}:
        result["status"] = {"conditions": [{key: condition[key] for key in ("type", "status") if key in condition}
                                        for condition in status.get("conditions", [])]}
    if kind == "Pod":
        if "creationTimestamp" in original_metadata:
            result["metadata"]["creationTimestamp"] = original_metadata["creationTimestamp"]
        result["spec"] = {"nodeName": spec.get("nodeName")}
        result["status"]["phase"] = status.get("phase")
        for field in ("containerStatuses", "initContainerStatuses", "ephemeralContainerStatuses"):
            if field in status:
                result["status"][field] = []
                for container in status[field]:
                    reduced = {key: container[key] for key in ("name", "ready", "restartCount") if key in container}
                    state = container.get("state") or {}
                    reasons = {key: {"reason": state[key]["reason"]} for key in ("waiting", "terminated")
                            if "reason" in (state.get(key) or {})}
                    if reasons:
                        reduced["state"] = reasons
                    result["status"][field].append(reduced)
    elif kind == "ResourceQuota":
        result["spec"] = {"hard": spec.get("hard", {})}
    elif kind == "DataScienceCluster":
        result["spec"] = {"components": spec.get("components", {})}
    elif kind == "HardwareProfile":
        result["spec"] = {key: spec[key] for key in ("identifiers", "scheduling") if key in spec}
    elif kind == "ClusterVersion":
        result["status"] = {"desired": {"version": (status.get("desired") or {}).get("version")},
                            "conditions": _conditions(status, ("type", "status", "reason", "message", "lastTransitionTime")),
                            "availableUpdates": [{"version": update.get("version")}
                                                for update in status.get("availableUpdates") or []
                                                if isinstance(update, dict)]}
    elif kind == "ClusterOperator":
        result["status"] = {"conditions": _conditions(status, ("type", "status", "reason", "message"))}
    elif kind == "Application":
        application: dict[str, Any] = {}
        for group, fields in (("sync", ("status",)), ("health", ("status",)),
                            ("operationState", ("phase", "message", "finishedAt"))):
            section = status.get(group) or {}
            if any(field in section for field in fields):
                application[group] = {field: section[field] for field in fields if field in section}
        result["status"] = application
    elif kind == "Certificate":
        result["spec"] = {key: spec[key] for key in ("secretName",) if key in spec}
        result["status"] = {**{key: status[key] for key in ("notAfter", "renewalTime") if key in status},
                            "conditions": _conditions(status, ("type", "status", "reason", "message"))}
    return result


def _conditions(status: dict[str, Any], keys: tuple[str, ...]) -> list[dict[str, Any]]:
    return [{key: condition[key] for key in keys if key in condition}
            for condition in status.get("conditions") or [] if isinstance(condition, dict)]


class LiveSource:
    """Resources and manifest metadata; read() returns (items, "") or (None, error).

    An empty list means the API confirmed the kind is not served. Denied,
    failed, or malformed reads never mean empty.
    """

    manifest: dict[str, Any]
    resources: dict[str, dict[str, Any]]

    def read(self, key: str) -> tuple[list[dict[str, Any]] | None, str]:
        raise NotImplementedError

    def kind_keys(self, kind: str) -> list[str]:
        return [key for key, entry in self.resources.items() if entry.get("kind") == kind]

    def tracked(self, application: str) -> list[str]:
        found = []
        for key in sorted(self.resources):
            objects, _ = self.read(key)
            for obj in objects or []:
                metadata = obj.get("metadata") or {}
                value = (metadata.get("annotations") or {}).get(TRACKING, "")
                if not isinstance(value, str):
                    continue
                # Argo's annotation is app:group/Kind:namespace/name. Require
                # self-reference so copied annotations on controller children
                # cannot masquerade as Argo-applied resources.
                match = re.fullmatch(r"([^:]+):([^/]*)/([^:]+):([^/]*)/(.+)", value)
                if not match or match[1] != application:
                    continue
                group = obj.get("apiVersion", "").partition("/")[0] if "/" in obj.get("apiVersion", "") else ""
                if (match[2], match[3], match[4], match[5]) != (
                    group, obj.get("kind"), metadata.get("namespace") or "", metadata.get("name")):
                    continue
                found.append(f"{obj['kind']}:{metadata.get('namespace') or ''}/{metadata['name']}")
        return sorted(set(found))


class SnapshotLiveSource(LiveSource):
    """Read only manifest-listed files; denied/missing/malformed never means empty."""

    def __init__(self, directory: Path):
        self.directory = directory.resolve()
        self.manifest = json.loads((directory / "manifest.json").read_text())
        if not isinstance(self.manifest, dict):
            raise ValueError("snapshot manifest must be a JSON object")
        if self.manifest.get("schema_version") != 1:
            raise ValueError("unsupported snapshot schema_version")
        self.manifest.setdefault("source", "snapshot")
        self.manifest.setdefault("context", None)
        self.resources = self.manifest.get("resources", {})
        if not isinstance(self.resources, dict) or not all(
            isinstance(key, str) and isinstance(entry, dict)
            for key, entry in self.resources.items()
        ):
            raise ValueError("snapshot resources must be a mapping of resource descriptions")
        self.cache: dict[str, tuple[list[dict[str, Any]] | None, str]] = {}

    def read(self, key: str) -> tuple[list[dict[str, Any]] | None, str]:
        if key in self.cache:
            return self.cache[key]
        entry = self.resources.get(key, {})
        if key in self.manifest.get("forbidden", []):
            return None, f"{key}: Forbidden"
        status = entry.get("status", "not captured")
        if status == "not-served":
            return [], ""  # API discovery confirmed absence, not a denied read.
        if status != "captured":
            return None, f"{key}: {status}"
        path = (self.directory / entry.get("file", f"{key}.json")).resolve()
        if not path.is_relative_to(self.directory):
            raise ValueError("snapshot file escapes its directory")
        try:
            data = json.loads(path.read_text())
            if not isinstance(data, dict):
                raise ValueError("snapshot file must be a JSON object")
            items = data["items"]
            metadata = data.get("metadata")
            continued = isinstance(metadata, dict) and bool(
                metadata.get("continue")
            )
            if (
                not isinstance(items, list)
                or not all(isinstance(item, dict) for item in items)
                or continued
            ):
                raise ValueError("not a complete resource list")
            result: tuple[list[dict[str, Any]] | None, str] = items, ""
        except (OSError, ValueError, KeyError, TypeError):
            result = None, f"{key}: missing or invalid snapshot file"
        self.cache[key] = result
        return result


class OcLiveSource(LiveSource):
    """Lazy `oc get` reads that are cached, with the user's environment untouched."""

    def __init__(self, manifest: dict[str, Any], context: str | None = None,
                as_user: str | None = None,
                progress: Callable[[dict[str, Any]], None] | None = None,
                timeout: int | None = None):
        self.manifest = manifest
        self.context = context
        self.as_user = as_user
        self.progress = progress
        self.timeout = timeout
        self.resources = {}
        self.commands: list[list[str]] = []
        self.position = 0
        self.total: int | None = None
        self._raw: dict[str, tuple[Any, str]] = {}
        self._items: dict[str, tuple[list[dict[str, Any]] | None, str]] = {}

    def _emit(self, event: str, **details: Any) -> None:
        if self.progress is not None:
            self.progress({"event": event, **details})

    def get_raw(self, key: str, *arguments: str) -> tuple[Any, str]:
        """One cached `oc get`; login problems raise CaptureError."""
        if key in self._raw:
            return self._raw[key]
        self.position += 1
        details = {"resource": key, "position": self.position, "total": self.total,
                    "all_namespaces": "--all-namespaces" in arguments}
        request_timeout = self.timeout or (120 if key.startswith("customresourcedefinitions.") else 30)
        command = ["oc", *(["--context", self.context] if self.context else []),
                    "get", key, *arguments, "-o", "json", f"--request-timeout={request_timeout}s"]
        if self.as_user:
            command.extend(["--as", self.as_user])
        self.commands.append(command)
        started = monotonic()
        self._emit("oc_start", **details)

        def finish(data: Any, error: str, outcome: str, count: int | None = None) -> tuple[Any, str]:
            self._emit("oc_end", **details, outcome=outcome, count=count, elapsed=monotonic() - started)
            self._raw[key] = data, error
            return data, error

        try:
            # No env override, credential reads, temporary kubeconfig, or shell.
            result = subprocess.run(command, capture_output=True, text=True,
                                    timeout=request_timeout + 30, check=False)
        except FileNotFoundError as exc:
            self._emit("oc_end", **details, outcome="failed", count=None, elapsed=monotonic() - started)
            raise CaptureError(LOGIN_MESSAGE) from exc
        except subprocess.TimeoutExpired:
            return finish(None, "request timed out", "timed out")
        except OSError:
            self._emit("oc_end", **details, outcome="failed", count=None, elapsed=monotonic() - started)
            raise
        if result.returncode:
            error = result.stderr.lower()
            if any(word in error for word in ("unauthorized", "must be logged in", "provide credentials",
                                            "expired",
                                            "missing or incomplete configuration", "no configuration has been provided",
                                            "current-context is not set", "no context exists",
                                            "context was not found")):
                self._emit("oc_end", **details, outcome="failed", count=None, elapsed=monotonic() - started)
                raise CaptureError(LOGIN_MESSAGE)
            if "forbidden" in error:
                return finish(None, "Forbidden", "Forbidden")
            if any(word in error for word in ("notfound", "doesn't have a resource type", "could not find the requested resource")):
                return finish(None, "not-served", "not-served")
            return finish(None, "oc get failed", "failed")
        try:
            data = json.loads(result.stdout)
        except ValueError:
            return finish(None, "invalid JSON from oc get", "failed")
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            complete = not (data.get("metadata") or {}).get("continue")
            return finish(data, "", "captured" if complete else "failed", len(data["items"]))
        if key == "users.user.openshift.io" and isinstance(data, dict):
            return finish(data, "", "captured", 1)
        return finish(data, "", "failed")

    def fetch(self, key: str) -> tuple[list[dict[str, Any]] | None, str]:
        """Reduced items or (None, status), where status is the capture status text."""
        if key in self._items:
            return self._items[key]
        arguments = ("--all-namespaces",) if self.resources[key]["namespaced"] else ()
        data, error = self.get_raw(key, *arguments)
        if data is not None and (not isinstance(data, dict) or not isinstance(data.get("items"), list)
                                or not all(isinstance(item, dict) for item in data["items"])
                                or (data.get("metadata") or {}).get("continue")):
            data, error = None, "invalid or incomplete resource list"
        result = ([reduce_object(obj) for obj in data["items"]], "") if data is not None else (None, error)
        self._items[key] = result
        return result

    def read(self, key: str) -> tuple[list[dict[str, Any]] | None, str]:
        if key not in self.resources:
            return None, f"{key}: not captured"
        items, error = self.fetch(key)
        if error == "not-served":
            return [], ""
        return (items, "") if items is not None else (None, f"{key}: {error}")
