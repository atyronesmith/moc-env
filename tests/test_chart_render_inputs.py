"""Render inputs carried by the cluster-view JSON of ``moc-env charts``."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace

from fakes import FakeGitHubClient

from moc_env.charts import collect_chart_inventory, render_chart_inventory

HUB = "northvale-infra"
ENVIRONMENT = "northvale"
WORKLOAD = "northvale-edge0"

HUB_TEMPLATE = "applicationsets/templates/hub/hub-components.yaml"
REEF_TEMPLATE = "applicationsets/templates/managed/managed-reef.yaml"
KELP_TEMPLATE = "applicationsets/templates/managed/managed-kelp.yaml"
DRIFT_TEMPLATE = "applicationsets/templates/managed/managed-drift.yaml"
BROKEN_TEMPLATE = "applicationsets/templates/managed/managed-broken.yaml"
DROP_IN = f"apps/{HUB}/starlight-app.yaml"
PLACEMENTS = f"values/{HUB}/local-cluster/acm-placements.yaml"
WORKLOAD_VALUES = f"hosted-clusters/{HUB}/{WORKLOAD}/values.yaml"

NEW_KEYS = {
    "chart_path",
    "manifest",
    "value_files",
    "value_files_resolved",
    "value_files_reason",
}

DROP_IN_TEXT = """apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: starlight-app
spec:
  source:
    path: charts/starling
    helm:
      valueFiles:
        - values/northvale-infra/starling.yaml
        - values/northvale-infra/local-cluster/starling.yaml
"""


def _template(
    name: str, components: tuple[str, ...], value_files: tuple[str, ...]
) -> str:
    """Build one ApplicationSet Helm template with a component source."""

    lines = [
        "apiVersion: argoproj.io/v1alpha1",
        "kind: ApplicationSet",
        "metadata:",
        f"  name: {name}",
        "spec:",
        "  generators:",
    ]
    if name == "hub-components":
        lines.append("    - list:")
    else:
        lines.extend(
            [
                "    - clusterDecisionResource:",
                "        configMapRef: acm-placement",
                "        labelSelector:",
                "          matchLabels:",
                "            cluster.open-cluster-management.io/placement:"
                " all-managed-clusters",
                "    - list:",
            ]
        )
    lines.append("        elements:")
    lines.extend(f"          - component: {component}" for component in components)
    lines.extend(
        [
            "  template:",
            "    spec:",
            "      source:",
            '        path: "charts/{{`{{component}}`}}"',
            "        helm:",
            "          valueFiles:",
            *(f"            - {entry}" for entry in value_files),
        ]
    )
    return "\n".join(lines) + "\n"


def _tree() -> dict[str, str]:
    """One invented hub, workload, and charts covering every render-input case."""

    return {
        HUB_TEMPLATE: _template(
            "hub-components",
            ("tidepool",),
            (
                "values/{{ $hub }}/tidepool-absent.yaml",
                "values/{{ $hub }}/tidepool.yaml",
            ),
        ),
        REEF_TEMPLATE: _template(
            "managed-reef",
            ("reefscan",),
            (
                "values/{{ $hub }}/{{`{{name}}`}}/{{`{{component}}`}}.yaml",
                "values/{{ $hub }}/{{`{{name}}`}}/"
                "extra-{{`{{component}}`}}.yaml",
            ),
        ),
        KELP_TEMPLATE: _template(
            "managed-kelp",
            ("kelpwatch",),
            (
                "values/{{ $hub }}/hosted-clusters/{{`{{component}}`}}.yaml",
                "values/{{ $hub }}/{{`{{name}}`}}/{{`{{component}}`}}.yaml",
            ),
        ),
        DRIFT_TEMPLATE: _template(
            "managed-drift",
            ("driftwood",),
            ("configs/shared/{{`{{component}}`}}.yaml",),
        ),
        BROKEN_TEMPLATE: _template(
            "managed-broken",
            ("ghostkelp",),
            (
                "values/{{ $hub }}/{{`{{name}}`}}/"
                "{{`{{component}}`}}-{{ .Values.extraSuffix }}.yaml",
            ),
        ),
        DROP_IN: DROP_IN_TEXT,
        PLACEMENTS: "placements: []\n",
        WORKLOAD_VALUES: "clusterLabels: {}\n",
        f"values/{HUB}/tidepool.yaml": "replicas: 1\n",
        f"values/{HUB}/hosted-clusters/kelpwatch.yaml": "mode: shared\n",
        f"values/{HUB}/{WORKLOAD}/reefscan.yaml": "mode: local\n",
        f"values/{HUB}/{WORKLOAD}/extra-reefscan.yaml": "extra: true\n",
        f"values/{HUB}/starling.yaml": "enabled: true\n",
        f"values/{HUB}/local-cluster/starling.yaml": "enabled: true\n",
        "configs/shared/driftwood.yaml": "shared: true\n",
    }


class RenderInputsClient(FakeGitHubClient):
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


class ChartRenderInputsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.inventory = collect_chart_inventory(
            RenderInputsClient(_tree()), environment=ENVIRONMENT
        )

    def cluster_rows(self, document: dict, cluster: str) -> list[dict]:
        return document["clusters"][cluster]["charts"]

    def json_row(self, cluster: str, chart: str) -> dict:
        document = json.loads(
            render_chart_inventory(self.inventory, view="cluster", format="json")
        )
        return next(
            row for row in self.cluster_rows(document, cluster) if row["chart"] == chart
        )

    def baseline_inventory(self):
        return replace(
            self.inventory,
            clusters=tuple(
                replace(cluster, render_inputs={})
                for cluster in self.inventory.clusters
            ),
        )

    def test_hub_component_lists_manifest_order_and_existence(self) -> None:
        row = self.json_row(HUB, "tidepool")

        self.assertEqual(row["chart_path"], "charts/tidepool")
        self.assertEqual(row["manifest"], HUB_TEMPLATE)
        self.assertEqual(
            row["value_files"],
            [
                {"path": f"values/{HUB}/tidepool-absent.yaml", "exists": False},
                {"path": f"values/{HUB}/tidepool.yaml", "exists": True},
            ],
        )
        self.assertTrue(row["value_files_resolved"])
        self.assertNotIn("value_files_reason", row)

    def test_workload_placeholders_are_substituted_in_manifest_order(self) -> None:
        row = self.json_row(WORKLOAD, "reefscan")
        expected = [
            f"values/{HUB}/{WORKLOAD}/reefscan.yaml",
            f"values/{HUB}/{WORKLOAD}/extra-reefscan.yaml",
        ]

        self.assertEqual([item["path"] for item in row["value_files"]], expected)
        for item in row["value_files"]:
            self.assertNotIn("{{", item["path"])
            self.assertIn(WORKLOAD, item["path"])
            self.assertIn("reefscan", item["path"])
        self.assertTrue(row["value_files_resolved"])
        self.assertEqual(row["manifest"], REEF_TEMPLATE)
        self.assertEqual(row["chart_path"], "charts/reefscan")

    def test_hub_level_hosted_clusters_path_is_kept_as_written(self) -> None:
        row = self.json_row(WORKLOAD, "kelpwatch")

        self.assertEqual(
            [item["path"] for item in row["value_files"]],
            [
                f"values/{HUB}/hosted-clusters/kelpwatch.yaml",
                f"values/{HUB}/{WORKLOAD}/kelpwatch.yaml",
            ],
        )
        self.assertNotEqual(
            row["value_files"][0]["path"], f"values/{HUB}/kelpwatch.yaml"
        )
        self.assertTrue(row["value_files_resolved"])

    def test_drop_in_chart_path_comes_from_the_source_path(self) -> None:
        row = self.json_row(HUB, "starlight-app")

        self.assertEqual(row["chart_path"], "charts/starling")
        self.assertEqual(row["manifest"], DROP_IN)
        self.assertEqual(
            [item["path"] for item in row["value_files"]],
            [
                f"values/{HUB}/starling.yaml",
                f"values/{HUB}/local-cluster/starling.yaml",
            ],
        )
        self.assertTrue(row["value_files_resolved"])

    def test_entry_with_leftover_template_expression_is_unresolved(self) -> None:
        row = self.json_row(WORKLOAD, "ghostkelp")

        self.assertFalse(row["value_files_resolved"])
        self.assertEqual(row["value_files"], [])
        self.assertIsInstance(row["value_files_reason"], str)
        self.assertTrue(row["value_files_reason"])
        self.assertEqual(row["manifest"], BROKEN_TEMPLATE)
        self.assertEqual(row["chart_path"], "charts/ghostkelp")

    def test_values_path_outside_values_is_listed(self) -> None:
        document = json.loads(
            render_chart_inventory(self.inventory, view="cluster", format="json")
        )
        rows = {row["chart"]: row for row in self.cluster_rows(document, WORKLOAD)}

        self.assertIn("driftwood", rows)
        row = rows["driftwood"]
        self.assertTrue(row["value_files_resolved"])
        self.assertEqual(
            row["value_files"],
            [{"path": "configs/shared/driftwood.yaml", "exists": True}],
        )

    def test_text_and_markdown_are_unchanged_by_the_new_data(self) -> None:
        baseline = self.baseline_inventory()
        for output_format in ("text", "markdown"):
            with self.subTest(format=output_format):
                self.assertEqual(
                    render_chart_inventory(
                        self.inventory, view="cluster", format=output_format
                    ),
                    render_chart_inventory(
                        baseline, view="cluster", format=output_format
                    ),
                )

        text = render_chart_inventory(self.inventory, view="cluster", format="text")
        markdown = render_chart_inventory(
            self.inventory, view="cluster", format="markdown"
        )
        for key in NEW_KEYS:
            self.assertNotIn(key, text)
            self.assertNotIn(key, markdown)

    def test_json_keeps_every_pre_existing_row_key(self) -> None:
        baseline = json.loads(
            render_chart_inventory(
                self.baseline_inventory(), view="cluster", format="json"
            )
        )
        current = json.loads(
            render_chart_inventory(self.inventory, view="cluster", format="json")
        )

        self.assertEqual(
            list(baseline["clusters"]), list(current["clusters"])
        )
        for cluster_name, entry in baseline["clusters"].items():
            old_rows = entry["charts"]
            new_rows = self.cluster_rows(current, cluster_name)
            self.assertEqual(len(old_rows), len(new_rows))
            for old_row, new_row in zip(old_rows, new_rows):
                for key, value in old_row.items():
                    self.assertIn(key, new_row)
                    self.assertEqual(new_row[key], value)
                self.assertFalse(NEW_KEYS.intersection(old_row))
                self.assertIn("chart_path", new_row)


RENDER_HUB = "willow-infra"
RENDER_ENVIRONMENT = "willow"
RENDER_WORKLOAD = "willow-tide0"

HUB_PARTS = "applicationsets/templates/hub/hub-parts.yaml"
TIDE_TEMPLATE = "applicationsets/templates/managed/managed-tide.yaml"
ZONE_TEMPLATE = "applicationsets/templates/managed/managed-zone.yaml"
FIXED_TEMPLATE = "applicationsets/templates/managed/managed-fixed.yaml"
ORPHAN_TEMPLATE = "applicationsets/templates/managed/managed-orphan.yaml"
CORAL_DROP_IN = f"apps/{RENDER_HUB}/coral-app.yaml"
URCHIN_DROP_IN = f"apps/{RENDER_HUB}/urchin-app.yaml"
WRACK_DROP_IN = f"apps/{RENDER_HUB}/wrack-app.yaml"
RENDER_PLACEMENTS = f"values/{RENDER_HUB}/local-cluster/acm-placements.yaml"
RENDER_WORKLOAD_VALUES = f"hosted-clusters/{RENDER_HUB}/{RENDER_WORKLOAD}/values.yaml"

RENDER_NAME_KEYS = ["application_name", "release_name", "namespace"]


def _render_template(
    name: str,
    elements: tuple[str, ...],
    application_name: str,
    value_files: tuple[str, ...],
    release_name: str | None = None,
    namespace: str | None = None,
    hub: bool = False,
) -> str:
    """Build one ApplicationSet template that declares its render inputs."""

    lines = [
        "apiVersion: argoproj.io/v1alpha1",
        "kind: ApplicationSet",
        "metadata:",
        f"  name: {name}",
        "spec:",
        "  generators:",
    ]
    if hub:
        lines.append("    - list:")
        lines.append("        elements:")
    else:
        lines.extend(
            [
                "    - clusterDecisionResource:",
                "        configMapRef: acm-placement",
                "        labelSelector:",
                "          matchLabels:",
                "            cluster.open-cluster-management.io/placement:"
                " all-managed-clusters",
                "    - list:",
                "        elements:",
            ]
        )
    lines.extend(f"          {element}" for element in elements)
    lines.extend(
        [
            "  template:",
            "    metadata:",
            f'      name: "{application_name}"',
            "    spec:",
            "      source:",
            '        path: "charts/{{`{{component}}`}}"',
            "        helm:",
        ]
    )
    if release_name is not None:
        lines.append(f"          releaseName: {release_name}")
    lines.extend(
        [
            "          ignoreMissingValueFiles: true",
            "          valueFiles:",
            *(f"            - {entry}" for entry in value_files),
            "      destination:",
            '        server: "{{`{{server}}`}}"',
        ]
    )
    if namespace is not None:
        lines.append(f"        namespace: {namespace}")
    return "\n".join(lines) + "\n"


def _render_tree() -> dict[str, str]:
    """One invented hub and workload whose manifests declare render names."""

    return {
        HUB_PARTS: _render_template(
            "hub-parts",
            ("- component: alpha", "- component: beta"),
            "hub-{{`{{component}}`}}",
            ("/values/{{ $hub }}/{{`{{component}}`}}.yaml",),
            hub=True,
        ),
        TIDE_TEMPLATE: _render_template(
            "managed-tide",
            ("- component: alpha",),
            "{{`{{name}}`}}-{{`{{component}}`}}",
            (
                "/values/{{ $hub }}/{{`{{component}}`}}.yaml",
                "/values/{{ $hub }}/{{`{{name}}`}}/{{`{{component}}`}}.yaml",
            ),
            release_name="{{`{{component}}`}}",
        ),
        ZONE_TEMPLATE: _render_template(
            "managed-zone",
            (
                "- component: beta\n            namespace: beta-ns",
                "- component: gamma\n            namespace: gamma-ns",
            ),
            "{{`{{name}}`}}-{{`{{component}}`}}",
            (
                "/values/{{ $hub }}/{{`{{name}}`}}/{{`{{component}}`}}.yaml",
                "/values/{{ $hub }}/hosted-clusters/{{`{{component}}`}}.yaml",
            ),
            namespace="{{`{{namespace}}`}}",
        ),
        FIXED_TEMPLATE: _render_template(
            "managed-fixed",
            ("- component: delta",),
            "{{`{{name}}`}}-{{`{{component}}`}}",
            ("/values/{{ $hub }}/{{`{{name}}`}}/{{`{{component}}`}}.yaml",),
            release_name="fixed-name",
            namespace="fixed-ns",
        ),
        ORPHAN_TEMPLATE: _render_template(
            "managed-orphan",
            ("- component: epsilon",),
            "{{`{{name}}`}}-{{`{{component}}`}}",
            ("/values/{{ $hub }}/{{`{{name}}`}}/{{`{{component}}`}}.yaml",),
            release_name="fixed-release",
            namespace="{{`{{missing}}`}}",
        ),
        CORAL_DROP_IN: (
            "apiVersion: argoproj.io/v1alpha1\n"
            "kind: Application\n"
            "metadata:\n"
            "  name: willow-coral\n"
            "spec:\n"
            "  source:\n"
            "    path: charts/coral\n"
            "    helm:\n"
            "      valueFiles:\n"
            f"        - /values/{RENDER_HUB}/coral.yaml\n"
            "  destination:\n"
            "    server: https://kubernetes.default.svc\n"
            "    namespace: coral-ns\n"
        ),
        URCHIN_DROP_IN: (
            "apiVersion: argoproj.io/v1alpha1\n"
            "kind: Application\n"
            "metadata:\n"
            "  name: willow-urchin\n"
            "spec:\n"
            "  source:\n"
            "    path: charts/urchin\n"
        ),
        WRACK_DROP_IN: (
            "apiVersion: v1\n"
            "kind: ConfigMap\n"
            "metadata:\n"
            "  name: wrack-app\n"
            "data:\n"
            "  note: not an application\n"
        ),
        RENDER_PLACEMENTS: "placements: []\n",
        RENDER_WORKLOAD_VALUES: "clusterLabels: {}\n",
        f"values/{RENDER_HUB}/coral.yaml": "enabled: true\n",
    }


class ChartRenderNamesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.inventory = collect_chart_inventory(
            RenderInputsClient(_render_tree()), environment=RENDER_ENVIRONMENT
        )

    def json_row(self, cluster: str, chart: str) -> dict:
        document = json.loads(
            render_chart_inventory(self.inventory, view="cluster", format="json")
        )
        return next(
            row
            for row in document["clusters"][cluster]["charts"]
            if row["chart"] == chart
        )

    def test_hub_component_list_without_release_name_or_namespace(self) -> None:
        for chart in ("alpha", "beta"):
            with self.subTest(chart=chart):
                row = self.json_row(RENDER_HUB, chart)

                self.assertEqual(row["application_name"], f"hub-{chart}")
                self.assertIsNone(row["release_name"])
                self.assertIsNone(row["namespace"])
                self.assertEqual(row["render_inputs_unresolved"], [])

    def test_managed_release_name_and_cluster_name(self) -> None:
        row = self.json_row(RENDER_WORKLOAD, "alpha")

        self.assertEqual(row["application_name"], "willow-tide0-alpha")
        self.assertEqual(row["release_name"], "alpha")
        self.assertIsNone(row["namespace"])
        self.assertEqual(row["render_inputs_unresolved"], [])

    def test_element_namespaces_follow_their_own_component(self) -> None:
        beta = self.json_row(RENDER_WORKLOAD, "beta")
        gamma = self.json_row(RENDER_WORKLOAD, "gamma")

        self.assertEqual(beta["application_name"], "willow-tide0-beta")
        self.assertEqual(beta["namespace"], "beta-ns")
        self.assertEqual(beta["render_inputs_unresolved"], [])
        self.assertEqual(gamma["application_name"], "willow-tide0-gamma")
        self.assertEqual(gamma["namespace"], "gamma-ns")
        self.assertNotEqual(beta["namespace"], gamma["namespace"])
        self.assertEqual(gamma["render_inputs_unresolved"], [])

    def test_literal_release_name_and_namespace_are_kept(self) -> None:
        row = self.json_row(RENDER_WORKLOAD, "delta")

        self.assertEqual(row["application_name"], "willow-tide0-delta")
        self.assertEqual(row["release_name"], "fixed-name")
        self.assertEqual(row["namespace"], "fixed-ns")
        self.assertEqual(row["render_inputs_unresolved"], [])

    def test_unresolvable_placeholder_names_its_key(self) -> None:
        row = self.json_row(RENDER_WORKLOAD, "epsilon")

        self.assertEqual(row["application_name"], "willow-tide0-epsilon")
        self.assertEqual(row["release_name"], "fixed-release")
        self.assertIsNone(row["namespace"])
        self.assertEqual(row["render_inputs_unresolved"], ["namespace"])

    def test_drop_in_application_name_and_namespace(self) -> None:
        coral = self.json_row(RENDER_HUB, "coral-app")
        urchin = self.json_row(RENDER_HUB, "urchin-app")

        self.assertEqual(coral["application_name"], "willow-coral")
        self.assertIsNone(coral["release_name"])
        self.assertEqual(coral["namespace"], "coral-ns")
        self.assertEqual(coral["render_inputs_unresolved"], [])
        self.assertEqual(urchin["application_name"], "willow-urchin")
        self.assertIsNone(urchin["release_name"])
        self.assertIsNone(urchin["namespace"])
        self.assertEqual(urchin["render_inputs_unresolved"], [])

    def test_drop_in_that_is_not_an_application_reports_no_names(self) -> None:
        row = self.json_row(RENDER_HUB, "wrack-app")

        self.assertFalse(row["value_files_resolved"])
        self.assertIsNone(row["application_name"])
        self.assertIsNone(row["release_name"])
        self.assertIsNone(row["namespace"])
        self.assertEqual(row["render_inputs_unresolved"], RENDER_NAME_KEYS)

    def test_missing_manifest_reports_no_names(self) -> None:
        from moc_env.charts import _render_input_for

        inputs = _render_input_for(
            {},
            RENDER_HUB,
            RENDER_WORKLOAD,
            "orphan",
            {"chart": "orphan", "application_set": "vanished"},
            None,
        )

        self.assertIsNone(inputs["manifest"])
        self.assertFalse(inputs["value_files_resolved"])
        self.assertIsNone(inputs["application_name"])
        self.assertIsNone(inputs["release_name"])
        self.assertIsNone(inputs["namespace"])
        self.assertEqual(inputs["render_inputs_unresolved"], RENDER_NAME_KEYS)

    def test_name_keys_sit_with_the_other_render_inputs(self) -> None:
        row = self.json_row(RENDER_WORKLOAD, "alpha")

        self.assertEqual(
            list(row)[-4:],
            ["application_name", "release_name", "namespace", "render_inputs_unresolved"],
        )

    def test_text_and_markdown_cluster_views_are_unchanged(self) -> None:
        baseline = replace(
            self.inventory,
            clusters=tuple(
                replace(cluster, render_inputs={})
                for cluster in self.inventory.clusters
            ),
        )
        for output_format in ("text", "markdown"):
            with self.subTest(format=output_format):
                self.assertEqual(
                    render_chart_inventory(
                        self.inventory, view="cluster", format=output_format
                    ),
                    render_chart_inventory(
                        baseline, view="cluster", format=output_format
                    ),
                )

        for name in (*RENDER_NAME_KEYS, "render_inputs_unresolved"):
            self.assertNotIn(name, render_chart_inventory(
                self.inventory, view="cluster", format="text"
            ))
            self.assertNotIn(
                name,
                render_chart_inventory(
                    self.inventory, view="cluster", format="markdown"
                ),
            )


class ChartRenderNamesAlwaysPresentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.inventory = collect_chart_inventory(
            RenderInputsClient(_tree()), environment=ENVIRONMENT
        )

    def test_manifest_without_render_names_still_carries_the_keys(self) -> None:
        document = json.loads(
            render_chart_inventory(self.inventory, view="cluster", format="json")
        )
        row = next(
            row
            for row in document["clusters"][HUB]["charts"]
            if row["chart"] == "tidepool"
        )

        self.assertTrue(row["value_files_resolved"])
        self.assertIsNone(row["application_name"])
        self.assertIsNone(row["release_name"])
        self.assertIsNone(row["namespace"])
        self.assertEqual(row["render_inputs_unresolved"], ["application_name"])


if __name__ == "__main__":
    unittest.main()
