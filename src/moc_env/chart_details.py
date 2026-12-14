"""Details behind ``moc-env charts --details``.

The counting function here is pure so it can be exercised without a repository.
The builders walk a collected chart inventory and read values files through the
caller's text reader; callers only invoke them for the ``--details`` report.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import yaml

from . import feature_charts
from .chart_value_compare import values_equal

if TYPE_CHECKING:
    from .charts import ChartCluster

_MISSING = object()
_STRATEGY = re.compile(r"^\s*strategy\s*:", re.MULTILINE)
_KIND = re.compile(
    r"^\s*kind:\s*['\"]?(ApplicationSet|Application)['\"]?\s*$",
    re.MULTILINE,
)
ORDERING_MARKERS = (
    "argocd.argoproj.io/sync-wave",
    "rollingSync",
)


@dataclass(frozen=True)
class ValueFileDetail:
    """One file named by a chart's deploying manifest."""

    path: str
    exists: bool
    readable: bool
    sets: int | None = None
    changed: int | None = None
    added: int | None = None
    restated: int | None = None


@dataclass(frozen=True)
class ChartValues:
    """The defaults and ordered value files for one chart."""

    chart: str
    chart_path: str
    defaults_path: str
    defaults_exists: bool
    defaults_values: int | None
    resolved: bool
    reason: str | None = None
    files: tuple[ValueFileDetail, ...] = ()


@dataclass(frozen=True)
class DeliveryLine:
    """One source that delivers charts to a cluster."""

    application_set: str
    manifest: str | None
    placement: str | None
    feature_label: str | None
    charts: int
    source_kind: str | None = None


@dataclass(frozen=True)
class ClusterDetails:
    """Delivery and values-layering data for one cluster."""

    hub: str
    delivery: tuple[DeliveryLine, ...]
    values: dict[str, ChartValues]


@dataclass(frozen=True)
class ChartDetailsReport:
    """Details for every selected cluster, plus repository ordering files."""

    clusters: dict[str, ClusterDetails]
    ordering_files: tuple[str, ...] = ()


def _lookup(mapping: Any, parts: Sequence[str]) -> Any:
    current: Any = mapping
    for part in parts:
        if not isinstance(current, Mapping) or part not in current:
            return _MISSING
        current = current[part]
    return current


def _walk(value: Any, parts: tuple[str, ...]) -> Any:
    """Yield leaves with the rule used by ``chart_overrides._leaf_rows``."""

    if isinstance(value, Mapping) and value:
        for key, child in value.items():
            yield from _walk(child, (*parts, str(key)))
        return
    yield parts, value


def _leaves(values: Any) -> Any:
    if not isinstance(values, Mapping):
        return
    for key, value in values.items():
        yield from _walk(value, (str(key),))


def leaf_count(values: Any) -> int:
    """Count leaves in a parsed values mapping."""

    return sum(1 for _ in _leaves(values))


def value_layer_counts(
    defaults: Mapping[str, Any],
    layers: Sequence[Mapping[str, Any]],
) -> list[dict[str, int]]:
    """Count how each ordered layer changes the defaults and earlier layers.

    A leaf whose key is absent counts as added, a leaf whose key already holds
    an equal value counts as restated, and any other existing key is changed.
    ``sets`` is the sum of the three.  One dictionary is returned per layer.
    """

    before: Any = defaults if isinstance(defaults, Mapping) else {}
    counts: list[dict[str, int]] = []
    for layer in layers:
        added = changed = restated = 0
        for parts, value in _leaves(layer):
            existing = _lookup(before, parts)
            if existing is _MISSING:
                added += 1
            elif values_equal(existing, value):
                restated += 1
            else:
                changed += 1
        counts.append(
            {
                "sets": added + changed + restated,
                "changed": changed,
                "added": added,
                "restated": restated,
            }
        )
        before = feature_charts.deep_merge(
            before, dict(layer) if isinstance(layer, Mapping) else {}
        )
    return counts


def _read_mapping(
    tree: Mapping[str, Any],
    read: feature_charts.TextReader,
    path: str,
) -> tuple[dict[str, Any] | None, bool]:
    """Read one YAML mapping, returning ``(values, readable)``."""

    if path not in tree:
        return None, False
    text, _error = read(path)
    if text is None:
        return None, False
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return None, False
    if data is None:
        return {}, True
    return (data, True) if isinstance(data, dict) else ({}, True)


def _chart_values(
    cluster: ChartCluster,
    row: Mapping[str, Any],
    tree: Mapping[str, Any],
    read: feature_charts.TextReader,
) -> ChartValues:
    chart = str(row.get("chart") or "")
    render_input = cluster.render_inputs.get(chart, {})
    chart_path = str(render_input.get("chart_path") or f"charts/{chart}")
    defaults_path = f"{chart_path}/values.yaml"
    defaults_exists = defaults_path in tree
    defaults, defaults_readable = _read_mapping(tree, read, defaults_path)
    default_values = leaf_count(defaults) if defaults_readable else None
    base: Mapping[str, Any] = defaults if isinstance(defaults, Mapping) else {}

    resolved = bool(render_input.get("value_files_resolved", False))
    reason = (
        None
        if resolved
        else str(
            render_input.get("value_files_reason")
            or "value files could not be resolved"
        )
    )
    files: list[ValueFileDetail] = []
    readable_layers: list[Mapping[str, Any]] = []
    if resolved:
        for item in render_input.get("value_files") or ():
            path = str(item.get("path") or "")
            exists = bool(item.get("exists"))
            if not exists:
                files.append(ValueFileDetail(path, exists=False, readable=False))
                continue
            parsed, readable = _read_mapping(tree, read, path)
            if not readable or parsed is None:
                files.append(ValueFileDetail(path, exists=True, readable=False))
                continue
            readable_layers.append(parsed)
            files.append(ValueFileDetail(path, exists=True, readable=True))

    counts = value_layer_counts(base, readable_layers)
    counted: list[ValueFileDetail] = []
    index = 0
    for file in files:
        if file.readable:
            layer = counts[index]
            index += 1
            counted.append(
                replace(
                    file,
                    sets=layer["sets"],
                    changed=layer["changed"],
                    added=layer["added"],
                    restated=layer["restated"],
                )
            )
        else:
            counted.append(file)

    return ChartValues(
        chart=chart,
        chart_path=chart_path,
        defaults_path=defaults_path,
        defaults_exists=defaults_exists,
        defaults_values=default_values,
        resolved=resolved,
        reason=reason,
        files=tuple(counted),
    )


def _manifest_kind(
    path: str,
    tree: Mapping[str, Any],
    read: feature_charts.TextReader,
    cache: dict[str, str | None],
) -> str | None:
    """Return ``Application`` or ``ApplicationSet`` for one manifest path."""

    if path in cache:
        return cache[path]
    kind: str | None = None
    if path in tree:
        text, _error = read(path)
        if text is not None:
            try:
                data = yaml.safe_load(text)
            except yaml.YAMLError:
                data = None
            if isinstance(data, Mapping):
                value = data.get("kind")
                if value in ("ApplicationSet", "Application"):
                    kind = str(value)
            if kind is None:
                match = _KIND.search(text)
                if match is not None:
                    kind = match.group(1)
    cache[path] = kind
    return kind


def _delivery_lines(
    cluster: ChartCluster,
    tree: Mapping[str, Any],
    read: feature_charts.TextReader,
) -> tuple[DeliveryLine, ...]:
    workload = cluster.kind == "workload"
    order: list[tuple[Any, ...]] = []
    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in cluster.rows:
        application_set = str(row.get("application_set") or "")
        placement = row.get("placement") if workload else None
        feature_label = row.get("feature_label") if workload else None
        key = (
            (application_set, placement, feature_label)
            if workload
            else (application_set,)
        )
        if key not in groups:
            order.append(key)
            groups[key] = {
                "application_set": application_set,
                "charts": [],
                "manifests": [],
                "placement": placement,
                "feature_label": feature_label,
            }
        chart = str(row.get("chart") or "")
        group = groups[key]
        if chart and chart not in group["charts"]:
            group["charts"].append(chart)
        manifest = (cluster.render_inputs.get(chart) or {}).get("manifest")
        if manifest and str(manifest) not in group["manifests"]:
            group["manifests"].append(str(manifest))

    kinds: dict[str, str | None] = {}
    lines: list[DeliveryLine] = []
    for key in order:
        group = groups[key]
        manifests = group["manifests"]
        manifest_kinds = {
            _manifest_kind(path, tree, read, kinds) for path in manifests
        }
        manifest_kinds.discard(None)
        source_kind = manifest_kinds.pop() if len(manifest_kinds) == 1 else None
        lines.append(
            DeliveryLine(
                application_set=group["application_set"],
                manifest=manifests[0] if len(manifests) == 1 else None,
                placement=(
                    str(group["placement"]) if workload else None
                ),
                feature_label=(
                    str(group["feature_label"]) if workload else None
                ),
                charts=len(group["charts"]),
                source_kind=source_kind,
            )
        )
    return tuple(lines)


def _cluster_details(
    cluster: ChartCluster,
    tree: Mapping[str, Any],
    read: feature_charts.TextReader,
) -> ClusterDetails:
    values: dict[str, ChartValues] = {}
    for row in cluster.rows:
        chart = str(row.get("chart") or "")
        if chart and chart not in values:
            values[chart] = _chart_values(cluster, row, tree, read)
    return ClusterDetails(
        hub=cluster.hub or cluster.name,
        delivery=_delivery_lines(cluster, tree, read),
        values=values,
    )


def ordering_directive_files(
    tree: Mapping[str, Any],
    read: feature_charts.TextReader,
) -> tuple[str, ...]:
    """Return templates under applicationsets/templates with ordering hints."""

    found: list[str] = []
    prefix = "applicationsets/templates/"
    for path in sorted(path for path in tree if path.startswith(prefix)):
        text, _error = read(path)
        if text is None:
            continue
        if any(marker in text for marker in ORDERING_MARKERS) or _STRATEGY.search(
            text
        ):
            found.append(path)
    return tuple(found)


def build_report(
    clusters: Sequence[ChartCluster],
    tree: Mapping[str, Any],
    read: feature_charts.TextReader,
) -> ChartDetailsReport:
    """Build the details report for every selected cluster."""

    return ChartDetailsReport(
        clusters={
            cluster.name: _cluster_details(cluster, tree, read)
            for cluster in clusters
        },
        ordering_files=ordering_directive_files(tree, read),
    )
