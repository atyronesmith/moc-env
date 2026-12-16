"""Read-only chart-to-cluster inventory for the configured oac-apps repository."""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

import yaml

from . import chart_details, chart_overrides, feature_charts
from .github import GitHubClient, GitHubError
from .registry import RegistryError
from .repositories import OAC_APPS_REPOSITORY
from .text_table import append_text_table, render_text_table

HUB_TEMPLATES_PREFIX = "applicationsets/templates/hub/"
MANAGED_TEMPLATES_PREFIX = "applicationsets/templates/managed/"
APPLICATIONSET_PREFIX = "applicationsets/templates/"
FOOTER_PREFIX = (
    "Not shown in the cluster tables: the hosted-cluster chart that creates\n"
    "each workload cluster on the hub, and kustomize overlays.\n"
)
FOOTER_SUFFIX = " Declared configuration,\nnot live cluster state."
UNDEPLOYED_NOTE = "No ApplicationSet or drop-in installs these charts yet."
OVERRIDES_SCOPE_NOTE = (
    "This view does not cover: Helm parameters set inside an ApplicationSet, "
    "defaults that come from a chart dependency, kustomize applications, and "
    "the hosted-cluster chart."
)
HOSTED_CLUSTERS_REASON = (
    "values come from hosted-clusters/ files shared with the hosted-cluster chart"
)
UNRESOLVED_REASON = "value files could not be resolved from {manifest}"
NOT_HELM_REASON = "not a Helm chart source in {manifest}"
NO_ORDERING = (
    "No ordering between charts is declared. Each chart is its own Application; "
    "they are applied in parallel and retried until their dependencies exist."
)
VALUES_ORDER_NOTE = (
    "Files apply in the order shown; a later file overrides an earlier one."
)
VALUES_COLUMNS = (
    "Chart",
    "Order",
    "Values file",
    "Sets",
    "Changes",
    "Adds",
    "Restates",
)


class ChartInventoryError(RuntimeError):
    """The inventory cannot be assembled from the requested source."""


@dataclass(frozen=True)
class ChartCluster:
    """One hub or workload cluster and the charts it receives."""

    name: str
    kind: str
    environment: str
    rows: tuple[dict[str, Any], ...] = ()
    error: str | None = None
    override_charts: tuple[dict[str, Any], ...] = ()
    not_compared: tuple[dict[str, str], ...] = ()
    value_file_paths: dict[str, tuple[str | None, str | None]] = field(
        default_factory=dict
    )
    render_inputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    hosted_cluster_applications: tuple[dict[str, Any], ...] = ()
    kustomize_applications: tuple[dict[str, Any], ...] = ()
    hub: str = ""


@dataclass(frozen=True)
class HubChartList:
    """One ApplicationSet that installs hub components."""

    name: str
    components: tuple[str, ...]
    gate_path: str | None = None
    value_files: tuple[str, ...] = ()
    manifest_path: str = ""
    template_name: str | None = None
    release_name: str | None = None
    destination_namespace: str | None = None
    elements: tuple[feature_charts.ListElement, ...] = ()
    parameters: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ChartManifest:
    """The manifest that deploys one chart and the files it names.

    ``application_name``, ``release_name`` and ``namespace`` are the raw
    manifest scalars, with their template placeholders still unfilled, and
    ``element`` carries the extra keys of the list element that selected the
    chart. All four stay ``None`` or empty when the manifest declares none.
    """

    chart: str
    path: str
    value_files: tuple[str, ...] = ()
    error: str | None = None
    application_name: str | None = None
    release_name: str | None = None
    namespace: str | None = None
    element: tuple[tuple[str, str], ...] = ()
    parameters: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ChartInventory:
    """A resolved oac-apps snapshot and the selected clusters."""

    ref: str
    sha: str
    clusters: tuple[ChartCluster, ...]
    workload_counts: tuple[tuple[str, int], ...] = ()
    compliance_hubs: tuple[str, ...] = ()
    unrecognized: tuple[str, ...] = ()
    undeployed_charts: tuple[dict[str, Any], ...] = ()
    library_charts: tuple[str, ...] = ()
    scope: str = "environment"
    hidden_clusters: tuple[str, ...] = ()
    test_clusters: tuple[str, ...] = ()
    gated_application_sets: tuple[str, ...] = ()
    infrastructure_clusters: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    commit_unknown: bool = False
    dirty: bool = False
    source_label: str | None = None
    tree: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)
    read: Callable[[str], tuple[str | None, str | None]] | None = field(
        default=None, repr=False, compare=False
    )

    @property
    def has_errors(self) -> bool:
        return any(cluster.error for cluster in self.clusters)


@dataclass(frozen=True)
class SummaryTable:
    """One table, with optional cluster-specific extras keyed by row label."""

    name: str
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    extras: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)


def footer(
    ref: str,
    sha: str,
    *,
    commit_unknown: bool = False,
    dirty: bool = False,
    source_label: str | None = None,
) -> str:
    """Render the fixed explanatory footer for one source snapshot."""

    commit = "commit unknown" if commit_unknown else sha[:7]
    source = source_label or ref
    line = f"Source: {OAC_APPS_REPOSITORY} @ {source} ({commit})."
    if dirty:
        line += " The local checkout has uncommitted changes."
    return (
        FOOTER_PREFIX
        + line
        + FOOTER_SUFFIX
    )


def inventory_footer(inventory: ChartInventory) -> str:
    """Render the footer for a collected inventory source."""

    return footer(
        inventory.ref,
        inventory.sha,
        commit_unknown=inventory.commit_unknown,
        dirty=inventory.dirty,
        source_label=inventory.source_label,
    )


def environment_name(hub: str) -> str:
    """Strip the infra suffix that distinguishes a hub directory name."""

    return hub[: -len("-infra")] if hub.endswith("-infra") else hub


def hub_directories(tree: dict[str, Any]) -> list[str]:
    """Return every hub directory named under values/."""

    return sorted(
        {
            path.split("/")[1]
            for path in tree
            if path.startswith("values/") and len(path.split("/")) >= 3
        }
    )


def workload_directories(tree: dict[str, Any]) -> dict[str, list[str]]:
    """Map each hub to the directories under hosted-clusters/ with values.yaml."""

    workloads: dict[str, list[str]] = {}
    for path in tree:
        parts = path.split("/")
        if (
            len(parts) == 4
            and parts[0] == "hosted-clusters"
            and parts[3] == "values.yaml"
        ):
            workloads.setdefault(parts[1], []).append(parts[2])
    return {hub: sorted(names) for hub, names in workloads.items()}


def _github_reader(client: GitHubClient, progress: Any) -> feature_charts.TextReader:
    cache: dict[str, str | None] = {}

    def read(path: str) -> tuple[str | None, str | None]:
        if path in cache:
            text = cache[path]
            return text, None if text is not None else f"{path} is unavailable."
        if progress is not None:
            progress("oac-apps charts", f"read {path}", OAC_APPS_REPOSITORY, path)
        try:
            client.resolve_commit(OAC_APPS_REPOSITORY)
            text, error = client.get_file(OAC_APPS_REPOSITORY, path), None
        except (GitHubError, AssertionError) as exc:
            if "(404)" in str(exc):
                error = f"{OAC_APPS_REPOSITORY}/{path} is absent or unavailable."
            else:
                error = f"{path} could not be read: {exc}"
            text = None
        cache[path] = text
        return text, error

    return read


def _application_set_files(tree: dict[str, Any], prefix: str) -> list[str]:
    return sorted(
        path
        for path in tree
        if path.startswith(prefix) and path.endswith((".yaml", ".yml"))
    )


def _hub_chart_lists(
    tree: dict[str, Any], read: feature_charts.TextReader
) -> tuple[list[HubChartList], list[str]]:
    """Discover every hub ApplicationSet that installs component charts."""

    lists: list[HubChartList] = []
    unrecognized: list[str] = []
    for path in _application_set_files(tree, HUB_TEMPLATES_PREFIX):
        text, _error = read(path)
        if text is None:
            unrecognized.append(path)
            continue
        kind = feature_charts.classify_application_set(text, path)
        if kind == "unknown":
            unrecognized.append(path)
            continue
        if kind != "component" or not feature_charts.has_component_source(text):
            continue
        stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        parsed = feature_charts.parse_application_set(text, stem, path)
        lists.append(
            HubChartList(
                name=feature_charts.application_set_name(text, stem),
                components=parsed.components,
                gate_path=feature_charts.hub_gate_path(text),
                value_files=parsed.value_files,
                manifest_path=path,
                template_name=parsed.template_name,
                release_name=parsed.release_name,
                destination_namespace=parsed.destination_namespace,
                elements=parsed.elements,
                parameters=parsed.parameters,
            )
        )
    return lists, unrecognized


def _unrecognized_application_sets(
    tree: dict[str, Any], read: feature_charts.TextReader
) -> tuple[str, ...]:
    """Return every template file in either directory that has no known shape."""

    unrecognized: list[str] = []
    for prefix in (HUB_TEMPLATES_PREFIX, MANAGED_TEMPLATES_PREFIX):
        for path in _application_set_files(tree, prefix):
            text, _error = read(path)
            if text is None or (
                feature_charts.classify_application_set(text, path) == "unknown"
            ):
                unrecognized.append(path)
    return tuple(sorted(unrecognized))


def _hub_applies(item: HubChartList, hub: str, tree: dict[str, Any]) -> bool:
    if item.gate_path is None:
        return True
    return feature_charts.gated_path_for_hub(item.gate_path, hub) in tree


def _hub_rows(
    tree: dict[str, Any],
    hub: str,
    chart_lists: list[HubChartList],
    read: feature_charts.TextReader | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in chart_lists:
        if not _hub_applies(item, hub, tree):
            continue
        for chart in dict.fromkeys(item.components):
            rows.append(_row(tree, hub, chart, item.name, "hub", read))
    prefix = f"apps/{hub}/"
    files = sorted(
        path
        for path in tree
        if path.startswith(prefix) and "/" not in path[len(prefix) :]
    )
    for path in files:
        stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        rows.append(_row(tree, hub, stem, "cluster-apps", "drop-in", read))
    return rows


def _undeployed_chart_data(
    tree: dict[str, Any], read: feature_charts.TextReader
) -> tuple[tuple[dict[str, Any], ...], tuple[str, ...]]:
    """Classify whole-repository charts as deployed, library, or undeployed."""

    charts = sorted(
        {
            parts[-2]
            for path in tree
            if (parts := path.split("/")) and len(parts) >= 3
            and parts[0] == "charts"
            and parts[-1] == "Chart.yaml"
        }
    )
    template_texts: list[tuple[str, str]] = []
    for path in _application_set_files(tree, APPLICATIONSET_PREFIX):
        text, _error = read(path)
        if text is not None:
            template_texts.append((path, text))
    app_texts: list[str] = []
    for path in sorted(
        path for path in tree if path.startswith("apps/")
    ):
        text, _error = read(path)
        if text is not None:
            app_texts.append(text)

    deployed: set[str] = set()
    commented_by_chart: dict[str, set[str]] = {}
    for path, text in template_texts:
        deployed.update(feature_charts.parse_application_set(text).components)
        deployed.update(feature_charts._LITERAL_CHART.findall(text))
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("#"):
                continue
            match = re.search(
                r"component:\s*([a-z0-9-]+)\s*$",
                stripped.lstrip("#").strip(),
            )
            if match:
                name = match.group(1)
                commented_by_chart.setdefault(name, set()).add(path)
    for text in app_texts:
        deployed.update(feature_charts._LITERAL_CHART.findall(text))

    dependencies: set[str] = set()
    for chart in charts:
        text, _error = read(f"charts/{chart}/Chart.yaml")
        if text is None:
            continue
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            continue
        if not isinstance(data, dict):
            continue
        for dependency in data.get("dependencies") or ():
            if not isinstance(dependency, dict):
                continue
            name = dependency.get("name")
            repository = dependency.get("repository")
            if (
                isinstance(name, str)
                and name != chart
                and isinstance(repository, str)
                and repository.startswith("file://")
            ):
                dependencies.add(name)
    library = tuple(sorted(dependencies & set(charts)))
    deployed.update(library)

    rows: list[dict[str, Any]] = []
    for chart in charts:
        if chart in deployed:
            continue
        values_files = tuple(
            path
            for path in sorted(tree)
            if len(path.split("/")) in (3, 4)
            and path.split("/")[0] == "values"
            and path.split("/")[-1] == f"{chart}.yaml"
        )
        commented_in = tuple(sorted(commented_by_chart.get(chart, ())))
        rows.append(
            {
                "chart": chart,
                "values_files": list(values_files),
                "commented_out_in": list(commented_in),
            }
        )
    return tuple(rows), library


def _row(
    tree: dict[str, Any],
    hub: str,
    chart: str,
    application_set: str,
    feature_label: str,
    read: feature_charts.TextReader | None = None,
) -> dict[str, Any]:
    hub_values_path = f"values/{hub}/{chart}.yaml"
    cluster_values_path = f"values/{hub}/local-cluster/{chart}.yaml"
    enabled = True
    if read is not None:
        enabled = feature_charts.chart_enabled(
            tree,
            (
                f"charts/{chart}/values.yaml",
                hub_values_path,
                cluster_values_path,
            ),
            read,
        )
    return {
        "chart": chart,
        "application_set": application_set,
        "placement": None,
        "feature_label": feature_label,
        "hub_values_file": hub_values_path in tree,
        "cluster_values_file": cluster_values_path in tree,
        "unmet_required_values": [],
        "component": application_set == "hub-components",
        "enabled": enabled,
    }


def _first_existing_layer(
    tree: Mapping[str, Any],
    layers: Sequence[feature_charts.ValueFileLayer],
    *,
    cluster_level: bool,
) -> str | None:
    """Return the first listed file in one layer that exists in the tree."""

    for layer in layers:
        if layer.cluster_level == cluster_level and layer.path in tree:
            return layer.path
    return None


def _value_file_paths(
    rows: Sequence[dict[str, Any]],
    hub: str,
    cluster: str,
    *,
    tree: Mapping[str, Any] | None = None,
    sources: Mapping[str, ChartManifest] | None = None,
) -> dict[str, tuple[str | None, str | None]]:
    """Retain exact values paths outside the shared chart-row dictionaries.

    Workload rows pass the per-chart manifests, so the paths follow the
    ApplicationSet's ``valueFiles`` in order; callers without sources keep the
    conventional hub and cluster paths.
    """

    paths: dict[str, tuple[str | None, str | None]] = {}
    for row in rows:
        chart = str(row.get("chart") or "")
        if not chart:
            continue
        if tree is not None and sources is not None:
            source = sources.get(chart)
            layers = feature_charts.resolve_workload_value_files(
                source.value_files if source is not None else (),
                hub,
                cluster,
                chart,
            )
            paths.setdefault(
                chart,
                (
                    _first_existing_layer(
                        tree, layers, cluster_level=False
                    ),
                    _first_existing_layer(
                        tree, layers, cluster_level=True
                    ),
                ),
            )
            continue
        hub_path = f"values/{hub}/{chart}.yaml"
        cluster_path = f"values/{hub}/{cluster}/{chart}.yaml"
        paths.setdefault(
            chart,
            (
                hub_path if row.get("hub_values_file") else None,
                cluster_path if row.get("cluster_values_file") else None,
            ),
        )
    return paths


def _unresolved_render_input(
    chart: str, row: Mapping[str, Any]
) -> dict[str, Any]:
    """Describe a chart whose deploying manifest could not be found."""

    return {
        "chart_path": f"charts/{chart}",
        "manifest": None,
        "value_files": [],
        "value_files_resolved": False,
        "value_files_reason": UNRESOLVED_REASON.format(
            manifest=str(row.get("application_set") or "unknown manifest")
        ),
    }


_RENDER_NAME_KEYS = ("application_name", "release_name", "namespace")


def _unresolved_render_names() -> dict[str, Any]:
    """Report every render-input name as null and unresolved."""

    return {
        "helm_parameters": [],
        "application_name": None,
        "release_name": None,
        "namespace": None,
        "render_inputs_unresolved": list(_RENDER_NAME_KEYS),
    }


def _helm_parameter_entries(
    parameters: Sequence[tuple[str, str]],
    resolve: Callable[[str], str | None],
) -> tuple[list[dict[str, Any]], bool]:
    """Resolve one manifest's helm parameters, in manifest order.

    Returns the entries and whether every name and value resolved. An
    unresolved entry keeps its place with a null value.
    """

    entries: list[dict[str, Any]] = []
    resolved_all = True
    for name, value in parameters:
        resolved_name = resolve(name)
        resolved_value = resolve(value)
        if resolved_name is None or resolved_value is None:
            resolved_all = False
        entries.append({"name": resolved_name, "value": resolved_value})
    return entries, resolved_all


def _render_names(
    hub: str, cluster: str, chart: str, source: ChartManifest
) -> dict[str, Any]:
    """Resolve the names the deploying manifest gives the rendered release.

    ``application_name``, ``release_name`` and ``namespace`` are template
    scalars until the hub, cluster, chart and the element keys are
    substituted; every row whose manifest was found carries all of them.
    Argo CD falls back to the Application name when the manifest sets no
    release name, so a missing ``release_name`` or ``namespace`` is null but
    not unresolved. A manifest whose template declares no ``metadata.name``
    cannot name the generated Application, so ``application_name`` is null
    and listed as unresolved. ``helm_parameters`` resolves the same way and
    is listed only when one of its entries fails.
    """

    def resolve(value: str) -> str | None:
        return feature_charts.resolve_template_value(
            value, hub, cluster, chart, source.element
        )

    names: dict[str, Any] = {}
    unresolved: list[str] = []
    parameters, parameters_resolved = _helm_parameter_entries(
        source.parameters, resolve
    )
    names["helm_parameters"] = parameters
    for key, raw in (
        ("application_name", source.application_name),
        ("release_name", source.release_name),
        ("namespace", source.namespace),
    ):
        if raw is None:
            names[key] = None
            if key == "application_name":
                unresolved.append(key)
            continue
        resolved = resolve(raw)
        if resolved is None:
            names[key] = None
            unresolved.append(key)
        else:
            names[key] = resolved
    if not parameters_resolved:
        unresolved.append("helm_parameters")
    names["render_inputs_unresolved"] = unresolved
    return names


def _names_without_value_files(
    hub: str, cluster: str, chart: str, source: ChartManifest
) -> dict[str, Any]:
    """Resolve parameters but not names, when value files cannot resolve."""

    def resolve(value: str) -> str | None:
        return feature_charts.resolve_template_value(
            value, hub, cluster, chart, source.element
        )

    parameters, parameters_resolved = _helm_parameter_entries(
        source.parameters, resolve
    )
    unresolved = list(_RENDER_NAME_KEYS)
    if not parameters_resolved:
        unresolved.append("helm_parameters")
    return {
        "helm_parameters": parameters,
        "application_name": None,
        "release_name": None,
        "namespace": None,
        "render_inputs_unresolved": unresolved,
    }


def _render_input_for(
    tree: dict[str, Any],
    hub: str,
    cluster: str,
    chart: str,
    row: Mapping[str, Any],
    source: ChartManifest | None,
) -> dict[str, Any]:
    """Resolve one chart row to the inputs Argo CD renders it with.

    Only path resolution and a tree membership test happen here; no values
    file is read.
    """

    if source is None:
        return _unresolved_render_input(chart, row) | _unresolved_render_names()
    if source.error is not None:
        return {
            "chart_path": f"charts/{source.chart}",
            "manifest": source.path,
            "value_files": [],
            "value_files_resolved": False,
            "value_files_reason": source.error,
        } | _unresolved_render_names()
    chart = source.chart or chart
    files: list[dict[str, Any]] = []
    for entry in source.value_files:
        path = feature_charts.resolve_value_file(entry, hub, cluster, chart)
        if path is None:
            return {
                "chart_path": f"charts/{chart}",
                "manifest": source.path,
                "value_files": [],
                "value_files_resolved": False,
                "value_files_reason": UNRESOLVED_REASON.format(
                    manifest=source.path
                ),
            } | _names_without_value_files(hub, cluster, chart, source)
        files.append({"path": path, "exists": path in tree})
    return {
        "chart_path": f"charts/{chart}",
        "manifest": source.path,
        "value_files": files,
        "value_files_resolved": True,
    } | _render_names(hub, cluster, chart, source)


def _chart_render_inputs(
    tree: dict[str, Any],
    hub: str,
    cluster: str,
    rows: Sequence[dict[str, Any]],
    sources: Mapping[str, ChartManifest],
) -> dict[str, dict[str, Any]]:
    """Map each chart row to the inputs that would render it with Helm."""

    inputs: dict[str, dict[str, Any]] = {}
    for row in rows:
        row_chart = str(row.get("chart") or "")
        if not row_chart:
            continue
        source = sources.get(row_chart)
        chart = source.chart if source is not None else row_chart
        inputs.setdefault(
            row_chart,
            _render_input_for(tree, hub, cluster, chart, row, source),
        )
    return inputs


def _hosted_cluster_applications(
    tree: dict[str, Any], hub: str, read: feature_charts.TextReader
) -> tuple[dict[str, Any], ...]:
    """Describe the Applications the hub templates generate per hosted cluster.

    A template applies to a hub when its git ``directories`` generator lists
    the directories under ``hosted-clusters/<hub>/`` and its git ``files``
    gate, when present, exists for the hub. Ungated templates come first,
    then gated ones, and every hosted cluster directory of the hub is
    listed whether or not it is selected for display.
    """

    templates: list[feature_charts.HostedClusterTemplate] = []
    for path in _application_set_files(tree, HUB_TEMPLATES_PREFIX):
        text, _error = read(path)
        if text is None:
            continue
        template = feature_charts.parse_hosted_cluster_template(text, path)
        if template is None:
            continue
        directories = feature_charts.gated_path_for_hub(
            template.directories_path, hub
        )
        if not directories.startswith(f"hosted-clusters/{hub}/") or not directories.endswith("*"):
            continue
        if (
            template.gate_path is not None
            and feature_charts.gated_path_for_hub(template.gate_path, hub)
            not in tree
        ):
            continue
        templates.append(template)
    if not templates:
        return ()
    ungated = sorted(
        (item for item in templates if item.gate_path is None),
        key=lambda item: item.manifest_path,
    )
    gated = sorted(
        (item for item in templates if item.gate_path is not None),
        key=lambda item: item.manifest_path,
    )
    return tuple(
        _hosted_cluster_entry(tree, hub, cluster, template)
        for cluster in feature_charts.hosted_cluster_directories(tree, hub)
        for template in (*ungated, *gated)
    )


def _hosted_cluster_entry(
    tree: Mapping[str, Any],
    hub: str,
    cluster: str,
    template: feature_charts.HostedClusterTemplate,
) -> dict[str, Any]:
    """Resolve one hosted cluster's generated Application."""

    cluster_path = f"hosted-clusters/{hub}/{cluster}"

    def resolve(value: str) -> str | None:
        return feature_charts.resolve_hosted_value(
            value, hub, cluster, cluster_path, template.path_prefix
        )

    unresolved: list[str] = []
    names: dict[str, Any] = {}
    for key, raw in (
        ("application_name", template.application_name),
        ("release_name", template.release_name),
        ("namespace", template.namespace),
    ):
        if raw is None:
            names[key] = None
            if key == "application_name":
                unresolved.append(key)
            continue
        resolved = resolve(raw)
        names[key] = resolved
        if resolved is None:
            unresolved.append(key)
    parameters, parameters_resolved = _helm_parameter_entries(
        template.parameters, resolve
    )
    if not parameters_resolved:
        unresolved.append("helm_parameters")
    files: list[dict[str, Any]] = []
    value_files_resolved = True
    for entry in template.value_files:
        resolved = resolve(entry)
        if resolved is None:
            value_files_resolved = False
            break
        path = resolved.lstrip("/")
        files.append({"path": path, "exists": path in tree})
    if not value_files_resolved:
        files = []
    chart_path = resolve(template.chart_path) if template.chart_path else None
    return {
        "cluster": cluster,
        "chart": chart_path.rsplit("/", 1)[-1] if chart_path else None,
        "chart_path": chart_path,
        "manifest": template.manifest_path,
        **names,
        "value_files": files,
        "value_files_resolved": value_files_resolved,
        "helm_parameters": parameters,
        "render_inputs_unresolved": unresolved,
    }


def _kustomize_entry(
    tree: Mapping[str, Any],
    manifest: str,
    application_name: str | None,
    source_path: str | None,
    namespace: str | None,
    resolve: Callable[[str], str | None],
) -> dict[str, Any]:
    """Resolve one kustomize delivery."""

    path = resolve(source_path) if source_path is not None else None
    return {
        "application_name": (
            resolve(application_name) if application_name is not None else None
        ),
        "manifest": manifest,
        "path": path,
        "exists": path is not None and f"{path}/kustomization.yaml" in tree,
        "namespace": resolve(namespace) if namespace is not None else None,
    }


def _hub_kustomize_applications(
    tree: dict[str, Any], hub: str, read: feature_charts.TextReader
) -> tuple[dict[str, Any], ...]:
    """Describe the kustomize Applications a hub deploys to itself."""

    def resolve(value: str) -> str | None:
        return feature_charts.resolve_hub_value(value, hub)

    entries: list[dict[str, Any]] = []
    for path in _application_set_files(tree, HUB_TEMPLATES_PREFIX):
        text, _error = read(path)
        if text is None:
            continue
        application = feature_charts.parse_hub_application(text, path)
        if (
            application is None
            or application.source_path is None
            or not application.source_path.startswith("kustomize/")
        ):
            continue
        entries.append(
            _kustomize_entry(
                tree,
                path,
                application.application_name,
                application.source_path,
                application.namespace,
                resolve,
            )
        )
    return tuple(entries)


def _workload_kustomize_applications(
    tree: dict[str, Any],
    hub: str,
    workload: str,
    labels: Any,
    placements: list[feature_charts.Placement],
    application_sets: Sequence[feature_charts.ApplicationSet],
) -> tuple[dict[str, Any], ...]:
    """Describe the kustomize deliveries a workload's placements select."""

    def resolve(value: str) -> str | None:
        return feature_charts.resolve_template_value(value, hub, workload, "")

    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for application_set, _generator in feature_charts.selected_generators(
        tree, hub, workload, labels, placements, list(application_sets)
    ):
        if application_set.kustomize_path is None or application_set.name in seen:
            continue
        seen.add(application_set.name)
        entries.append(
            _kustomize_entry(
                tree,
                application_set.manifest_path,
                application_set.template_name,
                application_set.kustomize_path,
                application_set.destination_namespace,
                resolve,
            )
        )
    return tuple(entries)


def _json_chart_rows(
    cluster: ChartCluster,
    details: chart_details.ClusterDetails | None = None,
) -> list[dict[str, Any]]:
    """Merge render inputs into copies of the shared rows, for JSON only."""

    rows: list[dict[str, Any]] = []
    for row in cluster.rows:
        chart = str(row.get("chart") or "")
        render_input = cluster.render_inputs.get(chart, {})
        merged = dict(row)
        merged.update(render_input)
        values = details.values.get(chart) if details is not None else None
        if values is not None:
            merged["default_values"] = {
                "path": values.defaults_path,
                "exists": values.defaults_exists,
                "values": values.defaults_values,
            }
            if values.resolved:
                files: list[dict[str, Any]] = []
                for index, item in enumerate(render_input.get("value_files") or ()):
                    copied = dict(item)
                    if index < len(values.files):
                        layer = values.files[index]
                        if layer.readable:
                            copied["sets"] = layer.sets
                            copied["changed"] = layer.changed
                            copied["added"] = layer.added
                            copied["restated"] = layer.restated
                    files.append(copied)
                merged["value_files"] = files
        rows.append(merged)
    return rows


def _cluster_overrides(
    tree: dict[str, Any],
    hub: str,
    cluster: str,
    rows: Sequence[dict[str, Any]],
    sources: dict[str, ChartManifest],
    read: feature_charts.TextReader,
    selected: Sequence[str] = (),
) -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, str], ...]]:
    """Build per-chart override entries and the charts left uncompared."""

    wanted = set(selected)
    entries: list[dict[str, Any]] = []
    not_compared: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in rows:
        row_chart = str(row.get("chart") or "")
        source = sources.get(row_chart)
        chart = source.chart if source is not None else row_chart
        if (
            not chart
            or chart in seen
            or (wanted and chart not in wanted and row_chart not in wanted)
        ):
            continue
        seen.add(chart)
        if source is None:
            not_compared.append(
                {
                    "chart": chart,
                    "reason": UNRESOLVED_REASON.format(
                        manifest=str(row.get("application_set") or "unknown manifest")
                    ),
                }
            )
            continue
        if source.error is not None:
            not_compared.append({"chart": chart, "reason": source.error})
            continue

        resolved: list[str] = []
        unresolved = not source.value_files
        for entry in source.value_files:
            path = feature_charts.resolve_value_file(entry, hub, cluster, chart)
            if path is None:
                unresolved = True
                break
            resolved.append(path)
        if unresolved:
            not_compared.append(
                {
                    "chart": chart,
                    "reason": UNRESOLVED_REASON.format(manifest=source.path),
                }
            )
            continue
        if any(not path.startswith("values/") for path in resolved):
            not_compared.append({"chart": chart, "reason": HOSTED_CLUSTERS_REASON})
            continue

        files = [path for path in resolved if path in tree]
        defaults = feature_charts.read_values_file(
            tree, f"charts/{chart}/values.yaml", read
        )
        layers = [
            (path, feature_charts.read_values_file(tree, path, read))
            for path in files
        ]
        compared = chart_overrides.override_rows(defaults, layers)
        entries.append(
            {
                "chart": chart,
                "manifest": source.path,
                "files": files,
                "overrides": [
                    item for item in compared if item["status"] != chart_overrides.RESTATED
                ],
                "restated": sum(
                    1
                    for item in compared
                    if item["status"] == chart_overrides.RESTATED
                ),
            }
        )
    return tuple(entries), tuple(not_compared)


def _drop_in_manifest(
    path: str, fallback_chart: str, read: feature_charts.TextReader
) -> ChartManifest:
    """Read the chart source and value files from one apps/<hub> drop-in."""

    not_helm = NOT_HELM_REASON.format(manifest=path)
    text, _error = read(path)
    if text is None:
        return ChartManifest(fallback_chart, path, error=not_helm)
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return ChartManifest(fallback_chart, path, error=not_helm)
    if not isinstance(data, dict) or data.get("kind") != "Application":
        return ChartManifest(fallback_chart, path, error=not_helm)
    metadata = data.get("metadata")
    application_name = metadata.get("name") if isinstance(metadata, dict) else None
    spec = data.get("spec")
    source = spec.get("source") if isinstance(spec, dict) else None
    chart_path = source.get("path") if isinstance(source, dict) else None
    match = (
        re.fullmatch(r"charts/([^/]+)", chart_path)
        if isinstance(chart_path, str)
        else None
    )
    if match is None or "{{" in match.group(1):
        return ChartManifest(fallback_chart, path, error=not_helm)
    helm = source.get("helm") if isinstance(source, dict) else None
    raw_files = helm.get("valueFiles") if isinstance(helm, dict) else None
    value_files = (
        tuple(item for item in raw_files if isinstance(item, str))
        if isinstance(raw_files, list)
        else ()
    )
    raw_parameters = helm.get("parameters") if isinstance(helm, dict) else None
    parameters = (
        tuple(
            (
                str(item.get("name")),
                _drop_in_parameter_text(item.get("value")),
            )
            for item in raw_parameters
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        )
        if isinstance(raw_parameters, list)
        else ()
    )
    destination = spec.get("destination") if isinstance(spec, dict) else None
    namespace = (
        destination.get("namespace") if isinstance(destination, dict) else None
    )
    release_name = helm.get("releaseName") if isinstance(helm, dict) else None
    return ChartManifest(
        match.group(1),
        path,
        value_files=value_files,
        application_name=_text_or_none(application_name),
        release_name=_text_or_none(release_name),
        namespace=_text_or_none(namespace),
        parameters=parameters,
    )


def _drop_in_parameter_text(value: Any) -> str:
    """Return one drop-in parameter value as template text."""

    if isinstance(value, str):
        return value
    return "" if value is None else str(value)


def _text_or_none(value: Any) -> str | None:
    """Return a non-empty string, or None for anything else."""

    return value if isinstance(value, str) and value else None


def _hub_override_sources(
    tree: dict[str, Any],
    hub: str,
    chart_lists: Sequence[HubChartList],
    read: feature_charts.TextReader,
) -> dict[str, ChartManifest]:
    """Map hub row chart names to the manifests that deploy them."""

    sources: dict[str, ChartManifest] = {}
    for item in chart_lists:
        if not _hub_applies(item, hub, tree):
            continue
        for chart in dict.fromkeys(item.components):
            sources.setdefault(
                chart,
                ChartManifest(
                    chart,
                    item.manifest_path,
                    item.value_files,
                    application_name=item.template_name,
                    release_name=item.release_name,
                    namespace=item.destination_namespace,
                    element=feature_charts.element_keys(item.elements, chart),
                    parameters=item.parameters,
                ),
            )
    prefix = f"apps/{hub}/"
    for path in sorted(
        path
        for path in tree
        if path.startswith(prefix) and "/" not in path[len(prefix) :]
    ):
        stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        sources.setdefault(stem, _drop_in_manifest(path, stem, read))
    return sources


def _workload_override_sources(
    rows: Sequence[dict[str, Any]],
    application_sets: Sequence[feature_charts.ApplicationSet],
) -> dict[str, ChartManifest]:
    """Map workload row chart names to their selected ApplicationSet."""

    by_name = {item.name: item for item in application_sets}
    sources: dict[str, ChartManifest] = {}
    for row in rows:
        chart = str(row.get("chart") or "")
        item = by_name.get(str(row.get("application_set") or ""))
        if chart and item is not None:
            sources.setdefault(
                chart,
                ChartManifest(
                    chart,
                    item.manifest_path,
                    item.value_files,
                    application_name=item.template_name,
                    release_name=item.release_name,
                    namespace=item.destination_namespace,
                    element=feature_charts.element_keys(item.elements, chart),
                    parameters=item.parameters,
                ),
            )
    return sources


def _workload_labels(
    hub: str, workload: str, read: feature_charts.TextReader
) -> tuple[Any, str | None]:
    path = f"hosted-clusters/{hub}/{workload}/values.yaml"
    text, error = read(path)
    if text is None:
        return None, error or f"{path} is unavailable."
    try:
        values = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return None, f"{path} could not be parsed: {exc}"
    if not isinstance(values, dict):
        return None, f"{path} is not a YAML mapping."
    return values.get("clusterLabels"), None


def _select_scope(
    tree: dict[str, Any],
    environment: str | None,
    workload: str | None,
    deployment_patterns: Sequence[str] = (),
    all_clusters: bool = False,
    test_clusters: Sequence[str] = (),
) -> tuple[
    list[str],
    dict[str, list[str]],
    str,
    tuple[str, ...],
    tuple[str, ...],
]:
    hubs = hub_directories(tree)
    workloads = workload_directories(tree)
    explicit_tests = set(test_clusters)
    test_hubs = sorted(explicit_tests.intersection(hubs))
    if test_hubs:
        raise RegistryError(
            f"cluster_scope.test_clusters names hub {test_hubs[0]}; "
            "hubs are scoped by deployment_hub_patterns"
        )

    def deployment(hub: str) -> bool:
        return any(
            fnmatch.fnmatchcase(hub, pattern)
            for pattern in deployment_patterns
        )

    if environment is not None:
        selected = [
            hub
            for hub in hubs
            if hub == environment or environment_name(hub) == environment
        ]
        if not selected:
            known = ", ".join(environment_name(hub) for hub in hubs)
            raise ChartInventoryError(
                f"unknown environment: {environment}. Known environments: {known}"
            )
        hubs = selected
        scope = "environment"
        hidden: list[str] = []
    elif all_clusters or not deployment_patterns:
        scope = "all"
        hidden = []
    else:
        scope = "deployment"
        hidden = sorted(
            name
            for hub in hubs
            for name in (hub, *workloads.get(hub, []))
            if not deployment(hub) or name in explicit_tests
        )
        hubs = [hub for hub in hubs if deployment(hub)]

    test_clusters = tuple(
        sorted(
            name
            for hub in hubs
            for name in (hub, *workloads.get(hub, []))
            if not deployment(hub) or name in explicit_tests
        )
    )
    if scope == "deployment":
        test_clusters = tuple(hidden)
        workloads = {
            hub: [name for name in names if name not in explicit_tests]
            for hub, names in workloads.items()
        }

    if workload is not None:
        if environment is None:
            raise ChartInventoryError("--workload requires an environment")
        base = environment_name(environment)
        candidates = [
            name for hub in hubs for name in workloads.get(hub, [])
        ]
        matches = [
            name
            for name in candidates
            if name == workload
            or name == f"{base}-{workload}"
        ]
        if len(matches) != 1:
            known = ", ".join(candidates) or "(none)"
            raise ChartInventoryError(
                f"unknown workload cluster: {workload}. Known workload clusters: {known}"
            )
        workloads = {
            hub: [name for name in names if name == matches[0]]
            for hub, names in workloads.items()
            if matches[0] in names
        }
        hubs = [hub for hub in hubs if hub in workloads]
        test_clusters = tuple(
            name for name in test_clusters if name in {*hubs, matches[0]}
        )
    return hubs, workloads, scope, tuple(hidden), test_clusters


def _infrastructure_clusters(
    hubs: Sequence[str],
    workloads: Mapping[str, Sequence[str]],
    read: feature_charts.TextReader,
) -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    """Group the selected KubeVirt guests by infrastructure workload and hub."""

    guests: dict[tuple[str, str], set[str]] = {}
    for hub in hubs:
        for workload in workloads.get(hub, ()):
            text, _error = read(f"hosted-clusters/{hub}/{workload}/values.yaml")
            try:
                values = yaml.safe_load(text) if text is not None else None
            except yaml.YAMLError:
                continue
            platform = values.get("platform") if isinstance(values, dict) else None
            if not isinstance(platform, dict) or str(platform.get("type")).lower() != "kubevirt":
                continue
            kubevirt = platform.get("kubevirt")
            secret = kubevirt.get("infraKubeConfigSecretName") if isinstance(kubevirt, dict) else None
            if not isinstance(secret, str) or not secret.endswith("-kubeconfig"):
                continue
            infrastructure = secret.removesuffix("-kubeconfig")
            if infrastructure:
                guests.setdefault((infrastructure, hub), set()).add(workload)
    return tuple(
        (infrastructure, hub, tuple(sorted(names)))
        for (infrastructure, hub), names in sorted(guests.items())
    )


def collect_chart_inventory(
    client: GitHubClient,
    environment: str | None = None,
    workload: str | None = None,
    progress: Any = None,
    include_overrides: bool = False,
    charts: Sequence[str] = (),
    deployment_patterns: Sequence[str] = (),
    all_clusters: bool = False,
    test_clusters: Sequence[str] = (),
) -> ChartInventory:
    """Read oac-apps and build the chart rows for the selected clusters."""

    try:
        tree = client.get_tree(OAC_APPS_REPOSITORY)
    except (GitHubError, AssertionError) as exc:
        raise ChartInventoryError(
            f"{OAC_APPS_REPOSITORY} tree could not be read: {exc}"
        ) from exc
    hubs, workloads, scope, hidden_clusters, test_clusters = _select_scope(
        tree,
        environment,
        workload,
        deployment_patterns,
        all_clusters,
        test_clusters,
    )
    read = _github_reader(client, progress)

    hub_chart_lists: list[HubChartList] = []
    if hubs:
        hub_chart_lists, _hub_errors = _hub_chart_lists(tree, read)
    unrecognized = _unrecognized_application_sets(tree, read)
    undeployed_charts, library_charts = _undeployed_chart_data(tree, read)

    application_sets: list[feature_charts.ApplicationSet] = []
    application_set_errors: list[str] = []
    if any(workloads.get(hub) for hub in hubs):
        application_sets, application_set_errors = (
            feature_charts.load_application_sets(tree, read)
        )

    placement_paths = feature_charts.placement_file_paths(tree)
    clusters: list[ChartCluster] = []
    for hub in hubs:
        if workload is None:
            hub_rows = tuple(_hub_rows(tree, hub, hub_chart_lists, read))
            hub_sources = _hub_override_sources(
                tree, hub, hub_chart_lists, read
            )
            override_charts: tuple[dict[str, Any], ...] = ()
            not_compared: tuple[dict[str, str], ...] = ()
            if include_overrides:
                override_charts, not_compared = _cluster_overrides(
                    tree,
                    hub,
                    hub,
                    hub_rows,
                    hub_sources,
                    read,
                    charts,
                )
            clusters.append(
                ChartCluster(
                    name=hub,
                    kind="hub",
                    environment=environment_name(hub),
                    rows=hub_rows,
                    override_charts=override_charts,
                    not_compared=not_compared,
                    value_file_paths=_value_file_paths(
                        hub_rows, hub, "local-cluster"
                    ),
                    render_inputs=_chart_render_inputs(
                        tree, hub, hub, hub_rows, hub_sources
                    ),
                    hosted_cluster_applications=_hosted_cluster_applications(
                        tree, hub, read
                    ),
                    kustomize_applications=_hub_kustomize_applications(
                        tree, hub, read
                    ),
                    hub=hub,
                )
            )
        placements, placement_error = feature_charts.load_placements(
            placement_paths.get(hub, {}), read
        )
        for name in workloads.get(hub, []):
            error = None
            rows: list[dict[str, Any]] = []
            if application_set_errors:
                error = "Application-set templates could not be read: " + " ".join(
                    application_set_errors
                )
            elif not application_sets:
                error = "No managed ApplicationSet templates exist in the oac-apps tree."
            elif placement_error is not None:
                error = placement_error
            else:
                labels, label_error = _workload_labels(hub, name, read)
                if label_error is not None:
                    error = label_error
                else:
                    rows = feature_charts.workload_chart_rows(
                        tree,
                        hub,
                        name,
                        labels,
                        placements or [],
                        application_sets,
                        read,
                    )
            override_charts = ()
            not_compared = ()
            kustomize: tuple[dict[str, Any], ...] = ()
            if error is None:
                kustomize = _workload_kustomize_applications(
                    tree,
                    hub,
                    name,
                    labels,
                    placements or [],
                    application_sets,
                )
            workload_sources = _workload_override_sources(rows, application_sets)
            if include_overrides:
                override_charts, not_compared = _cluster_overrides(
                    tree,
                    hub,
                    name,
                    rows,
                    workload_sources,
                    read,
                    charts,
                )
            clusters.append(
                ChartCluster(
                    name=name,
                    kind="workload",
                    environment=environment_name(hub),
                    rows=tuple(rows),
                    error=error,
                    override_charts=override_charts,
                    not_compared=not_compared,
                    value_file_paths=_value_file_paths(
                        rows,
                        hub,
                        name,
                        tree=tree,
                        sources=workload_sources,
                    ),
                    render_inputs=_chart_render_inputs(
                        tree, hub, name, rows, workload_sources
                    ),
                    kustomize_applications=kustomize,
                    hub=hub,
                )
            )

    try:
        sha = client.resolve_commit(OAC_APPS_REPOSITORY)
    except (GitHubError, AssertionError) as exc:
        raise ChartInventoryError(
            f"{OAC_APPS_REPOSITORY} commit could not be resolved: {exc}"
        ) from exc
    commit_is_unknown = getattr(client, "commit_is_unknown", None)
    checkout_is_dirty = getattr(client, "checkout_is_dirty", None)
    source_label_for = getattr(client, "source_label", None)
    commit_unknown = bool(
        commit_is_unknown(OAC_APPS_REPOSITORY)
        if callable(commit_is_unknown)
        else False
    )
    dirty = bool(
        checkout_is_dirty(OAC_APPS_REPOSITORY)
        if callable(checkout_is_dirty)
        else False
    )
    source_label = (
        str(source_label_for(OAC_APPS_REPOSITORY))
        if callable(source_label_for)
        else None
    )
    return ChartInventory(
        ref=client.ref_for(OAC_APPS_REPOSITORY),
        sha=sha,
        clusters=tuple(clusters),
        workload_counts=tuple(
            (hub, len(workloads.get(hub, []))) for hub in hubs
        ),
        compliance_hubs=tuple(
            hub
            for hub in hubs
            if f"hosted-clusters/{hub}/compliance.yaml" in tree
        ),
        unrecognized=unrecognized,
        undeployed_charts=undeployed_charts,
        library_charts=library_charts,
        scope=scope,
        hidden_clusters=hidden_clusters,
        test_clusters=test_clusters,
        gated_application_sets=tuple(sorted({
            application_set.name
            for application_set in application_sets
            if any(generator.gate_path is not None for generator in application_set.generator_entries)
        })),
        infrastructure_clusters=_infrastructure_clusters(hubs, workloads, read),
        commit_unknown=commit_unknown,
        dirty=dirty,
        source_label=source_label,
        tree=tree,
        read=read,
    )


_COLUMNS = (
    "Chart",
    "Application set",
    "Placement",
    "Feature label",
    "Hub values",
    "Cluster values",
    "Unmet required values",
    "Enabled",
)


def _row_values(row: dict[str, Any]) -> list[str]:
    return [
        str(row.get("chart") or "-"),
        str(row.get("application_set") or "-"),
        str(row.get("placement") or "-"),
        str(row.get("feature_label") or "-"),
        "yes" if row.get("hub_values_file") else "no",
        "yes" if row.get("cluster_values_file") else "no",
        ", ".join(row.get("unmet_required_values") or []) or "-",
        "yes" if row.get("enabled", True) else "no",
    ]


def _github_path_url(path: str, sha: str, *, directory: bool = False) -> str:
    kind = "tree" if directory else "blob"
    return f"https://github.com/{OAC_APPS_REPOSITORY}/{kind}/{sha}/{path}"


def _markdown_chart_cell(chart: str, sha: str) -> str:
    url = _github_path_url(f"charts/{chart}", sha, directory=True)
    return f"[{chart}]({url})"


def _markdown_values_cell(path: str | None, sha: str) -> str:
    if not path:
        return "yes"
    url = _github_path_url(path, sha)
    return f"[yes]({url})"


def markdown_row_values(
    row: dict[str, Any],
    sha: str,
    value_paths: tuple[str | None, str | None] | None = None,
) -> list[str]:
    chart = str(row.get("chart") or "-")
    hub_path, cluster_path = value_paths or (None, None)
    return [
        _markdown_chart_cell(chart, sha),
        str(row.get("application_set") or "-"),
        str(row.get("placement") or "-"),
        str(row.get("feature_label") or "-"),
        (
            _markdown_values_cell(hub_path, sha)
            if row.get("hub_values_file")
            else "no"
        ),
        (
            _markdown_values_cell(cluster_path, sha)
            if row.get("cluster_values_file")
            else "no"
        ),
        ", ".join(row.get("unmet_required_values") or []) or "-",
        "yes" if row.get("enabled", True) else "no",
    ]


def _text_table(rows: list[dict[str, Any]]) -> list[str]:
    return render_text_table(_COLUMNS, [_row_values(row) for row in rows], max_width=120)


def _render_cluster_text(inventory: ChartInventory) -> str:
    if not inventory.clusters and inventory.hidden_clusters:
        return _no_deployment_clusters_line(inventory) + "\n"
    lines: list[str] = []
    for cluster in inventory.clusters:
        lines.append(f"{cluster.name} · {cluster.kind}")
        if cluster.error:
            lines.append(f"  Error: {cluster.error}")
            lines.append("")
        else:
            lines.append("  Received charts:")
            append_text_table(
                lines,
                _COLUMNS,
                [_row_values(row) for row in cluster.rows],
                max_width=120,
            )
    if inventory.unrecognized:
        lines.append(_unrecognized_line(inventory))
        lines.append("")
    lines.append(inventory_footer(inventory))
    scope_note = _scope_note(inventory)
    if scope_note:
        lines.append(scope_note)
    return "\n".join(lines) + "\n"


_OVERRIDE_COLUMNS = ("Key", "Status", "Default", "Value", "Set in")


def _override_values(row: dict[str, Any]) -> list[str]:
    default = row.get("default")
    return [
        str(row["key"]),
        str(row["status"]),
        "-" if "default" not in row else _truncated_default(default),
        _truncated_default(row["value"]),
        str(row.get("source") or "-"),
    ]


def _override_markdown_values(
    row: dict[str, Any], sha: str | None = None
) -> list[str]:
    """Render override cells as escaped Markdown code spans."""

    default = (
        "-"
        if "default" not in row
        else _truncated_default(row["default"])
    )
    key, value, source = (
        str(row["key"]),
        _truncated_default(row["value"]),
        str(row.get("source") or "-"),
    )
    status = _override_cell(str(row["status"]))
    source_cell = _override_cell(
        _code_span(source)
        if not sha or source == "-"
        else f"[{_code_span(source)}]({_github_path_url(source, sha)})"
    )
    return [
        _override_cell(_code_span(key)),
        status,
        _override_cell(_code_span(default)),
        _override_cell(_code_span(value)),
        source_cell,
    ]


def _cluster_override_summary(cluster: ChartCluster) -> list[str]:
    no_overrides = [
        str(entry["chart"]) for entry in cluster.override_charts if not entry["overrides"]
    ]
    restated = sum(int(entry["restated"]) for entry in cluster.override_charts)
    return [
        "  Charts with no overrides: " + (", ".join(no_overrides) or "(none)"),
        f"  Restated values not shown: {restated}",
        "  Not compared: "
        + (
            "; ".join(
                f"{item['chart']} ({item['reason']})"
                for item in cluster.not_compared
            )
            or "(none)"
        ),
    ]


_DEFAULT_WIDTH = 60


def _truncated_default(value: Any) -> str:
    """Render a value as compact JSON shortened to 60 characters."""

    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return text if len(text) <= _DEFAULT_WIDTH else text[: _DEFAULT_WIDTH - 1] + "…"


def _override_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def _code_span(value: str) -> str:
    """Wrap a value in a markdown code span, widening it for backticks."""

    if "`" not in value:
        return f"`{value}`"
    fence = "``"
    while fence in value:
        fence += "`"
    return f"{fence} {value} {fence}"


def _render_overrides_text(inventory: ChartInventory) -> str:
    lines: list[str] = []
    for cluster in inventory.clusters:
        lines.append(f"{cluster.name} · {cluster.kind}")
        if cluster.error:
            lines.append(f"  Error: {cluster.error}")
            lines.append("")
            continue
        for entry in cluster.override_charts:
            if not entry["overrides"]:
                continue
            lines.append(f"  Chart: {entry['chart']}")
            append_text_table(
                lines,
                _OVERRIDE_COLUMNS,
                [_override_values(row) for row in entry["overrides"]],
                indent=4,
                max_width=120,
            )
        lines.extend(_cluster_override_summary(cluster))
        lines.append("")
    if inventory.unrecognized:
        lines.append(_unrecognized_line(inventory))
        lines.append("")
    lines.append(inventory_footer(inventory))
    scope_note = _scope_note(inventory)
    if scope_note:
        lines.append(scope_note)
    lines.append(OVERRIDES_SCOPE_NOTE)
    return "\n".join(lines) + "\n"


def _render_overrides_markdown(inventory: ChartInventory) -> str:
    lines: list[str] = []
    for cluster in inventory.clusters:
        lines.append(f"## {cluster.name} ({cluster.kind})")
        lines.append("")
        if cluster.error:
            lines.append(f"Error: {cluster.error}")
            lines.append("")
            continue
        for entry in cluster.override_charts:
            if not entry["overrides"]:
                continue
            lines.append(f"### {entry['chart']}")
            lines.append("")
            lines.extend(
                markdown_table(
                    list(_OVERRIDE_COLUMNS),
                    [
                        _override_markdown_values(row, inventory.sha)
                        for row in entry["overrides"]
                    ],
                    escape_cells=False,
                )
            )
            lines.append("")
        no_overrides = [
            str(entry["chart"])
            for entry in cluster.override_charts
            if not entry["overrides"]
        ]
        restated = sum(int(entry["restated"]) for entry in cluster.override_charts)
        lines.append(
            "Charts with no overrides: " + (", ".join(no_overrides) or "(none)")
        )
        lines.append("")
        lines.append(f"Restated values not shown: {restated}")
        lines.append("")
        lines.append(
            "Not compared: "
            + (
                "; ".join(
                    f"{item['chart']} ({item['reason']})"
                    for item in cluster.not_compared
                )
                or "(none)"
            )
        )
        lines.append("")
    if inventory.unrecognized:
        lines.append(_unrecognized_line(inventory))
        lines.append("")
    lines.append(inventory_footer(inventory))
    scope_note = _scope_note(inventory)
    if scope_note:
        lines.append(scope_note)
    lines.append(OVERRIDES_SCOPE_NOTE)
    return "\n".join(lines) + "\n"


def _render_overrides_json(inventory: ChartInventory) -> str:
    clusters: dict[str, Any] = {}
    for cluster in inventory.clusters:
        entry: dict[str, Any] = {
            "type": cluster.kind,
            "environment": cluster.environment,
            "charts": {
                item["chart"]: {
                    "manifest": item["manifest"],
                    "files": list(item["files"]),
                    "overrides": [dict(row) for row in item["overrides"]],
                    "restated": item["restated"],
                }
                for item in cluster.override_charts
            },
            "not_compared": [dict(item) for item in cluster.not_compared],
        }
        if cluster.error:
            entry["error"] = cluster.error
        clusters[cluster.name] = entry
    document = {
        "repository": OAC_APPS_REPOSITORY,
        "ref": inventory.ref,
        "sha": inventory.sha,
        "short_sha": inventory.sha[:7],
        "view": "overrides",
        "clusters": clusters,
        "undeployed_charts": [dict(row) for row in inventory.undeployed_charts],
        "library_charts": list(inventory.library_charts),
        "unrecognized": list(inventory.unrecognized),
        "scope": {
            "mode": inventory.scope,
            "hidden_test_clusters": list(inventory.hidden_clusters),
            "test_clusters": list(inventory.test_clusters),
        },
        "footer": inventory_footer(inventory),
        "scope_note": OVERRIDES_SCOPE_NOTE,
    }
    return json.dumps(document, indent=2) + "\n"


def _feature_column(row: dict[str, Any]) -> str:
    """Name the feature column for a workload row's placement."""

    placement = str(row.get("placement") or "")
    if placement == feature_charts.ALL_MANAGED_PLACEMENT:
        return "baseline"
    label = str(row.get("feature_label") or "")
    marker = "/feature-"
    if label and label != "baseline" and "," not in label and marker in label:
        return label.split(marker, 1)[1]
    suffix = "-clusters"
    return placement[: -len(suffix)] if placement.endswith(suffix) else placement


def summary_tables(inventory: ChartInventory) -> list[SummaryTable]:
    workloads = sorted(
        (cluster for cluster in inventory.clusters if cluster.kind == "workload"),
        key=lambda cluster: cluster.name,
    )
    hubs = sorted(
        (cluster for cluster in inventory.clusters if cluster.kind == "hub"),
        key=lambda cluster: cluster.name,
    )
    tables: list[SummaryTable] = []

    membership: dict[str, set[str]] = {}
    charts_by_column: dict[str, dict[str, set[str]]] = {}
    for cluster in workloads:
        cluster_columns: set[str] = set()
        for row in cluster.rows:
            if not row.get("enabled", True):
                continue
            application_set = str(row.get("application_set") or "")
            column = (
                application_set
                if application_set in inventory.gated_application_sets
                else _feature_column(row)
            )
            cluster_columns.add(column)
            charts_by_column.setdefault(column, {}).setdefault(cluster.name, set()).add(str(row["chart"]))
        membership[cluster.name] = cluster_columns
    has_workloads = bool(workloads)
    features = sorted(
        column for column in charts_by_column if column != "baseline"
    )
    columns = ("", *(("baseline",) if has_workloads else ()), *features, "Charts")
    rows = tuple(
        (
            cluster.name,
            *(("x" if column in membership[cluster.name] else "") for column in columns[1:-1]),
            len({
                str(row["chart"])
                for row in cluster.rows
                if row.get("enabled", True)
            }),
        )
        for cluster in workloads
    )
    tables.append(SummaryTable("Workload clusters", columns, rows))

    feature_rows: list[tuple[Any, ...]] = []
    feature_extras: dict[str, dict[str, tuple[str, ...]]] = {}
    for column in columns[1:-1]:
        per_cluster = charts_by_column.get(column, {})
        chart_sets = list(per_cluster.values())
        common = set.intersection(*chart_sets) if chart_sets else set()
        extras = {
            cluster: tuple(sorted(charts - common))
            for cluster, charts in sorted(per_cluster.items())
            if charts - common
        }
        if extras:
            feature_extras[column] = extras
        feature_rows.append((column, tuple(sorted(common))))
    tables.append(
        SummaryTable(
            "Workload features",
            ("Feature", "Charts it installs"),
            tuple(feature_rows),
            extras=feature_extras,
        )
    )

    infrastructure_tables = [SummaryTable(
        "Infrastructure clusters",
        ("Infrastructure cluster", "Hub", "Runs VMs for"),
        inventory.infrastructure_clusters,
    )] if inventory.infrastructure_clusters else []
    if not hubs:
        return [*tables, *infrastructure_tables]

    dropins = sorted(
        {
            str(row["chart"])
            for hub in hubs
            for row in hub.rows
            if row.get("enabled", True)
            and row.get("application_set") == "cluster-apps"
        }
    )
    hub_list_columns = sorted(
        {
            str(row["application_set"])
            for hub in hubs
            for row in hub.rows
            if row.get("enabled", True)
            and row.get("feature_label") == "hub"
            and row.get("application_set") != "hub-components"
        }
    )
    hub_columns = ("", "hub charts", *hub_list_columns, *dropins, "Charts")
    hub_rows = tuple(
        (
            hub.name,
            *(
                "x"
                if (
                    any(
                        row.get("chart") == column
                        and row.get("enabled", True)
                        and row.get("application_set") == "cluster-apps"
                        for row in hub.rows
                    )
                    if column in dropins
                    else any(
                        row.get("enabled", True)
                        and row.get("application_set")
                        == (
                            "hub-components"
                            if column == "hub charts"
                            else column
                        )
                        for row in hub.rows
                    )
                )
                else ""
                for column in hub_columns[1:-1]
            ),
            len({
                str(row["chart"])
                for row in hub.rows
                if row.get("enabled", True)
            }),
        )
        for hub in hubs
    )
    tables.append(SummaryTable("Hubs", hub_columns, hub_rows))

    hub_charts = sorted(
        {
            str(row["chart"])
            for hub in hubs
            for row in hub.rows
            if row.get("enabled", True)
            and row.get("application_set") == "hub-components"
        }
    )
    group_rows: list[tuple[Any, ...]] = [("hub charts", tuple(hub_charts))]
    for hub_list in hub_list_columns:
        group_rows.append(
            (
                hub_list,
                tuple(
                    sorted(
                        {
                            str(row["chart"])
                            for hub in hubs
                            for row in hub.rows
                            if row.get("enabled", True)
                            and row.get("application_set") == hub_list
                        }
                    )
                ),
            )
        )
    for dropin in dropins:
        group_rows.append(
            (
                dropin,
                tuple(
                    sorted(
                        {
                            str(row["chart"])
                            for hub in hubs
                            for row in hub.rows
                            if row.get("enabled", True)
                            and row.get("application_set") == "cluster-apps"
                            and row.get("chart") == dropin
                        }
                    )
                ),
            )
        )
    tables.append(
        SummaryTable(
            "Hub groups", ("Group", "Charts it installs"), tuple(group_rows)
        )
    )

    workload_counts = dict(inventory.workload_counts)
    compliance = set(inventory.compliance_hubs)
    tables.append(
        SummaryTable(
            "Hub add-ons",
            ("", "Compliance add-on", "Workload clusters"),
            tuple(
                (
                    hub.name,
                    "x" if hub.name in compliance else "",
                    workload_counts.get(hub.name, 0),
                )
                for hub in hubs
            ),
        )
    )
    tables.extend(infrastructure_tables)
    tables.append(
        SummaryTable(
            "Charts not deployed by GitOps",
            ("Chart", "Values files", "Commented out in"),
            tuple(
                (
                    row["chart"],
                    tuple(row["values_files"]),
                    tuple(row["commented_out_in"]),
                )
                for row in inventory.undeployed_charts
            ),
        )
    )
    return tables


def summary_cell(
    value: Any,
    extras: Mapping[str, tuple[str, ...]] | None = None,
    *,
    chart_label: Callable[[str], str] = str,
) -> str:
    if isinstance(value, (list, tuple)):
        common = ", ".join(chart_label(str(item)) for item in value)
    else:
        common = str(value)
    if not extras:
        return common
    parts = [common] if common else []
    parts.extend(
        f"also on {cluster}: {', '.join(chart_label(chart) for chart in charts)}"
        for cluster, charts in extras.items()
    )
    return "; ".join(parts)


def _summary_row(table: SummaryTable, row: tuple[Any, ...]) -> list[str]:
    return [
        summary_cell(value, table.extras.get(str(row[0])) if index == 1 else None)
        for index, value in enumerate(row)
    ]


def _inventory_notes(inventory: ChartInventory) -> list[str]:
    return [
        UNDEPLOYED_NOTE,
        "Library charts (dependencies only): "
        + ", ".join(inventory.library_charts),
    ]


def _no_deployment_clusters_line(inventory: ChartInventory) -> str:
    count = len(inventory.hidden_clusters)
    noun = "test cluster" if count == 1 else "test clusters"
    return (
        f"No deployment clusters found. {count} {noun} not shown; "
        "pass --all-clusters to include them."
    )


def _scope_note(inventory: ChartInventory) -> str | None:
    if inventory.hidden_clusters:
        return (
            "Test clusters not shown: "
            + ", ".join(inventory.hidden_clusters)
            + ". Pass --all-clusters to include them."
        )
    if inventory.scope == "all" and inventory.test_clusters:
        return "Test clusters shown: " + ", ".join(inventory.test_clusters) + "."
    return None


def _unrecognized_line(inventory: ChartInventory) -> str:
    return (
        "Unrecognized ApplicationSets (charts may be missing): "
        + ", ".join(inventory.unrecognized)
    )


def _render_summary_text(inventory: ChartInventory) -> str:
    if not inventory.clusters and inventory.hidden_clusters:
        return _no_deployment_clusters_line(inventory) + "\n"
    lines: list[str] = []
    for table in summary_tables(inventory):
        lines.append(table.name)
        append_text_table(
            lines,
            [str(column) for column in table.columns],
            [_summary_row(table, row) for row in table.rows],
            center_values=frozenset({"x"}),
            max_width=120,
        )
    lines.extend(_inventory_notes(inventory))
    lines.append("")
    errors = [cluster for cluster in inventory.clusters if cluster.error]
    if errors:
        lines.append("Errors")
        lines.extend(
            f"  {cluster.name}: {cluster.error}" for cluster in errors
        )
        lines.append("")
    if inventory.unrecognized:
        lines.append(_unrecognized_line(inventory))
        lines.append("")
    lines.append(inventory_footer(inventory))
    scope_note = _scope_note(inventory)
    if scope_note:
        lines.append(scope_note)
    return "\n".join(lines) + "\n"


def _markdown_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", "<br>")


def markdown_table(
    headers: list[str],
    rows: list[list[str]],
    center_columns: set[int] | None = None,
    *,
    escape_cells: bool = True,
) -> list[str]:
    centered = center_columns or set()
    def cell(value: str) -> str:
        return _markdown_cell(value) if escape_cells else value

    lines = [
        "| " + " | ".join(cell(header) for header in headers) + " |",
        "|"
        + "|".join(
            ":---:" if index in centered else "---"
            for index in range(len(headers))
        )
        + "|",
    ]
    lines.extend(
        "| " + " | ".join(cell(value) for value in row) + " |"
        for row in rows
    )
    return lines


def _details_report(inventory: ChartInventory) -> chart_details.ChartDetailsReport | None:
    """Build the details report lazily, only when the caller asks for it."""

    if inventory.read is None:
        return None
    return chart_details.build_report(
        inventory.clusters, inventory.tree, inventory.read
    )


def _chart_count(count: int) -> str:
    return f"{count} chart" if count == 1 else f"{count} charts"


def _delivery_label(line: chart_details.DeliveryLine) -> str:
    name = line.application_set
    if line.source_kind == "Application" and line.manifest:
        name = line.manifest.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    if line.source_kind in ("ApplicationSet", "Application"):
        return f"{line.source_kind} `{name}`"
    return f"Source `{name}`"


def _delivery_section(
    cluster: ChartCluster,
    details: chart_details.ClusterDetails,
    ordering_files: Sequence[str],
    sha: str,
) -> list[str]:
    lines = ["#### How charts reach this cluster", ""]
    if cluster.kind == "workload":
        source = f"hosted-clusters/{details.hub}/{cluster.name}/"
        lines.append(
            "1. The hub's `hosted-clusters` ApplicationSet creates the cluster "
            f"from `{source}`."
        )
        lines.append("2. Placements match the cluster by its labels.")
        number = 3
    else:
        lines.append(
            "1. The bootstrap Application renders the `applicationsets` chart."
        )
        number = 2
    for line in details.delivery:
        label = _delivery_label(line)
        if cluster.kind == "workload":
            placement = line.placement or "-"
            feature = line.feature_label or "-"
            lines.append(
                f"{number}. {label} "
                f"(placement `{placement}`, feature label `{feature}`) "
                f"delivers {_chart_count(line.charts)}."
            )
        else:
            text = f"{number}. {label} delivers {_chart_count(line.charts)}"
            if line.manifest:
                url = _github_path_url(line.manifest, sha)
                text += f"; manifest: [{line.manifest}]({url})"
            lines.append(text + ".")
        number += 1
    lines.append("")
    if ordering_files:
        files = ", ".join(f"`{path}`" for path in ordering_files)
        lines.append(
            f"Ordering directives are present in: {files}. "
            "They are not interpreted here."
        )
    else:
        lines.append(NO_ORDERING)
    lines.append("")
    return lines


def _values_path_cell(path: str, exists: bool, sha: str) -> str:
    if not exists:
        return path
    return f"[{path}]({_github_path_url(path, sha)})"


def _values_layering_section(
    cluster: ChartCluster,
    details: chart_details.ClusterDetails,
    sha: str,
) -> list[str]:
    rows: list[list[str]] = []
    for row in cluster.rows:
        chart = str(row.get("chart") or "")
        values = details.values.get(chart)
        if values is None:
            continue
        chart_cell = _markdown_chart_cell(chart, sha)
        defaults = _values_path_cell(
            values.defaults_path, values.defaults_exists, sha
        )
        defaults += " (chart defaults)"
        default_sets = (
            "-" if values.defaults_values is None else str(values.defaults_values)
        )
        rows.append([chart_cell, "1", defaults, default_sets, "-", "-", "-"])
        if not values.resolved:
            rows.append(
                [
                    "",
                    "2",
                    values.reason or "value files could not be resolved",
                    "-",
                    "-",
                    "-",
                    "-",
                ]
            )
            continue
        for number, file in enumerate(values.files, start=2):
            cell = _values_path_cell(file.path, file.exists, sha)
            if not file.exists:
                cell += " (not present)"
                counts = ["-", "-", "-", "-"]
            elif not file.readable:
                cell += " (could not be read)"
                counts = ["-", "-", "-", "-"]
            else:
                counts = [
                    "-" if value is None else str(value)
                    for value in (
                        file.sets,
                        file.changed,
                        file.added,
                        file.restated,
                    )
                ]
            rows.append(["", str(number), cell, *counts])
    lines = ["#### Values layering", "", VALUES_ORDER_NOTE, ""]
    lines.extend(markdown_table(list(VALUES_COLUMNS), rows))
    return lines


def _render_cluster_markdown(
    inventory: ChartInventory,
    details: chart_details.ChartDetailsReport | None = None,
) -> str:
    if not inventory.clusters and inventory.hidden_clusters:
        return _no_deployment_clusters_line(inventory) + "\n"
    lines: list[str] = []
    for cluster in inventory.clusters:
        lines.append(f"### {cluster.name} ({cluster.kind})")
        lines.append("")
        if cluster.error:
            lines.append(f"Error: {cluster.error}")
        else:
            lines.extend(
                markdown_table(
                    list(_COLUMNS),
                    [
                        markdown_row_values(
                            row,
                            inventory.sha,
                            cluster.value_file_paths.get(
                                str(row.get("chart") or "")
                            ),
                        )
                        for row in cluster.rows
                    ],
                )
            )
            cluster_details = (
                details.clusters.get(cluster.name) if details is not None else None
            )
            if cluster_details is not None:
                lines.append("")
                lines.extend(
                    _delivery_section(
                        cluster,
                        cluster_details,
                        details.ordering_files if details is not None else (),
                        inventory.sha,
                    )
                )
                lines.extend(
                    _values_layering_section(
                        cluster, cluster_details, inventory.sha
                    )
                )
        lines.append("")
    if inventory.unrecognized:
        lines.append(_unrecognized_line(inventory))
        lines.append("")
    lines.append(inventory_footer(inventory))
    scope_note = _scope_note(inventory)
    if scope_note:
        lines.append(scope_note)
    return "\n".join(lines) + "\n"


def _render_summary_markdown(inventory: ChartInventory) -> str:
    if not inventory.clusters and inventory.hidden_clusters:
        return _no_deployment_clusters_line(inventory) + "\n"
    lines: list[str] = []
    for table in summary_tables(inventory):
        lines.append(f"## {table.name}")
        lines.append("")
        lines.extend(
            markdown_table(
                [str(column) for column in table.columns],
                [
                    _summary_row(table, row)
                    for row in table.rows
                ],
                {
                    index
                    for index in range(len(table.columns))
                    if any(row[index] == "x" for row in table.rows)
                },
            )
        )
        lines.append("")
    lines.extend(_inventory_notes(inventory))
    lines.append("")
    errors = [cluster for cluster in inventory.clusters if cluster.error]
    if errors:
        lines.append("## Errors")
        lines.append("")
        lines.extend(
            f"- {cluster.name}: {cluster.error}" for cluster in errors
        )
        lines.append("")
    if inventory.unrecognized:
        lines.append(_unrecognized_line(inventory))
        lines.append("")
    lines.append(inventory_footer(inventory))
    scope_note = _scope_note(inventory)
    if scope_note:
        lines.append(scope_note)
    return "\n".join(lines) + "\n"


def _render_summary_json(inventory: ChartInventory) -> str:
    keys = {
        "Workload clusters": "workload_clusters",
        "Workload features": "workload_features",
        "Hubs": "hubs",
        "Hub groups": "hub_groups",
        "Hub add-ons": "hub_addons",
        "Infrastructure clusters": "infrastructure_clusters",
        "Charts not deployed by GitOps": "charts_not_deployed",
    }
    tables: dict[str, Any] = {}
    for table in summary_tables(inventory):
        tables[keys[table.name]] = {
            "name": table.name,
            "columns": list(table.columns),
            "rows": [
                [*row, {"extras": table.extras[str(row[0])]}]
                if str(row[0]) in table.extras
                else list(row)
                for row in table.rows
            ],
        }
    document = {
        "repository": OAC_APPS_REPOSITORY,
        "ref": inventory.ref,
        "sha": inventory.sha,
        "short_sha": inventory.sha[:7],
        "view": "summary",
        "tables": tables,
        "undeployed_charts": [dict(row) for row in inventory.undeployed_charts],
        "library_charts": list(inventory.library_charts),
        "unrecognized": list(inventory.unrecognized),
        "errors": [
            {"cluster": cluster.name, "error": cluster.error}
            for cluster in inventory.clusters
            if cluster.error
        ],
        "scope": {
            "mode": inventory.scope,
            "hidden_test_clusters": list(inventory.hidden_clusters),
            "test_clusters": list(inventory.test_clusters),
        },
        "footer": inventory_footer(inventory),
    }
    return json.dumps(document, indent=2) + "\n"


def render_chart_inventory(
    inventory: ChartInventory,
    *,
    view: str = "summary",
    format: str = "text",
    charts: Sequence[str] = (),
    command: Sequence[str] = (),
    details: bool = False,
) -> str:
    """Render a chart inventory in the requested view and format."""

    details_report = (
        _details_report(inventory)
        if details and view == "cluster"
        else None
    )
    if view == "summary":
        if format == "json":
            return _render_summary_json(inventory)
        if format == "markdown":
            return _render_summary_markdown(inventory)
        return _render_summary_text(inventory)
    if view == "overrides":
        if format == "json":
            return _render_overrides_json(inventory)
        if format == "markdown":
            return _render_overrides_markdown(inventory)
        return _render_overrides_text(inventory)
    if format == "json":
        clusters: dict[str, Any] = {}
        for cluster in inventory.clusters:
            entry: dict[str, Any] = {
                "type": cluster.kind,
                "environment": cluster.environment,
                "charts": _json_chart_rows(
                    cluster,
                    (
                        details_report.clusters.get(cluster.name)
                        if details_report is not None
                        else None
                    ),
                ),
            }
            if cluster.kind == "hub":
                entry["hosted_cluster_applications"] = [
                    dict(item) for item in cluster.hosted_cluster_applications
                ]
            entry["kustomize_applications"] = [
                dict(item) for item in cluster.kustomize_applications
            ]
            if cluster.error:
                entry["error"] = cluster.error
            clusters[cluster.name] = entry
        document = {
            "repository": OAC_APPS_REPOSITORY,
            "ref": inventory.ref,
            "sha": inventory.sha,
            "short_sha": inventory.sha[:7],
            "view": view,
            "clusters": clusters,
            "undeployed_charts": [dict(row) for row in inventory.undeployed_charts],
            "library_charts": list(inventory.library_charts),
            "unrecognized": list(inventory.unrecognized),
            "scope": {
                "mode": inventory.scope,
                "hidden_test_clusters": list(inventory.hidden_clusters),
                "test_clusters": list(inventory.test_clusters),
            },
            "footer": inventory_footer(inventory),
        }
        return json.dumps(document, indent=2) + "\n"
    if format == "markdown":
        return _render_cluster_markdown(inventory, details_report)
    return _render_cluster_text(inventory)
