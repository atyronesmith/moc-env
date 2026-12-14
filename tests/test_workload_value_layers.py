"""Workload chart rows follow each ApplicationSet's ``valueFiles`` layers."""

from __future__ import annotations

import json
import unittest

from fakes import FakeGitHubClient

from moc_env.charts import (
    ChartInventory,
    collect_chart_inventory,
    render_chart_inventory,
)

HUB = "quillmark-infra"
ENVIRONMENT = "quillmark"
WORKLOAD = "quillmark-pod0"
PLACEMENTS = f"values/{HUB}/local-cluster/acm-placements.yaml"
WORKLOAD_VALUES = f"hosted-clusters/{HUB}/{WORKLOAD}/values.yaml"


def _hub_level(chart: str) -> str:
    return f"values/{HUB}/hosted-clusters/{chart}.yaml"


def _conventional_hub(chart: str) -> str:
    return f"values/{HUB}/{chart}.yaml"


def _per_cluster(chart: str) -> str:
    return "values/" + HUB + "/{{`{{name}}`}}/" + chart + ".yaml"


def _conventional_cluster(chart: str) -> str:
    return f"values/{HUB}/{WORKLOAD}/{chart}.yaml"


def _application_set(
    name: str,
    components: tuple[str, ...] = (),
    value_files: tuple[str, ...] | None = None,
    *,
    chart: str | None = None,
) -> str:
    """Build one managed ApplicationSet selecting every managed cluster."""

    path = f"charts/{chart}" if chart is not None else "charts/{{`{{component}}`}}"
    lines = [
        "apiVersion: argoproj.io/v1alpha1",
        "kind: ApplicationSet",
        "metadata:",
        f"  name: {name}",
        "spec:",
        "  generators:",
        "    - clusterDecisionResource:",
        "        configMapRef: acm-placement",
        "        labelSelector:",
        "          matchLabels:",
        "            cluster.open-cluster-management.io/placement:"
        " all-managed-clusters",
        "    - list:",
        "        elements:",
    ]
    if components:
        lines.extend(f"          - component: {component}" for component in components)
    else:
        lines.append("          - cluster: unused")
    lines.extend(
        [
            "  template:",
            "    spec:",
            "      source:",
            f'        path: "{path}"',
        ]
    )
    if value_files:
        lines.append("        helm:")
        lines.append("          valueFiles:")
        lines.extend(f"            - {entry}" for entry in value_files)
    return "\n".join(lines) + "\n"


class ValueLayerClient(FakeGitHubClient):
    """Serve one invented oac-apps tree entirely from memory."""

    def __init__(self, files: dict[str, str]) -> None:
        super().__init__()
        self.files = files

    def get_tree(self, repository: str, ref: str = "main"):
        if repository != "CCI-MOC/oac-apps":
            return {}
        return {path: {"path": path} for path in self.files}

    def get_file(self, repository: str, path: str, ref: str = "main") -> str:
        if repository == "CCI-MOC/oac-apps" and path in self.files:
            return self.files[path]
        raise AssertionError(f"unexpected file: {repository}:{path}")


def _inventory(
    templates: dict[str, str], files: dict[str, str]
) -> ChartInventory:
    tree = {
        PLACEMENTS: "placements: []\n",
        WORKLOAD_VALUES: "clusterLabels: {}\n",
        **templates,
        **files,
    }
    return collect_chart_inventory(
        ValueLayerClient(tree), environment=ENVIRONMENT
    )


def _workload_rows(inventory: ChartInventory) -> dict[str, dict]:
    cluster = next(
        cluster for cluster in inventory.clusters if cluster.name == WORKLOAD
    )
    return {row["chart"]: row for row in cluster.rows}


class WorkloadValueLayersTest(unittest.TestCase):
    def test_only_the_hub_level_file_exists(self) -> None:
        template = "applicationsets/templates/managed/managed-lantern.yaml"
        inventory = _inventory(
            {
                template: _application_set(
                    "managed-lantern",
                    ("lantern",),
                    (_hub_level("lantern"), _per_cluster("lantern")),
                )
            },
            {_hub_level("lantern"): "replicas: 2\n"},
        )

        row = _workload_rows(inventory)["lantern"]
        self.assertTrue(row["hub_values_file"])
        self.assertFalse(row["cluster_values_file"])

    def test_both_files_exist(self) -> None:
        template = "applicationsets/templates/managed/managed-lantern.yaml"
        inventory = _inventory(
            {
                template: _application_set(
                    "managed-lantern",
                    ("lantern",),
                    (_hub_level("lantern"), _per_cluster("lantern")),
                )
            },
            {
                _hub_level("lantern"): "replicas: 2\n",
                _conventional_cluster("lantern"): "replicas: 3\n",
            },
        )

        row = _workload_rows(inventory)["lantern"]
        self.assertTrue(row["hub_values_file"])
        self.assertTrue(row["cluster_values_file"])

    def test_required_value_from_the_hub_level_file_is_met(self) -> None:
        template = "applicationsets/templates/managed/managed-lantern.yaml"
        inventory = _inventory(
            {
                template: _application_set(
                    "managed-lantern",
                    ("lantern",),
                    (_hub_level("lantern"), _per_cluster("lantern")),
                ),
                "charts/lantern/templates/config.yaml": (
                    'apiVersion: v1\nkind: ConfigMap\nmetadata:\n'
                    '  name: {{ required "lantern needs a name" .Values.name }}\n'
                ),
            },
            {_hub_level("lantern"): "name: harbour-master\n"},
        )

        row = _workload_rows(inventory)["lantern"]
        self.assertEqual(row["unmet_required_values"], [])

    def test_enabled_from_hub_level_file_then_overridden_by_cluster(self) -> None:
        template = "applicationsets/templates/managed/managed-lantern.yaml"
        templates = {
            template: _application_set(
                "managed-lantern",
                ("lantern",),
                (_hub_level("lantern"), _per_cluster("lantern")),
            )
        }

        hub_only = _inventory(
            templates, {_hub_level("lantern"): "enabled: false\n"}
        )
        self.assertFalse(_workload_rows(hub_only)["lantern"]["enabled"])

        both = _inventory(
            templates,
            {
                _hub_level("lantern"): "enabled: false\n",
                _conventional_cluster("lantern"): "enabled: true\n",
            },
        )
        self.assertTrue(_workload_rows(both)["lantern"]["enabled"])

    def test_conventional_entries_produce_the_current_row(self) -> None:
        template = "applicationsets/templates/managed/managed-helio.yaml"
        inventory = _inventory(
            {
                template: _application_set(
                    "managed-helio",
                    ("helio",),
                    (_conventional_hub("helio"), _per_cluster("helio")),
                )
            },
            {
                _conventional_hub("helio"): "replicas: 2\n",
                _conventional_cluster("helio"): "replicas: 3\n",
            },
        )

        self.assertEqual(
            _workload_rows(inventory)["helio"],
            {
                "chart": "helio",
                "application_set": "managed-helio",
                "placement": "all-managed-clusters",
                "feature_label": "baseline",
                "hub_values_file": True,
                "cluster_values_file": True,
                "unmet_required_values": [],
                "component": True,
                "enabled": True,
            },
        )

    def test_missing_or_unresolved_entries_fall_back_to_conventional_paths(
        self,
    ) -> None:
        missing = "applicationsets/templates/managed/managed-bramble.yaml"
        unresolved = "applicationsets/templates/managed/managed-gillnet.yaml"
        inventory = _inventory(
            {
                missing: _application_set("managed-bramble", ("bramble",)),
                unresolved: _application_set(
                    "managed-gillnet",
                    ("gillnet",),
                    (
                        "values/"
                        + HUB
                        + "/{{ .Values.tail }}/gillnet.yaml",
                    ),
                ),
            },
            {
                _conventional_hub("bramble"): "replicas: 2\n",
                _conventional_cluster("gillnet"): "replicas: 3\n",
            },
        )

        rows = _workload_rows(inventory)
        self.assertTrue(rows["bramble"]["hub_values_file"])
        self.assertFalse(rows["bramble"]["cluster_values_file"])
        self.assertFalse(rows["gillnet"]["hub_values_file"])
        self.assertTrue(rows["gillnet"]["cluster_values_file"])

    def test_markdown_links_to_the_hosted_clusters_path(self) -> None:
        template = "applicationsets/templates/managed/managed-lantern.yaml"
        inventory = _inventory(
            {
                template: _application_set(
                    "managed-lantern",
                    ("lantern",),
                    (_hub_level("lantern"), _per_cluster("lantern")),
                )
            },
            {_hub_level("lantern"): "replicas: 2\n"},
        )

        markdown = render_chart_inventory(
            inventory, view="cluster", format="markdown"
        )
        line = next(
            line for line in markdown.splitlines() if "[lantern](" in line
        )
        self.assertIn(
            "https://github.com/CCI-MOC/oac-apps/blob/"
            f"{inventory.sha}/{_hub_level('lantern')}",
            line,
        )
        self.assertNotIn(
            "https://github.com/CCI-MOC/oac-apps/blob/"
            f"{inventory.sha}/{_conventional_hub('lantern')}",
            line,
        )

    def test_booleans_agree_with_the_json_render_inputs(self) -> None:
        template = "applicationsets/templates/managed/managed-lantern.yaml"
        inventory = _inventory(
            {
                template: _application_set(
                    "managed-lantern",
                    ("lantern",),
                    (_hub_level("lantern"), _per_cluster("lantern")),
                )
            },
            {
                _hub_level("lantern"): "replicas: 2\n",
                _conventional_cluster("lantern"): "replicas: 3\n",
            },
        )
        document = json.loads(
            render_chart_inventory(inventory, view="cluster", format="json")
        )
        json_rows = document["clusters"][WORKLOAD]["charts"]
        cluster = next(
            cluster for cluster in inventory.clusters if cluster.name == WORKLOAD
        )

        self.assertTrue(json_rows)
        for row, json_row in zip(cluster.rows, json_rows):
            self.assertEqual(row["chart"], json_row["chart"])
            under_values = [
                item
                for item in json_row["value_files"]
                if item["path"].startswith("values/")
            ]
            self.assertEqual(
                row["hub_values_file"],
                any(
                    f"/{WORKLOAD}/" not in item["path"] and item["exists"]
                    for item in under_values
                ),
            )
            self.assertEqual(
                row["cluster_values_file"],
                any(
                    f"/{WORKLOAD}/" in item["path"] and item["exists"]
                    for item in under_values
                ),
            )

    def test_literal_chart_keeps_conventional_booleans(self) -> None:
        template = "applicationsets/templates/managed/managed-driftpin.yaml"
        inventory = _inventory(
            {
                template: _application_set(
                    "managed-driftpin",
                    value_files=(
                        f"hosted-clusters/{HUB}/values.yaml",
                        "hosted-clusters/"
                        + HUB
                        + "/{{`{{name}}`}}/values.yaml",
                    ),
                    chart="driftpin",
                )
            },
            {
                _conventional_hub("driftpin"): "replicas: 2\n",
                f"hosted-clusters/{HUB}/values.yaml": "enabled: true\n",
                WORKLOAD_VALUES: "enabled: true\nclusterLabels: {}\n",
            },
        )

        row = _workload_rows(inventory)["driftpin"]
        self.assertFalse(row["component"])
        self.assertTrue(row["hub_values_file"])
        self.assertFalse(row["cluster_values_file"])


if __name__ == "__main__":
    unittest.main()
