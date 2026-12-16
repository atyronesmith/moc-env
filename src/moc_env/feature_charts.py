"""Resolve oac-apps feature labels and placements to charts and values.

The application-set files under ``applicationsets/templates/managed`` are Helm
templates, not YAML, so this module extracts only the small set of literals the
status checks need.  Everything here is pure parsing or value merging so it can
be exercised without a GitHub client.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import yaml

ALL_MANAGED_PLACEMENT = "all-managed-clusters"

TextReader = Callable[[str], tuple[str | None, str | None]]

_PLACEMENT = re.compile(
    r"cluster\.open-cluster-management\.io/placement:\s*([a-z0-9-]+)"
)
_COMPONENT = re.compile(
    r"^\s*-\s*component:\s*([a-z0-9-]+)\s*$", re.MULTILINE
)
_LITERAL_CHART = re.compile(
    r"^\s*path:\s*[\"']?charts/([a-z0-9-]+)[\"']?\s*$", re.MULTILINE
)
_QUOTED_PATH = re.compile(r"^\s*path:\s*[\"']([^\"']+)[\"']\s*$", re.MULTILINE)
_COMPONENT_SOURCE = re.compile(
    r"^\s*path:\s*[\"']?charts/\{\{.*component.*\}\}[\"']?\s*$",
    re.MULTILINE,
)
_FILES_GENERATOR_PATH = re.compile(
    r"^\s*-\s*path:\s*[\"']?([^\"'\n]+?)[\"']?\s*$", re.MULTILINE
)
_METADATA_NAME = re.compile(
    r"^metadata:\s*\n(?:[ \t].*\n)*?[ \t]+name:\s*[\"']?([A-Za-z0-9._-]+)",
    re.MULTILINE,
)
_TEMPLATE_COMMENT = re.compile(r"\{\{-?\s*/\*.*?\*/\s*-?\}\}", re.DOTALL)
_ACTION = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_REQUIRED = re.compile(
    r'required\s+"([^"]*)"\s+\$?\.Values\.([A-Za-z0-9_.]+)'
)
_ELEMENT_START = re.compile(r"^([ \t]*)-\s*component:\s*([A-Za-z0-9._-]+)\s*$")
_ELEMENT_KEY = re.compile(r"^([A-Za-z0-9_.-]+)\s*:\s*(.*)$")
_HUB_NAME_VALUE = re.compile(r"\{\{\s*\.Values\.hubName\s*\}\}")
_UNESCAPED_NAME = re.compile(r"\{\{\s*name\s*\}\}")
_UNESCAPED_COMPONENT = re.compile(r"\{\{\s*component\s*\}\}")

KNOWN_APPLICATION_SET_FILES = frozenset(
    {
        "cluster-apps.yaml",
        "hosted-clusters.yaml",
        "hosted-cluster-compliance.yaml",
        "pure-cosi.yaml",
    }
)


@dataclass(frozen=True)
class Placement:
    """One placement from a hub's acm-placements.yaml."""

    name: str
    match_labels: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ListElement:
    """One ``list`` generator element: a component plus its other keys.

    ApplicationSet templates can substitute any key of the element that
    selected the component, so the extra keys travel with the component.
    """

    component: str
    keys: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ApplicationSetGenerator:
    """Selection and charts belonging to one top-level generator entry."""

    placement: str | None
    components: tuple[str, ...] = ()
    gate_path: str | None = None
    cluster_gate_path: str | None = None


@dataclass(frozen=True)
class ApplicationSet:
    """One template, with entry-local selection and legacy file-wide metadata.

    ``components`` is the ordered union; ``placement`` and ``gate_path`` are
    the first declared values. All retain their single-generator meaning.
    Consumers selecting workloads must use ``generator_entries`` instead.
    """

    name: str
    placement: str | None
    components: tuple[str, ...] = ()
    literal_chart: str | None = None
    kustomize_path: str | None = None
    value_files: tuple[str, ...] = ()
    manifest_path: str = ""
    gate_path: str | None = None
    generators: tuple[ApplicationSetGenerator, ...] = ()
    template_name: str | None = None
    release_name: str | None = None
    destination_namespace: str | None = None
    elements: tuple[ListElement, ...] = ()
    parameters: tuple[tuple[str, str], ...] = ()

    @property
    def generator_entries(self) -> tuple[ApplicationSetGenerator, ...]:
        """Include directly constructed, pre-generator ApplicationSets."""

        return self.generators or (
            ApplicationSetGenerator(self.placement, self.components, self.gate_path),
        )


def parse_placements(text: str) -> list[Placement]:
    """Parse an acm-placements.yaml body.

    Raises ``ValueError`` when the file is not a mapping with a placements
    list, which the caller reports as an unknown check result.
    """

    data = yaml.safe_load(text)
    if not isinstance(data, dict) or not isinstance(data.get("placements"), list):
        raise ValueError("acm-placements.yaml does not contain a placements list")
    placements: list[Placement] = []
    for item in data["placements"]:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            continue
        labels = item.get("matchLabels")
        match_labels = {
            str(key): str(value)
            for key, value in (labels.items() if isinstance(labels, dict) else ())
        }
        placements.append(Placement(name=name, match_labels=match_labels))
    return placements


def merge_placements(
    underneath: list[Placement], override: list[Placement]
) -> list[Placement]:
    """Layer a hub-wide placement list underneath the local-cluster one."""

    merged = list(underneath)
    index = {placement.name: position for position, placement in enumerate(merged)}
    for placement in override:
        if placement.name in index:
            merged[index[placement.name]] = placement
        else:
            index[placement.name] = len(merged)
            merged.append(placement)
    return merged


def _value_file_scalar(raw: str) -> str:
    """Return one valueFiles list item without its YAML quoting or comment."""

    try:
        parsed = yaml.safe_load(raw)
    except yaml.YAMLError:
        parsed = None
    if isinstance(parsed, str):
        return parsed
    text = raw.split(" #", 1)[0].strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        return text[1:-1]
    return text


def parse_value_files(text: str) -> tuple[str, ...]:
    """Read the entries under the first ``valueFiles:`` block, in order.

    The ApplicationSet files are Helm templates, so this walks the YAML text
    by indentation instead of parsing the whole document with ``yaml``.
    """

    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^([ \t]*)valueFiles:\s*(.*)$", line)
        if match is None:
            continue
        indent = len(match.group(1))
        remainder = match.group(2).strip()
        if remainder:
            if remainder.startswith("["):
                try:
                    parsed = yaml.safe_load(remainder)
                except yaml.YAMLError:
                    parsed = None
                if isinstance(parsed, list):
                    return tuple(
                        str(item) for item in parsed if isinstance(item, str)
                    )
            return (_value_file_scalar(remainder),)
        entries: list[str] = []
        for following in lines[index + 1 :]:
            stripped = following.strip()
            if not stripped:
                continue
            following_indent = len(following) - len(following.lstrip(" \t"))
            if following_indent <= indent:
                break
            if stripped.startswith("#"):
                continue
            if not stripped.startswith("-"):
                break
            value = stripped[1:].strip()
            if value:
                entries.append(_value_file_scalar(value))
        return tuple(entries)
    return ()


def resolve_value_file(
    entry: str, hub: str, cluster: str, chart: str
) -> str | None:
    """Resolve one manifest valueFiles entry for a cluster and chart."""

    value = gated_path_for_hub(entry, hub)
    value = value.replace("{{`{{name}}`}}", cluster)
    value = value.replace("{{`{{component}}`}}", chart)
    if "{{" in value:
        return None
    return value.lstrip("/")


def element_keys(
    elements: Sequence[ListElement], chart: str
) -> tuple[tuple[str, str], ...]:
    """Return the extra keys of the element that selects ``chart``."""

    for element in elements:
        if element.component == chart:
            return element.keys
    return ()


def resolve_template_value(
    value: str,
    hub: str,
    cluster: str,
    chart: str,
    element: Sequence[tuple[str, str]] = (),
) -> str | None:
    """Resolve one manifest template scalar for a hub, cluster and chart.

    Helm renders ``$hub`` and ``.Values.hubName`` before Argo CD fills the
    ApplicationSet placeholders, so the order here is the hub value, the
    cluster ``name``, the ``component``, then any other key of the list
    element that selected the component. Returns ``None`` when a placeholder
    has no value, so the caller reports the field unresolved instead of
    emitting template text.
    """

    resolved = gated_path_for_hub(value, hub)
    resolved = _HUB_NAME_VALUE.sub(lambda _match: hub, resolved)
    resolved = resolved.replace("{{`{{name}}`}}", cluster)
    resolved = _UNESCAPED_NAME.sub(lambda _match: cluster, resolved)
    resolved = resolved.replace("{{`{{component}}`}}", chart)
    resolved = _UNESCAPED_COMPONENT.sub(lambda _match: chart, resolved)
    for key, raw_element_value in element:
        if key in {"name", "component"}:
            continue
        element_value = gated_path_for_hub(raw_element_value, hub)
        element_value = _HUB_NAME_VALUE.sub(lambda _match: hub, element_value)
        resolved = resolved.replace("{{`{{" + key + "}}`}}", element_value)
        resolved = re.sub(
            r"\{\{\s*" + re.escape(key) + r"\s*\}\}",
            lambda _match: element_value,
            resolved,
        )
    if "{{" in resolved:
        return None
    return resolved


def resolve_hosted_value(
    value: str, hub: str, cluster: str, path: str, prefix: str = ""
) -> str | None:
    """Resolve one hub-side template scalar for one hosted cluster.

    A git ``directories`` generator exposes the matched directory as
    goTemplate ``.path`` fields, written under ``<prefix>.path`` when the
    generator sets a ``pathParamPrefix``: ``basename`` is the directory name
    and ``path`` is ``hosted-clusters/<hub>/<cluster>``. Helm renders
    ``$hub`` first. A placeholder written with any other prefix has no value
    here and resolves to ``None``.
    """

    resolved = gated_path_for_hub(value, hub)
    resolved = _HUB_NAME_VALUE.sub(lambda _match: hub, resolved)
    prefix_dot = f"{prefix}." if prefix else ""
    resolved = resolved.replace("{{`{{." + prefix_dot + "path.path}}`}}", path)
    resolved = resolved.replace(
        "{{`{{." + prefix_dot + "path.basename}}`}}", cluster
    )
    if "{{" in resolved:
        return None
    return resolved


def resolve_hub_value(value: str, hub: str) -> str | None:
    """Resolve one hub ``Application`` template scalar.

    Applications are applied verbatim, so only Helm's ``$hub`` and
    ``.Values.hubName`` are filled; anything else stays a placeholder and
    resolves to ``None``.
    """

    resolved = gated_path_for_hub(value, hub)
    resolved = _HUB_NAME_VALUE.sub(lambda _match: hub, resolved)
    if "{{" in resolved:
        return None
    return resolved


@dataclass(frozen=True)
class ValueFileLayer:
    """One values file applied to a workload, in Helm's layering order."""

    path: str
    cluster_level: bool


_CLUSTER_NAME_ENTRY = re.compile(r"\{\{\s*name\s*\}\}")


def _names_workload(entry: str) -> bool:
    """Whether a valueFiles entry expands to one workload's own values."""

    return (
        "{{`{{name}}`}}" in entry
        or _CLUSTER_NAME_ENTRY.search(entry) is not None
    )


def resolve_workload_value_files(
    value_files: tuple[str, ...], hub: str, workload: str, chart: str
) -> tuple[ValueFileLayer, ...]:
    """Resolve an ApplicationSet's valueFiles into hub and cluster layers.

    Entries keep manifest order. An entry is cluster-level when it names the
    workload through the cluster-name placeholder; every other entry is
    hub-level. With no entries, or an entry that cannot be resolved, the two
    conventional paths stand in, in hub-then-cluster order.
    """

    resolved: list[ValueFileLayer] = []
    for entry in value_files:
        path = resolve_value_file(entry, hub, workload, chart)
        if path is None:
            resolved = []
            break
        resolved.append(
            ValueFileLayer(path, cluster_level=_names_workload(entry))
        )
    if not resolved:
        return (
            ValueFileLayer(f"values/{hub}/{chart}.yaml", cluster_level=False),
            ValueFileLayer(
                f"values/{hub}/{workload}/{chart}.yaml", cluster_level=True
            ),
        )
    return tuple(resolved)


def parse_list_elements(text: str) -> tuple[ListElement, ...]:
    """Return every ``list`` generator element that selects a component.

    Keys written after ``component`` on the same element (a per-chart
    ``namespace``, for example) are kept with it, because the template
    substitutes them by name. Deeper lines belong to nested values and are
    ignored.
    """

    lines = text.splitlines()
    elements: list[ListElement] = []
    index = 0
    while index < len(lines):
        start = _ELEMENT_START.match(lines[index])
        if start is None:
            index += 1
            continue
        indent = len(start.group(1))
        keys: list[tuple[str, str]] = []
        key_indent: int | None = None
        index += 1
        while index < len(lines):
            line = lines[index]
            stripped = line.strip()
            if not stripped or stripped.startswith(("#", "{{")):
                index += 1
                continue
            line_indent = len(line) - len(line.lstrip(" \t"))
            if line_indent <= indent:
                break
            if key_indent is None:
                key_indent = line_indent
            if line_indent == key_indent:
                key = _ELEMENT_KEY.match(stripped)
                if key is not None and key.group(1) != "component":
                    keys.append(
                        (key.group(1), _value_file_scalar(key.group(2)))
                    )
            index += 1
        elements.append(ListElement(start.group(2), tuple(keys)))
    return tuple(elements)


def _template_block(text: str) -> list[str]:
    """Return the indented lines under ``spec.template``, in order."""

    lines = text.splitlines()
    for index, line in enumerate(lines):
        if re.fullmatch(r"[ \t]*template:\s*(?:#.*)?", line) is None:
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        block: list[str] = []
        for following in lines[index + 1 :]:
            stripped = following.strip()
            if not stripped or stripped.startswith(("#", "{{")):
                continue
            if len(following) - len(following.lstrip(" \t")) <= indent:
                break
            block.append(following)
        return block
    return []


def _template_child_value(
    block: Sequence[str], parent: str, key: str
) -> str | None:
    """Return ``key`` written directly under ``parent`` in the block.

    Comment lines do not end the parent block; a key at a deeper indent than
    the parent's own children belongs to a nested value and is skipped.
    """

    parent_indent: int | None = None
    child_indent: int | None = None
    for line in block:
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "{{")):
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        if parent_indent is None:
            if re.fullmatch(rf"{parent}:\s*(?:#.*)?", stripped):
                parent_indent = indent
            continue
        if indent <= parent_indent:
            return None
        if child_indent is None:
            child_indent = indent
        if indent == child_indent:
            match = re.fullmatch(rf"{key}:\s*(.*)", stripped)
            if match is not None:
                return _value_file_scalar(match.group(1)) or None
    return None


def _template_parameters(block: Sequence[str]) -> tuple[tuple[str, str], ...]:
    """Return the template's ``helm.parameters`` name/value pairs, in order.

    The entries live under ``helm:`` as ``- name:`` items whose ``value`` is
    written on the following lines. The values stay raw, placeholders
    unfilled.
    """

    parameters_indent: int | None = None
    entry_indent: int | None = None
    entries: list[tuple[str, str]] = []
    name = ""
    value = ""
    for line in block:
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "{{")):
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        if parameters_indent is None:
            if re.fullmatch(r"parameters:\s*(?:#.*)?", stripped):
                parameters_indent = indent
            continue
        if indent <= parameters_indent:
            break
        if stripped.startswith("-"):
            if entry_indent is not None:
                entries.append((name, value))
            match = re.match(r"-\s*name:\s*(.*)$", stripped)
            name = _value_file_scalar(match.group(1)) if match else ""
            value = ""
            entry_indent = indent
            continue
        if entry_indent is not None and indent > entry_indent:
            key = re.fullmatch(r"name:\s*(.*)", stripped)
            if key is not None:
                name = _value_file_scalar(key.group(1))
                continue
            item = re.fullmatch(r"value:\s*(.*)", stripped)
            if item is not None:
                value = _value_file_scalar(item.group(1))
    if entry_indent is not None:
        entries.append((name, value))
    return tuple(entries)


def template_render_fields(
    text: str,
) -> tuple[str | None, str | None, str | None, tuple[tuple[str, str], ...]]:
    """Return the template's names, namespace and ``helm.parameters``.

    The values stay raw: ApplicationSet templates write them as Helm-escaped
    Go templates whose placeholders are filled per hub, cluster and chart
    later by ``resolve_template_value``.
    """

    block = _template_block(text)
    release_name = next(
        (
            _value_file_scalar(match.group(1)) or None
            for line in block
            if (match := re.match(r"^[ \t]*releaseName:\s*(.*)$", line))
        ),
        None,
    )
    return (
        _template_child_value(block, "metadata", "name"),
        release_name,
        _template_child_value(block, "destination", "namespace"),
        _template_parameters(block),
    )


@dataclass(frozen=True)
class HostedClusterTemplate:
    """One hub ApplicationSet that generates an Application per cluster.

    A git ``directories`` generator matches the directories under
    ``hosted-clusters/<hub>/``; a git ``files`` generator, when present, is
    the marker file that gates the whole template.
    """

    manifest_path: str
    directories_path: str
    path_prefix: str = ""
    gate_path: str | None = None
    application_name: str | None = None
    release_name: str | None = None
    namespace: str | None = None
    chart_path: str | None = None
    value_files: tuple[str, ...] = ()
    parameters: tuple[tuple[str, str], ...] = ()


def _path_prefix_before(lines: Sequence[str], index: int, indent: int) -> str:
    """Return the ``pathParamPrefix`` of the mapping containing ``index``."""

    for line in reversed(lines[:index]):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "{{")):
            continue
        line_indent = len(line) - len(line.lstrip(" \t"))
        if line_indent < indent:
            break
        match = re.fullmatch(r"pathParamPrefix:\s*(\S+)\s*", stripped)
        if match is not None:
            return match.group(1)
    return ""


def _generator_entry(text: str, key: str) -> tuple[str | None, str]:
    """Return one git generator's first list path and its path prefix.

    ``key`` is ``directories`` or ``files``; the path stays raw, with the
    hub placeholder unfilled, and the prefix is the ``pathParamPrefix``
    written in the same generator mapping, empty when unset.
    """

    lines = text.splitlines()
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or not re.fullmatch(rf"{key}:\s*(?:#.*)?", stripped):
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        prefix = _path_prefix_before(lines, index, indent)
        for following in lines[index + 1 :]:
            following_stripped = following.strip()
            if not following_stripped or following_stripped.startswith(
                ("#", "{{")
            ):
                continue
            following_indent = len(following) - len(following.lstrip(" \t"))
            if following_indent <= indent:
                break
            match = re.match(r"-\s*path:\s*(.+)$", following_stripped)
            if match is not None:
                return _value_file_scalar(match.group(1)), prefix
        return None, prefix
    return None, ""


def parse_hosted_cluster_template(
    text: str, manifest_path: str
) -> HostedClusterTemplate | None:
    """Parse a hub template that generates an Application per hosted cluster.

    Returns ``None`` when the template has no git ``directories`` generator;
    callers decide whether its directories apply to a hub.
    """

    directories_path, path_prefix = _generator_entry(text, "directories")
    if directories_path is None:
        return None
    gate_path, _gate_prefix = _generator_entry(text, "files")
    block = _template_block(text)
    template_name, release_name, namespace, parameters = template_render_fields(
        text
    )
    return HostedClusterTemplate(
        manifest_path=manifest_path,
        directories_path=directories_path,
        path_prefix=path_prefix,
        gate_path=gate_path,
        application_name=template_name,
        release_name=release_name,
        namespace=namespace,
        chart_path=_template_child_value(block, "source", "path"),
        value_files=parse_value_files(text),
        parameters=parameters,
    )


def hosted_cluster_directories(tree: Mapping[str, Any], hub: str) -> list[str]:
    """Return every directory under ``hosted-clusters/<hub>/``, sorted.

    Files directly under the hub directory are not clusters; a name counts
    as a directory only when the tree holds something beneath it.
    """

    prefix = f"hosted-clusters/{hub}/"
    names: set[str] = set()
    for path in tree:
        if not path.startswith(prefix):
            continue
        rest = path[len(prefix) :]
        if "/" in rest:
            names.add(rest.split("/", 1)[0])
    return sorted(names)


@dataclass(frozen=True)
class HubApplication:
    """One ``kind: Application`` template under the hub templates."""

    manifest_path: str
    application_name: str | None = None
    source_path: str | None = None
    namespace: str | None = None


def parse_hub_application(text: str, manifest_path: str) -> HubApplication | None:
    """Parse one hub ``kind: Application`` template.

    Returns ``None`` for any other kind. The values stay raw, with the hub
    placeholder unfilled; callers resolve them with ``resolve_hub_value``.
    """

    lines = text.splitlines()
    if not any(
        re.fullmatch(r"kind:\s*Application\s*", line.strip())
        for line in lines
    ):
        return None
    return HubApplication(
        manifest_path=manifest_path,
        application_name=application_set_name(text),
        source_path=_template_child_value(lines, "source", "path"),
        namespace=_template_child_value(lines, "destination", "namespace"),
    )


def parse_application_set(
    text: str, name: str = "", manifest_path: str = ""
) -> ApplicationSet:
    """Extract the placement, components and source path from a Helm template."""

    placement_match = _PLACEMENT.search(text)
    components = tuple(dict.fromkeys(_COMPONENT.findall(text)))
    blocks = _generator_blocks(text)
    # Older callers provide abbreviated non-matrix templates with separate
    # placement and list entries. Preserve that single-placement shorthand.
    if (
        len(_PLACEMENT.findall("\n".join(blocks))) == 1
        and not any(_PLACEMENT.search(block) and _COMPONENT.search(block) for block in blocks)
        and not any(re.search(r"^\s*-\s*matrix:", block, re.MULTILINE) for block in blocks)
    ):
        blocks = [text]
    generators = tuple(
        ApplicationSetGenerator(
            placement=match.group(1) if (match := _PLACEMENT.search(block)) else None,
            components=tuple(dict.fromkeys(_COMPONENT.findall(block))),
            gate_path=hub_gate_path(block),
            cluster_gate_path=next(
                (path for path in _FILES_GENERATOR_PATH.findall(block) if _has_cluster_name(path)),
                None,
            ),
        )
        for block in blocks
    )
    literal = _LITERAL_CHART.search(text)
    literal_chart = literal.group(1) if literal and not components else None
    kustomize_path = next(
        (
            path
            for path in _QUOTED_PATH.findall(text)
            if path.startswith("kustomize/") and "{{" in path and "name" in path
        ),
        None,
    )
    template_name, release_name, destination_namespace, parameters = (
        template_render_fields(text)
    )
    return ApplicationSet(
        name=name,
        placement=placement_match.group(1) if placement_match else None,
        components=components,
        literal_chart=literal_chart,
        kustomize_path=kustomize_path,
        value_files=parse_value_files(text),
        manifest_path=manifest_path,
        gate_path=hub_gate_path(text),
        generators=generators,
        template_name=template_name,
        release_name=release_name,
        destination_namespace=destination_namespace,
        elements=parse_list_elements(text),
        parameters=parameters,
    )


def _generator_blocks(text: str) -> list[str]:
    """Split spec.generators by YAML indentation, leaving Helm actions intact."""

    lines = text.splitlines()
    in_spec = False
    field_indent: int | None = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "{{")):
            continue
        if re.fullmatch(r"spec:\s*(?:#.*)?", line):
            in_spec = True
            continue
        if not in_spec:
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 0:
            break
        if field_indent is None:
            field_indent = indent
        if indent != field_indent or not re.fullmatch(r"generators:\s*(?:#.*)?", stripped):
            continue
        blocks: list[list[str]] = []
        entry_indent: int | None = None
        for following in lines[index + 1 :]:
            stripped = following.strip()
            if not stripped or stripped.startswith(("#", "{{")):
                continue
            indent = len(following) - len(following.lstrip())
            if indent < field_indent or (indent == field_indent and not stripped.startswith("-")):
                break
            if entry_indent is None:
                entry_indent = indent
            if indent == entry_indent and stripped.startswith("-"):
                blocks.append([])
            if blocks:
                blocks[-1].append(following)
        return ["\n".join(block) for block in blocks]
    return []


def _has_cluster_name(path: str) -> bool:
    return re.search(r"\{\{\s*name\s*\}\}", path) is not None


def application_set_name(text: str, fallback: str = "") -> str:
    """Return the ApplicationSet metadata name, or the file stem fallback."""

    match = _METADATA_NAME.search(text)
    return match.group(1) if match else fallback


def has_component_source(text: str) -> bool:
    """Whether a template reads its chart from ``charts/{{component}}``."""

    return _COMPONENT_SOURCE.search(text) is not None


def hub_gate_path(text: str) -> str | None:
    """Return a git files-generator path that depends on ``$hub``, if any."""

    for value in _FILES_GENERATOR_PATH.findall(text):
        if re.search(r"\{\{\s*\$hub\s*\}\}", value) and not _has_cluster_name(value):
            return value
    return None


def gated_path_for_hub(path: str, hub: str) -> str:
    """Substitute a hub name into a git files-generator path."""

    return (
        path.replace("{{ $hub }}", hub)
        .replace("{{$hub}}", hub)
        .replace("{{ $hub}}", hub)
        .replace("{{$hub }}", hub)
        .strip()
    )


def classify_application_set(text: str, path: str) -> str:
    """Classify one template file as known, component, literal, or kustomize.

    Returns ``"unknown"`` when the file has none of the recognized shapes.  A
    component list is any template with ``- component:`` entries; hub chart
    discovery additionally requires the ``charts/{{component}}`` source path.
    """

    if path.rsplit("/", 1)[-1] in KNOWN_APPLICATION_SET_FILES:
        return "known"
    parsed = parse_application_set(text, path.rsplit("/", 1)[-1].rsplit(".", 1)[0])
    if parsed.components:
        return "component"
    if parsed.literal_chart:
        return "literal"
    if parsed.kustomize_path:
        return "kustomize"
    return "unknown"


def feature_labels(labels: Any) -> dict[str, str]:
    """Return the true feature labels from a clusterLabels mapping."""

    if not isinstance(labels, dict):
        return {}
    return {
        str(key): str(value)
        for key, value in labels.items()
        if "/feature-" in str(key) and str(value).strip().lower() == "true"
    }


def labels_match(match_labels: dict[str, str], cluster_labels: Any) -> bool:
    """Whether every placement label equals the cluster label, ignoring case."""

    if not isinstance(cluster_labels, dict):
        return not match_labels
    for key, wanted in match_labels.items():
        found = cluster_labels.get(key)
        if found is None:
            return False
        if str(found).strip().lower() != str(wanted).strip().lower():
            return False
    return True


def matched_placement_names(
    placements: list[Placement], cluster_labels: Any
) -> list[str]:
    """Placements that select this cluster, including the baseline placement."""

    names = [ALL_MANAGED_PLACEMENT]
    for placement in placements:
        if placement.name not in names and labels_match(
            placement.match_labels, cluster_labels
        ):
            names.append(placement.name)
    return sorted(names)


def placement_feature_label(placement: Placement | None) -> str:
    """Name the feature label that drives a placement, or ``baseline``."""

    if placement is None:
        return "baseline"
    keys = [
        key for key in placement.match_labels if "/feature-" in key
    ]
    return ", ".join(keys) if keys else "baseline"


def deep_merge(base: Any, overlay: Any) -> Any:
    """Merge mappings recursively; any non-mapping overlay value wins."""

    if not isinstance(base, dict) or not isinstance(overlay, dict):
        return copy.deepcopy(overlay)
    merged = copy.deepcopy(base)
    for key, value in overlay.items():
        if key in merged and isinstance(merged[key], dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def merge_value_layers(*layers: Any) -> dict[str, Any]:
    """Layer chart values in order, later mappings winning."""

    merged: dict[str, Any] = {}
    for layer in layers:
        if isinstance(layer, dict):
            merged = deep_merge(merged, layer)
    return merged


def lookup(values: dict[str, Any], dotted: str) -> Any:
    """Look up a dotted Helm value path, returning None when any part is absent."""

    current: Any = values
    for part in dotted.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _action_keyword(action: str) -> str:
    text = action.strip().strip("-").strip()
    return text.split(None, 1)[0] if text else ""


def required_value_paths(template: str) -> list[str]:
    """Return required ``.Values`` paths that are not inside a template block.

    Helm comments are removed first.  Actions are walked in order with a stack
    of open ``if``/``with``/``range`` blocks.  ``define`` does not open a block,
    but its matching ``end`` is still consumed.  Required calls found while a
    block is open are ignored because they may only run conditionally.
    """

    stripped = _TEMPLATE_COMMENT.sub("", template)
    stack: list[str] = []
    paths: list[str] = []
    for match in _ACTION.finditer(stripped):
        action = match.group(1)
        keyword = _action_keyword(action)
        if keyword == "end":
            if stack:
                stack.pop()
            continue
        if not any(kind != "define" for kind in stack):
            paths.extend(path for _, path in _REQUIRED.findall(action))
        if keyword in {"if", "with", "range", "define"}:
            stack.append(keyword)
    return list(dict.fromkeys(paths))


def unmet_required(paths: list[str], values: dict[str, Any]) -> list[str]:
    """Return required paths whose merged value is None or an empty string."""

    unmet: list[str] = []
    for path in paths:
        value = lookup(values, path)
        if value is None or (isinstance(value, str) and value == ""):
            unmet.append(path)
    return list(dict.fromkeys(unmet))


def kustomize_overlay_prefix(path: str, cluster: str) -> str:
    """Turn a templated kustomize source path into the cluster's directory."""

    prefix = path.split("{{", 1)[0]
    return f"{prefix}{cluster}/"


def placement_file_paths(tree: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Map each hub with placements files to its local and hub-wide paths."""

    hubs: dict[str, dict[str, str]] = {}
    for path in tree:
        parts = path.split("/")
        if (
            len(parts) == 4
            and parts[0] == "values"
            and parts[2] == "local-cluster"
            and parts[3] == "acm-placements.yaml"
        ):
            hubs.setdefault(parts[1], {})["local"] = path
        elif (
            len(parts) == 3
            and parts[0] == "values"
            and parts[2] == "acm-placements.yaml"
        ):
            hubs.setdefault(parts[1], {})["hub"] = path
    return hubs


def load_placements(
    paths: dict[str, str], read_text: TextReader
) -> tuple[list[Placement] | None, str | None]:
    """Load local-cluster placements over any hub-wide placements file."""

    local_path = paths.get("local")
    hub_path = paths.get("hub")
    if local_path is None and hub_path is None:
        return None, "no acm-placements.yaml exists for this hub"
    underneath: list[Placement] = []
    if hub_path is not None:
        text, error = read_text(hub_path)
        if text is None:
            return None, error or f"{hub_path} is unavailable."
        try:
            underneath = parse_placements(text)
        except (ValueError, yaml.YAMLError) as exc:
            return None, f"{hub_path} is not a placements list: {exc}"
    if local_path is None:
        return underneath, None
    text, error = read_text(local_path)
    if text is None:
        return None, error or f"{local_path} is unavailable."
    try:
        override = parse_placements(text)
    except (ValueError, yaml.YAMLError) as exc:
        return None, f"{local_path} is not a placements list: {exc}"
    return merge_placements(underneath, override), None


def load_application_sets(
    tree: dict[str, Any], read_text: TextReader
) -> tuple[list[ApplicationSet], list[str]]:
    """Read every managed ApplicationSet Helm template in the tree."""

    application_sets: list[ApplicationSet] = []
    errors: list[str] = []
    for path in sorted(
        path
        for path in tree
        if path.startswith("applicationsets/templates/managed/")
        and path.endswith((".yaml", ".yml"))
    ):
        text, error = read_text(path)
        if text is None:
            errors.append(error or f"{path} is unavailable.")
            continue
        if classify_application_set(text, path) == "unknown":
            errors.append(f"Unrecognized ApplicationSet template: {path}.")
            continue
        name = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        application_sets.append(parse_application_set(text, name, path))
    return application_sets, errors


def read_values_file(
    tree: dict[str, Any], path: str, read_text: TextReader
) -> dict[str, Any]:
    """Read a chart values file when the tree contains it."""

    if path not in tree:
        return {}
    text, _ = read_text(path)
    if text is None:
        return {}
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def chart_enabled(
    tree: dict[str, Any],
    paths: tuple[str, ...],
    read_text: TextReader,
) -> bool:
    """Whether a chart's merged ``enabled`` value permits rendering.

    ApplicationSet selection and chart rendering are separate gates.  Several
    charts, including Quay, are selected by a placement but default to
    ``enabled: false`` until a hub explicitly opts in.
    """

    merged: dict[str, Any] = {}
    for path in paths:
        merged = merge_value_layers(merged, read_values_file(tree, path, read_text))
    value = merged.get("enabled", True)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in {"false", "no", "off", "0"}
    return value is not None


def selected_generators(
    tree: dict[str, Any],
    hub: str,
    workload: str,
    labels: Any,
    placements: list[Placement],
    application_sets: list[ApplicationSet],
) -> Iterator[tuple[ApplicationSet, ApplicationSetGenerator]]:
    """Yield each template and generator entry that delivers to a workload.

    The hub gate, the per-cluster gate and the placement match are the same
    selection that builds chart rows, in the same order.
    """

    matched = matched_placement_names(placements, labels)
    for application_set in application_sets:
        for generator in application_set.generator_entries:
            if (
                generator.gate_path is not None
                and gated_path_for_hub(generator.gate_path, hub) not in tree
            ):
                continue
            if generator.cluster_gate_path is not None:
                cluster_gate = gated_path_for_hub(generator.cluster_gate_path, hub)
                cluster_gate = cluster_gate.replace("{{`{{name}}`}}", workload)
                cluster_gate = re.sub(r"\{\{\s*name\s*\}\}", lambda _: workload, cluster_gate)
                if cluster_gate not in tree:
                    continue
            if generator.placement not in matched:
                continue
            yield application_set, generator


def workload_chart_rows(
    tree: dict[str, Any],
    hub: str,
    workload: str,
    labels: Any,
    placements: list[Placement],
    application_sets: list[ApplicationSet],
    read_text: TextReader,
) -> list[dict[str, Any]]:
    """Build the received-chart rows shared by status and ``charts``.

    Each row names a chart selected by a placement matching this workload's
    labels, the ApplicationSet and placement that selected it, the feature
    label that drives the placement, whether hub and cluster values files
    exist, and any required values still unmet after merging those files.
    Values files follow the deploying ApplicationSet's ``valueFiles`` in
    manifest order, falling back to the conventional hub and cluster paths.
    """

    by_name = {placement.name: placement for placement in placements}
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for application_set, generator in selected_generators(
        tree, hub, workload, labels, placements, application_sets
    ):
        placement = by_name.get(generator.placement or "")
        feature_label = placement_feature_label(placement)
        for chart, is_component in (
            *((component, True) for component in generator.components),
            *(
                ((application_set.literal_chart, False),)
                if application_set.literal_chart
                else ()
            ),
        ):
            if chart in seen:
                continue
            seen.add(chart)
            hub_path = f"values/{hub}/{chart}.yaml"
            cluster_path = f"values/{hub}/{workload}/{chart}.yaml"
            layers = resolve_workload_value_files(
                application_set.value_files, hub, workload, chart
            )
            values_paths = (
                f"charts/{chart}/values.yaml",
                *(layer.path for layer in layers),
            )
            if is_component:
                hub_values_file = any(
                    not layer.cluster_level
                    and layer.path.startswith("values/")
                    and layer.path in tree
                    for layer in layers
                )
                cluster_values_file = any(
                    layer.cluster_level
                    and layer.path.startswith("values/")
                    and layer.path in tree
                    for layer in layers
                )
            else:
                hub_values_file = hub_path in tree
                cluster_values_file = cluster_path in tree
            unmet: list[str] = []
            merged: dict[str, Any] = {}
            if is_component:
                merged = merge_value_layers(
                    *(
                        read_values_file(tree, path, read_text)
                        for path in values_paths
                    )
                )
                required: list[str] = []
                for template_path in sorted(
                    path
                    for path in tree
                    if path.startswith(f"charts/{chart}/templates/")
                ):
                    text, _ = read_text(template_path)
                    if text is not None:
                        required.extend(required_value_paths(text))
                unmet = unmet_required(required, merged)
            rows.append(
                {
                    "chart": chart,
                    "application_set": application_set.name,
                    "placement": generator.placement,
                    "feature_label": feature_label,
                    "hub_values_file": hub_values_file,
                    "cluster_values_file": cluster_values_file,
                    "unmet_required_values": unmet,
                    "component": is_component,
                    "enabled": chart_enabled(tree, values_paths, read_text),
                }
            )
    return rows
