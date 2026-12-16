"""Offline coverage for ``moc-env charts --details``."""

from __future__ import annotations

import contextlib
import io
import json
import unittest

from fakes import FakeGitHubClient

from moc_env import cli
from moc_env.chart_details import leaf_count, value_layer_counts
from moc_env.charts import collect_chart_inventory, render_chart_inventory

HUB = "willow-infra"
ENVIRONMENT = "willow"
WORKLOAD = "willow-tide0"
SHA = "3333333333333333333333333333333333333333"
SHORT_SHA = "3333333"

HUB_TEMPLATE = "applicationsets/templates/hub/hub-components.yaml"
ALPHA_TEMPLATE = "applicationsets/templates/managed/managed-alpha.yaml"
BETA_TEMPLATE = "applicationsets/templates/managed/managed-beta.yaml"
DRIFT_TEMPLATE = "applicationsets/templates/managed/managed-drift.yaml"
SECURE_TEMPLATE = "applicationsets/templates/managed/secure-clusters.yaml"
PLACEMENTS = f"values/{HUB}/local-cluster/acm-placements.yaml"
WORKLOAD_VALUES = f"hosted-clusters/{HUB}/{WORKLOAD}/values.yaml"

NO_ORDERING = (
    "No ordering between charts is declared. Each chart is its own Application; "
    "they are applied in parallel and retried until their dependencies exist."
)


def _template(
    name: str,
    components: tuple[str, ...],
    value_files: tuple[str, ...],
    placement: str | None = None,
) -> str:
    lines = [
        "apiVersion: argoproj.io/v1alpha1",
        "kind: ApplicationSet",
        "metadata:",
        f"  name: {name}",
        "spec:",
        "  generators:",
    ]
    if placement is None:
        lines.append("    - list:")
    else:
        lines.extend(
            [
                "    - clusterDecisionResource:",
                "        configMapRef: acm-placement",
                "        labelSelector:",
                "          matchLabels:",
                "            cluster.open-cluster-management.io/placement:"
                f" {placement}",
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


def _placements() -> str:
    return (
        "placements:\n"
        "  - name: gpu-clusters\n"
        "    matchLabels:\n"
        '      example.test/feature-gpu: "true"\n'
    )


def _layering_tree() -> dict[str, str]:
    return {
        HUB_TEMPLATE: _template(
            "hub-components", ("beacon",), ("/values/{{ $hub }}/beacon.yaml",)
        ),
        ALPHA_TEMPLATE: _template(
            "managed-alpha",
            ("sundial", "lantern"),
            (
                "/values/{{ $hub }}/{{`{{component}}`}}.yaml",
                "/values/{{ $hub }}/{{`{{name}}`}}/{{`{{component}}`}}.yaml",
            ),
            "all-managed-clusters",
        ),
        BETA_TEMPLATE: _template(
            "managed-beta",
            ("compass",),
            ("/values/{{ $hub }}/{{`{{name}}`}}/{{`{{component}}`}}.yaml",),
            "gpu-clusters",
        ),
        DRIFT_TEMPLATE: _template(
            "managed-drift",
            ("driftwood",),
            (
                "/values/{{ $hub }}/{{`{{name}}`}}/"
                "{{`{{component}}`}}-{{ .Values.extraSuffix }}.yaml",
            ),
            "all-managed-clusters",
        ),
        PLACEMENTS: _placements(),
        WORKLOAD_VALUES: (
            "clusterLabels:\n"
            '  example.test/feature-gpu: "true"\n'
        ),
        "charts/beacon/values.yaml": "enabled: true\n",
        "charts/sundial/values.yaml": (
            "replicas: 1\n"
            "image:\n"
            "  repo: example.test/sundial\n"
            '  tag: "1.0"\n'
            "mode: fast\n"
        ),
        f"values/{HUB}/sundial.yaml": (
            "replicas: 3\n"
            "image:\n"
            '  tag: "1.0"\n'
            "mode: slow\n"
        ),
        f"values/{HUB}/{WORKLOAD}/sundial.yaml": (
            "image:\n"
            "  repo: example.test/sundial-local\n"
            "newKey: 7\n"
        ),
        "charts/lantern/values.yaml": "replicas: 1\nmode: fast\n",
        f"values/{HUB}/{WORKLOAD}/lantern.yaml": "replicas: 2\nextra: true\n",
        "charts/compass/values.yaml": "mode: fast\n",
        f"values/{HUB}/{WORKLOAD}/compass.yaml": "mode: [unterminated\n",
        "charts/driftwood/values.yaml": "mode: fast\n",
    }


def _delivery_tree() -> dict[str, str]:
    return {
        HUB_TEMPLATE: _template(
            "hub-components", ("beacon",), ("/values/{{ $hub }}/beacon.yaml",)
        ),
        ALPHA_TEMPLATE: _template(
            "managed-alpha",
            ("sundial",),
            ("/values/{{ $hub }}/{{`{{component}}`}}.yaml",),
            "all-managed-clusters",
        ),
        BETA_TEMPLATE: _template(
            "managed-beta",
            ("compass",),
            ("/values/{{ $hub }}/{{`{{name}}`}}/{{`{{component}}`}}.yaml",),
            "gpu-clusters",
        ),
        PLACEMENTS: _placements(),
        WORKLOAD_VALUES: (
            "clusterLabels:\n"
            '  example.test/feature-gpu: "true"\n'
        ),
        "charts/beacon/values.yaml": "enabled: true\n",
        "charts/sundial/values.yaml": "replicas: 1\n",
        "charts/compass/values.yaml": "mode: fast\n",
        f"values/{HUB}/sundial.yaml": "replicas: 2\n",
        f"values/{HUB}/{WORKLOAD}/compass.yaml": "mode: slow\n",
    }


def _d1_tree() -> dict[str, str]:
    return {
        HUB_TEMPLATE: _template(
            "hub-components",
            ("abacus",),
            (
                "/values/{{ $hub }}/{{`{{component}}`}}.yaml",
                "/values/{{ $hub }}/local-cluster/{{`{{component}}`}}.yaml",
            ),
        ),
        "charts/abacus/values.yaml": "a: 1\nb:\n  c: 2\n  d: 3\n",
        f"values/{HUB}/abacus.yaml": "a: 1\nb:\n  c: 9\ne: 5\n",
        f"values/{HUB}/local-cluster/abacus.yaml": (
            "b:\n  c: 9\n  d: 4\ne: 6\n"
        ),
    }


def _small_tree() -> dict[str, str]:
    return {
        HUB_TEMPLATE: _template("hub-components", ("sundial",), ()),
        f"values/{HUB}/beacon.yaml": "enabled: true\n",
        "charts/sundial/values.yaml": "replicas: 1\n",
    }


def _multi_placement_template(
    name: str,
    entries: tuple[tuple[str, tuple[str, ...]], ...],
    value_files: tuple[str, ...],
) -> str:
    lines = [
        "apiVersion: argoproj.io/v1alpha1",
        "kind: ApplicationSet",
        "metadata:",
        f"  name: {name}",
        "spec:",
        "  generators:",
    ]
    for placement, components in entries:
        lines.extend(
            [
                "    - matrix:",
                "        generators:",
                "          - clusterDecisionResource:",
                "              configMapRef: acm-placement",
                "              labelSelector:",
                "                matchLabels:",
                "                  cluster.open-cluster-management.io/placement:"
                f" {placement}",
                "          - list:",
                "              elements:",
            ]
        )
        lines.extend(
            f"                - component: {component}" for component in components
        )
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


def _hub_sources_tree() -> dict[str, str]:
    return {
        HUB_TEMPLATE: _template("hub-parts", ("sundial",), ()),
        f"apps/{HUB}/extra-apps.yaml": (
            "apiVersion: argoproj.io/v1alpha1\n"
            "kind: Application\n"
            "metadata:\n"
            "  name: extra-apps\n"
            "spec:\n"
            "  source:\n"
            "    path: charts/starling\n"
            "    helm:\n"
            "      valueFiles: []\n"
        ),
        f"values/{HUB}/sundial.yaml": "enabled: true\n",
        "charts/sundial/values.yaml": "replicas: 1\n",
        "charts/starling/values.yaml": "mode: fast\n",
    }


def _multi_placement_tree() -> dict[str, str]:
    return {
        HUB_TEMPLATE: _template("hub-components", ("beacon",), ()),
        SECURE_TEMPLATE: _multi_placement_template(
            "secure-clusters",
            (
                ("all-clusters", ("sundial", "lantern")),
                ("storage-clusters", ("compass",)),
            ),
            ("/values/{{ $hub }}/{{`{{name}}`}}/{{`{{component}}`}}.yaml",),
        ),
        PLACEMENTS: (
            "placements:\n"
            "  - name: all-clusters\n"
            "    matchLabels: {}\n"
            "  - name: storage-clusters\n"
            "    matchLabels:\n"
            '      example.test/feature-storage: "true"\n'
        ),
        WORKLOAD_VALUES: (
            "clusterLabels:\n"
            '  example.test/feature-storage: "true"\n'
        ),
        f"values/{HUB}/beacon.yaml": "enabled: true\n",
        "charts/beacon/values.yaml": "enabled: true\n",
        "charts/sundial/values.yaml": "replicas: 1\n",
        "charts/lantern/values.yaml": "replicas: 1\n",
        "charts/compass/values.yaml": "mode: fast\n",
    }


class DetailsClient(FakeGitHubClient):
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


def _inventory(tree: dict[str, str]):
    return collect_chart_inventory(DetailsClient(tree), environment=ENVIRONMENT)


def _markdown(tree: dict[str, str], details: bool = True) -> str:
    return render_chart_inventory(
        _inventory(tree), view="cluster", format="markdown", details=details
    )


def _section(markdown: str, heading: str) -> str:
    return markdown.rsplit(heading, 1)[1]


def _url(path: str) -> str:
    return f"https://github.com/CCI-MOC/oac-apps/blob/{SHA}/{path}"


def _tree_url(path: str) -> str:
    return f"https://github.com/CCI-MOC/oac-apps/tree/{SHA}/{path}"


class ValueLayerCountsTest(unittest.TestCase):
    def test_acceptance_layers(self) -> None:
        counts = value_layer_counts(
            {"a": 1, "b": {"c": 2, "d": 3}},
            [
                {"a": 1, "b": {"c": 9}, "e": 5},
                {"b": {"c": 9, "d": 4}, "e": 6},
            ],
        )

        self.assertEqual(
            counts[0],
            {"sets": 3, "changed": 1, "added": 1, "restated": 1},
        )
        self.assertEqual(
            counts[1],
            {"sets": 3, "changed": 2, "added": 0, "restated": 1},
        )

    def test_list_and_empty_mapping_are_each_one_leaf(self) -> None:
        counts = value_layer_counts(
            {},
            [{"items": [1, 2], "empty": {}}],
        )

        self.assertEqual(counts[0]["sets"], 2)
        self.assertEqual(counts[0]["added"], 2)
        self.assertEqual(leaf_count({"items": [1, 2], "empty": {}}), 2)


class MarkdownDetailsTest(unittest.TestCase):
    def test_workload_layers_in_manifest_order(self) -> None:
        markdown = _markdown(_layering_tree())
        values = _section(markdown, "#### Values layering")
        rows = [
            line for line in values.splitlines() if "sundial" in line
        ]

        self.assertEqual(len(rows), 3)
        self.assertIn(
            f"| [sundial]({_tree_url('charts/sundial')}) | 1 | "
            f"[charts/sundial/values.yaml]({_url('charts/sundial/values.yaml')}) "
            "(chart defaults) | 4 | - | - | - |",
            rows[0],
        )
        self.assertIn(
            f"|  | 2 | [values/{HUB}/sundial.yaml]"
            f"({_url(f'values/{HUB}/sundial.yaml')}) | 3 | 2 | 0 | 1 |",
            rows[1],
        )
        self.assertIn(
            f"|  | 3 | [values/{HUB}/{WORKLOAD}/sundial.yaml]"
            f"({_url(f'values/{HUB}/{WORKLOAD}/sundial.yaml')}) "
            "| 2 | 1 | 1 | 0 |",
            rows[2],
        )

    def test_missing_file_has_no_link_and_is_not_layered(self) -> None:
        values = _section(_markdown(_layering_tree()), "#### Values layering")
        rows = [line for line in values.splitlines() if "lantern" in line]

        self.assertEqual(len(rows), 3)
        self.assertIn(
            f"|  | 2 | values/{HUB}/lantern.yaml (not present) | - | - | - | - |",
            rows[1],
        )
        self.assertNotIn("](", rows[1])
        self.assertIn(
            f"|  | 3 | [values/{HUB}/{WORKLOAD}/lantern.yaml]"
            f"({_url(f'values/{HUB}/{WORKLOAD}/lantern.yaml')}) "
            "| 2 | 1 | 1 | 0 |",
            rows[2],
        )

    def test_invalid_yaml_is_reported_without_raising(self) -> None:
        values = _section(_markdown(_layering_tree()), "#### Values layering")
        rows = [line for line in values.splitlines() if "compass" in line]

        self.assertEqual(len(rows), 2)
        self.assertIn(
            f"|  | 2 | [values/{HUB}/{WORKLOAD}/compass.yaml]"
            f"({_url(f'values/{HUB}/{WORKLOAD}/compass.yaml')}) "
            "(could not be read) | - | - | - | - |",
            rows[1],
        )

    def test_unresolved_chart_shows_its_reason(self) -> None:
        values = _section(_markdown(_layering_tree()), "#### Values layering")
        rows = [
            line for line in values.splitlines() if line.startswith("| ")
        ]
        index = next(
            index for index, line in enumerate(rows) if "driftwood" in line
        )

        reason = rows[index + 1]
        self.assertIn("value files could not be resolved from", reason)
        self.assertIn(DRIFT_TEMPLATE, reason)
        self.assertIn("| - | - | - | - |", reason)


class DeliveryTest(unittest.TestCase):
    def test_two_application_sets_appear_once_in_first_appearance_order(self) -> None:
        delivery = _section(
            _markdown(_delivery_tree()), "#### How charts reach this cluster"
        )

        self.assertEqual(delivery.count("managed-alpha"), 1)
        self.assertEqual(delivery.count("managed-beta"), 1)
        self.assertLess(delivery.index("managed-alpha"), delivery.index("managed-beta"))
        self.assertIn(
            "ApplicationSet `managed-alpha` (placement `all-managed-clusters`, "
            "feature label `baseline`) delivers 1 chart.",
            delivery,
        )
        self.assertIn(
            "ApplicationSet `managed-beta` (placement `gpu-clusters`, "
            "feature label `example.test/feature-gpu`) delivers 1 chart.",
            delivery,
        )
        self.assertIn(
            f"hosted-clusters/{HUB}/{WORKLOAD}/", delivery
        )

    def test_ordering_line_follows_the_templates(self) -> None:
        without = _markdown(_delivery_tree())
        self.assertIn(NO_ORDERING, without)

        tree = _delivery_tree()
        tree[ALPHA_TEMPLATE] = (
            tree[ALPHA_TEMPLATE]
            + '  annotations:\n    argocd.argoproj.io/sync-wave: "1"\n'
        )
        with_directive = _markdown(tree)

        self.assertIn(
            "Ordering directives are present in: "
            f"`{ALPHA_TEMPLATE}`. They are not interpreted here.",
            with_directive,
        )
        self.assertNotIn(NO_ORDERING, with_directive)


class DeliverySourceTest(unittest.TestCase):
    def test_hub_names_application_sets_and_applications(self) -> None:
        delivery = _section(
            _markdown(_hub_sources_tree()), "#### How charts reach this cluster"
        )

        self.assertIn("ApplicationSet `hub-parts`", delivery)
        self.assertIn("Application `extra-apps`", delivery)
        self.assertNotIn("ApplicationSet `extra-apps`", delivery)

    def test_workload_groups_one_application_set_by_placement(self) -> None:
        delivery = _section(
            _markdown(_multi_placement_tree()),
            "#### How charts reach this cluster",
        )

        self.assertIn(
            "ApplicationSet `secure-clusters` (placement `all-clusters`, "
            "feature label `baseline`) delivers 2 charts.",
            delivery,
        )
        self.assertIn(
            "ApplicationSet `secure-clusters` (placement `storage-clusters`, "
            "feature label `example.test/feature-storage`) delivers 1 chart.",
            delivery,
        )
        self.assertEqual(
            delivery.count("ApplicationSet `secure-clusters`"), 2
        )


class JsonDetailsTest(unittest.TestCase):
    def _row(self, details: bool) -> dict:
        document = json.loads(
            render_chart_inventory(
                _inventory(_d1_tree()),
                view="cluster",
                format="json",
                details=details,
            )
        )
        return next(
            row
            for row in document["clusters"][HUB]["charts"]
            if row["chart"] == "abacus"
        )

    def test_details_carries_defaults_and_layer_counts(self) -> None:
        row = self._row(details=True)

        self.assertEqual(
            row["default_values"],
            {
                "path": "charts/abacus/values.yaml",
                "exists": True,
                "values": 3,
            },
        )
        first, second = row["value_files"]
        self.assertEqual(
            {key: first[key] for key in ("sets", "changed", "added", "restated")},
            {"sets": 3, "changed": 1, "added": 1, "restated": 1},
        )
        self.assertEqual(
            {key: second[key] for key in ("sets", "changed", "added", "restated")},
            {"sets": 3, "changed": 2, "added": 0, "restated": 1},
        )

    def test_without_details_the_new_keys_are_absent(self) -> None:
        row = self._row(details=False)

        self.assertNotIn("default_values", row)
        for item in row["value_files"]:
            self.assertNotIn("sets", item)
            self.assertNotIn("changed", item)
            self.assertNotIn("added", item)
            self.assertNotIn("restated", item)


class WithoutDetailsTest(unittest.TestCase):
    def test_cluster_view_is_unchanged(self) -> None:
        inventory = _inventory(_small_tree())

        self.assertEqual(
            render_chart_inventory(inventory, view="cluster", format="text"),
            SMALL_TEXT,
        )
        self.assertEqual(
            render_chart_inventory(inventory, view="cluster", format="markdown"),
            SMALL_MARKDOWN,
        )
        self.assertEqual(
            render_chart_inventory(inventory, view="cluster", format="json"),
            SMALL_JSON,
        )


class DetailsFlagValidationTest(unittest.TestCase):
    def _run(self, arguments: list[str]) -> tuple[int, str]:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(
            io.StringIO()
        ):
            code = cli.main(arguments)
        return code, stderr.getvalue()

    def test_details_with_other_view_exits_two(self) -> None:
        code, stderr = self._run(
            ["charts", "--details", "--view", "summary"]
        )

        self.assertEqual(code, 2)
        self.assertIn("--view cluster", stderr)
        self.assertIn("markdown", stderr)
        self.assertIn("json", stderr)

    def test_details_with_text_output_exits_two(self) -> None:
        code, stderr = self._run(
            ["charts", "--details", "--view", "cluster"]
        )

        self.assertEqual(code, 2)
        self.assertIn("--view cluster", stderr)
        self.assertIn("--format markdown", stderr)
        self.assertIn("json", stderr)


SMALL_TEXT = """willow-infra · hub
  Received charts:

  Chart    Application set  Placement  Feature label  Hub values  Cluster values  Unmet required values  Enabled
  ───────  ───────────────  ─────────  ─────────────  ──────────  ──────────────  ─────────────────────  ───────
  sundial  hub-components   -          hub            no          no              -                      yes

Not shown in the cluster tables: the hosted-cluster chart that creates
each workload cluster on the hub, and kustomize overlays.
Source: CCI-MOC/oac-apps @ main (3333333). Declared configuration,
not live cluster state.
"""

SMALL_MARKDOWN = """### willow-infra (hub)

| Chart | Application set | Placement | Feature label | Hub values | Cluster values | Unmet required values | Enabled |
|---|---|---|---|---|---|---|---|
| [sundial](https://github.com/CCI-MOC/oac-apps/tree/3333333333333333333333333333333333333333/charts/sundial) | hub-components | - | hub | no | no | - | yes |

Not shown in the cluster tables: the hosted-cluster chart that creates
each workload cluster on the hub, and kustomize overlays.
Source: CCI-MOC/oac-apps @ main (3333333). Declared configuration,
not live cluster state.
"""

SMALL_JSON = """{
  "repository": "CCI-MOC/oac-apps",
  "ref": "main",
  "sha": "3333333333333333333333333333333333333333",
  "short_sha": "3333333",
  "view": "cluster",
  "clusters": {
    "willow-infra": {
      "type": "hub",
      "environment": "willow",
      "charts": [
        {
          "chart": "sundial",
          "application_set": "hub-components",
          "placement": null,
          "feature_label": "hub",
          "hub_values_file": false,
          "cluster_values_file": false,
          "unmet_required_values": [],
          "component": true,
          "enabled": true,
          "chart_path": "charts/sundial",
          "manifest": "applicationsets/templates/hub/hub-components.yaml",
          "value_files": [],
          "value_files_resolved": true,
          "helm_parameters": [],
          "application_name": null,
          "release_name": null,
          "namespace": null,
          "render_inputs_unresolved": [
            "application_name"
          ]
        }
      ],
      "hosted_cluster_applications": [],
      "kustomize_applications": []
    }
  },
  "undeployed_charts": [],
  "library_charts": [],
  "unrecognized": [],
  "scope": {
    "mode": "environment",
    "hidden_test_clusters": [],
    "test_clusters": [
      "willow-infra"
    ]
  },
  "footer": "Not shown in the cluster tables: the hosted-cluster chart that creates\\neach workload cluster on the hub, and kustomize overlays.\\nSource: CCI-MOC/oac-apps @ main (3333333). Declared configuration,\\nnot live cluster state."
}
"""


if __name__ == "__main__":
    unittest.main()
