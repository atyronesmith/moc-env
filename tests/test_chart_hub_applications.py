"""Helm parameters, hosted-cluster Applications, and kustomize deliveries."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace

from fakes import FakeGitHubClient

from moc_env.charts import collect_chart_inventory, render_chart_inventory

HUB = "willow-infra"
ENVIRONMENT = "willow"
TIDE0 = "willow-tide0"
TIDE1 = "willow-tide1"

HUB_LIST = "applicationsets/templates/hub/hub-parts.yaml"
CLUSTER_MAKER = "applicationsets/templates/hub/cluster-maker.yaml"
CLUSTER_GUARD = "applicationsets/templates/hub/cluster-guard.yaml"
REEF_TEMPLATE = "applicationsets/templates/hub/reef-shaper.yaml"
VEIL_TEMPLATE = "applicationsets/templates/managed/managed-veil.yaml"
EMBER_DROP_IN = f"apps/{HUB}/ember-app.yaml"
PLACEMENTS = f"values/{HUB}/local-cluster/acm-placements.yaml"
TIDE0_VALUES = f"hosted-clusters/{HUB}/{TIDE0}/values.yaml"
TIDE1_VALUES = f"hosted-clusters/{HUB}/{TIDE1}/values.yaml"
COMPLIANCE_MARKER = f"hosted-clusters/{HUB}/compliance.yaml"
HUB_NOTES = f"hosted-clusters/{HUB}/notes.txt"

HUB_LIST_TEXT = """apiVersion: argoproj.io/v1alpha1
kind: ApplicationSet
metadata:
  name: hub-parts
spec:
  generators:
    - list:
        elements:
          - component: cinder
  template:
    spec:
      source:
        path: "charts/{{`{{component}}`}}"
        helm:
          valueFiles:
            - "/values/{{ $hub }}/{{`{{component}}`}}.yaml"
"""

CLUSTER_MAKER_TEXT = """{{- $hub := required "hubName must be set" .Values.hubName }}
apiVersion: argoproj.io/v1alpha1
kind: ApplicationSet
metadata:
  name: cluster-maker
spec:
  goTemplate: true
  generators:
    - git:
        repoURL: https://github.com/example-shore/apps.git
        revision: main
        directories:
          - path: "hosted-clusters/{{ $hub }}/*"
  template:
    metadata:
      name: "{{`{{.path.basename}}`}}-maker"
    spec:
      source:
        repoURL: https://github.com/example-shore/apps.git
        targetRevision: main
        path: charts/alpha
        helm:
          ignoreMissingValueFiles: true
          valueFiles:
            - "/hosted-clusters/{{ $hub }}/values.yaml"
            - "/{{`{{.path.path}}`}}/values.yaml"
      destination:
        server: https://kubernetes.default.svc
        namespace: maker-ns
"""

CLUSTER_GUARD_TEXT = """{{- $hub := required "hubName must be set" .Values.hubName }}
apiVersion: argoproj.io/v1alpha1
kind: ApplicationSet
metadata:
  name: cluster-guard
spec:
  goTemplate: true
  generators:
    - matrix:
        generators:
          - git:
              repoURL: https://github.com/example-shore/apps.git
              revision: main
              files:
                - path: "hosted-clusters/{{ $hub }}/compliance.yaml"
          - git:
              repoURL: https://github.com/example-shore/apps.git
              revision: main
              pathParamPrefix: cluster
              directories:
                - path: "hosted-clusters/{{ $hub }}/*"
  template:
    metadata:
      name: "{{`{{.cluster.path.basename}}`}}-guard"
    spec:
      source:
        repoURL: https://github.com/example-shore/apps.git
        targetRevision: main
        path: charts/bravo
        helm:
          ignoreMissingValueFiles: true
          valueFiles:
            - "/hosted-clusters/{{ $hub }}/compliance.yaml"
            - "/{{`{{.cluster.path.path}}`}}/compliance.yaml"
          parameters:
            - name: clusterName
              value: "{{`{{.cluster.path.basename}}`}}"
      destination:
        server: https://kubernetes.default.svc
        namespace: guard-ns
"""

REEF_TEMPLATE_TEXT = """{{- $hub := required "hubName must be set" .Values.hubName }}
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: reef-shaper
spec:
  project: default
  source:
    repoURL: https://github.com/example-shore/apps.git
    targetRevision: main
    path: "kustomize/reef/overlays/{{ $hub }}"
  destination:
    server: https://kubernetes.default.svc
    namespace: reef-ns
"""

VEIL_TEMPLATE_TEXT = """{{- $hub := required "hubName must be set" .Values.hubName }}
apiVersion: argoproj.io/v1alpha1
kind: ApplicationSet
metadata:
  name: managed-veil
spec:
  generators:
    - clusterDecisionResource:
        configMapRef: acm-placement
        labelSelector:
          matchLabels:
            cluster.open-cluster-management.io/placement: veil-clusters
  template:
    metadata:
      name: "{{`{{name}}`}}-veil"
    spec:
      source:
        repoURL: https://github.com/example-shore/apps.git
        targetRevision: main
        path: "kustomize/veil/overlays/{{`{{name}}`}}"
      destination:
        server: "{{`{{server}}`}}"
        namespace: veil-ns
"""

EMBER_DROP_IN_TEXT = """apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: ember-app
spec:
  source:
    path: charts/ember
    helm:
      valueFiles:
        - /values/willow-infra/ember.yaml
      parameters:
        - name: mode
          value: bright
        - name: level
          value: quiet
"""


class HubApplicationsClient(FakeGitHubClient):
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


def _tree(extra: dict[str, str] | None = None, marker: bool = False) -> dict[str, str]:
    """One invented hub with two hosted clusters and mixed deliveries."""

    files = {
        HUB_LIST: HUB_LIST_TEXT,
        CLUSTER_MAKER: CLUSTER_MAKER_TEXT,
        REEF_TEMPLATE: REEF_TEMPLATE_TEXT,
        VEIL_TEMPLATE: VEIL_TEMPLATE_TEXT,
        EMBER_DROP_IN: EMBER_DROP_IN_TEXT,
        PLACEMENTS: (
            "placements:\n"
            "  - name: veil-clusters\n"
            "    matchLabels:\n"
            '      example.test/feature-veil: "true"\n'
        ),
        TIDE0_VALUES: "clusterLabels:\n  example.test/feature-veil: \"true\"\n",
        TIDE1_VALUES: "clusterLabels: {}\n",
        HUB_NOTES: "not a cluster\n",
    }
    if marker:
        files[COMPLIANCE_MARKER] = "guarded: true\n"
        files[CLUSTER_GUARD] = CLUSTER_GUARD_TEXT
    files.update(extra or {})
    return files


def _inventory(files: dict[str, str]):
    return collect_chart_inventory(
        HubApplicationsClient(files), environment=ENVIRONMENT
    )


def _document(files: dict[str, str]) -> dict:
    return json.loads(
        render_chart_inventory(_inventory(files), view="cluster", format="json")
    )


def _chart_row(document: dict, cluster: str, chart: str) -> dict:
    return next(
        row
        for row in document["clusters"][cluster]["charts"]
        if row["chart"] == chart
    )


class HelmParametersTest(unittest.TestCase):
    def test_drop_in_parameters_appear_in_order(self) -> None:
        row = _chart_row(_document(_tree()), HUB, "ember-app")

        self.assertEqual(
            row["helm_parameters"],
            [{"name": "mode", "value": "bright"}, {"name": "level", "value": "quiet"}],
        )
        self.assertEqual(row["render_inputs_unresolved"], [])

    def test_manifest_without_parameters_is_empty(self) -> None:
        row = _chart_row(_document(_tree()), HUB, "cinder")

        self.assertEqual(row["helm_parameters"], [])
        self.assertEqual(row["render_inputs_unresolved"], ["application_name"])


class HostedClusterApplicationsTest(unittest.TestCase):
    def test_one_entry_per_cluster_directory(self) -> None:
        document = _document(_tree())
        entries = document["clusters"][HUB]["hosted_cluster_applications"]

        self.assertEqual([entry["cluster"] for entry in entries], [TIDE0, TIDE1])
        for entry, cluster in zip(entries, (TIDE0, TIDE1)):
            self.assertEqual(entry["chart"], "alpha")
            self.assertEqual(entry["chart_path"], "charts/alpha")
            self.assertEqual(entry["manifest"], CLUSTER_MAKER)
            self.assertEqual(entry["application_name"], f"{cluster}-maker")
            self.assertIsNone(entry["release_name"])
            self.assertEqual(entry["namespace"], "maker-ns")
            self.assertEqual(
                entry["value_files"],
                [
                    {
                        "path": f"hosted-clusters/{HUB}/values.yaml",
                        "exists": False,
                    },
                    {
                        "path": f"hosted-clusters/{HUB}/{cluster}/values.yaml",
                        "exists": True,
                    },
                ],
            )
            self.assertTrue(entry["value_files_resolved"])
            self.assertEqual(entry["helm_parameters"], [])
            self.assertEqual(entry["render_inputs_unresolved"], [])

    def test_marker_adds_guard_entries_after_the_maker(self) -> None:
        entries = _document(_tree(marker=True))["clusters"][HUB][
            "hosted_cluster_applications"
        ]

        self.assertEqual(
            [(entry["cluster"], entry["manifest"]) for entry in entries],
            [
                (TIDE0, CLUSTER_MAKER),
                (TIDE0, CLUSTER_GUARD),
                (TIDE1, CLUSTER_MAKER),
                (TIDE1, CLUSTER_GUARD),
            ],
        )
        guard0, guard1 = entries[1], entries[3]
        for guard, cluster in zip((guard0, guard1), (TIDE0, TIDE1)):
            self.assertEqual(guard["chart"], "bravo")
            self.assertEqual(guard["application_name"], f"{cluster}-guard")
            self.assertEqual(guard["namespace"], "guard-ns")
            self.assertEqual(
                guard["helm_parameters"],
                [{"name": "clusterName", "value": cluster}],
            )
            self.assertEqual(
                guard["value_files"],
                [
                    {
                        "path": f"hosted-clusters/{HUB}/compliance.yaml",
                        "exists": True,
                    },
                    {
                        "path": f"hosted-clusters/{HUB}/{cluster}/compliance.yaml",
                        "exists": False,
                    },
                ],
            )
            self.assertEqual(guard["render_inputs_unresolved"], [])

    def test_without_marker_there_are_no_guard_entries(self) -> None:
        entries = _document(_tree())["clusters"][HUB]["hosted_cluster_applications"]

        self.assertEqual(
            [entry["manifest"] for entry in entries],
            [CLUSTER_MAKER, CLUSTER_MAKER],
        )

    def test_a_file_under_the_hub_directory_is_not_a_cluster(self) -> None:
        entries = _document(_tree())["clusters"][HUB]["hosted_cluster_applications"]

        self.assertEqual(
            [entry["cluster"] for entry in entries],
            [TIDE0, TIDE1],
        )
        self.assertNotIn("notes.txt", [entry["cluster"] for entry in entries])

    def test_other_path_prefix_resolves_only_its_own_placeholders(self) -> None:
        odd = (
            CLUSTER_MAKER_TEXT.replace(
                'name: "{{`{{.path.basename}}`}}-maker"',
                'name: "{{`{{.other.path.basename}}`}}-odd"',
            )
            .replace(
                "        namespace: maker-ns",
                '        namespace: "{{`{{.cluster.path.basename}}`}}-ns"',
            )
            .replace(
                "        directories:",
                "        pathParamPrefix: other\n        directories:",
            )
        )
        tree = _tree({CLUSTER_MAKER: odd})
        entries = _document(tree)["clusters"][HUB]["hosted_cluster_applications"]

        self.assertEqual([entry["cluster"] for entry in entries], [TIDE0, TIDE1])
        for entry in entries:
            self.assertEqual(entry["application_name"], f"{entry['cluster']}-odd")
            self.assertIsNone(entry["namespace"])
            self.assertEqual(entry["render_inputs_unresolved"], ["namespace"])

    def test_workload_entries_have_no_hosted_applications_key(self) -> None:
        document = _document(_tree())

        self.assertNotIn(
            "hosted_cluster_applications", document["clusters"][TIDE0]
        )
        self.assertNotIn(
            "hosted_cluster_applications", document["clusters"][TIDE1]
        )


class KustomizeApplicationsTest(unittest.TestCase):
    def test_hub_application_with_kustomization_file(self) -> None:
        tree = _tree({f"kustomize/reef/overlays/{HUB}/kustomization.yaml": "x\n"})
        entries = _document(tree)["clusters"][HUB]["kustomize_applications"]

        self.assertEqual(
            entries,
            [
                {
                    "application_name": "reef-shaper",
                    "manifest": REEF_TEMPLATE,
                    "path": f"kustomize/reef/overlays/{HUB}",
                    "exists": True,
                    "namespace": "reef-ns",
                }
            ],
        )

    def test_hub_application_without_kustomization_file(self) -> None:
        entries = _document(_tree())["clusters"][HUB]["kustomize_applications"]

        self.assertEqual(
            entries,
            [
                {
                    "application_name": "reef-shaper",
                    "manifest": REEF_TEMPLATE,
                    "path": f"kustomize/reef/overlays/{HUB}",
                    "exists": False,
                    "namespace": "reef-ns",
                }
            ],
        )

    def test_managed_application_set_follows_the_placement(self) -> None:
        document = _document(_tree())

        self.assertEqual(
            document["clusters"][TIDE0]["kustomize_applications"],
            [
                {
                    "application_name": f"{TIDE0}-veil",
                    "manifest": VEIL_TEMPLATE,
                    "path": f"kustomize/veil/overlays/{TIDE0}",
                    "exists": False,
                    "namespace": "veil-ns",
                }
            ],
        )
        self.assertEqual(
            document["clusters"][TIDE1]["kustomize_applications"], []
        )

    def test_cluster_without_kustomize_delivery(self) -> None:
        entries = _document(_tree())["clusters"][TIDE1]["kustomize_applications"]

        self.assertEqual(entries, [])


class UnchangedOutputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.inventory = _inventory(_tree(marker=True))

    def test_views_and_rows_are_unchanged(self) -> None:
        inventory = self.inventory
        without_parameters = replace(
            inventory,
            clusters=tuple(
                replace(
                    cluster,
                    render_inputs={
                        chart: {
                            key: value
                            for key, value in inputs.items()
                            if key != "helm_parameters"
                        }
                        for chart, inputs in cluster.render_inputs.items()
                    },
                )
                for cluster in inventory.clusters
            ),
        )
        stripped = replace(
            inventory,
            clusters=tuple(
                replace(
                    cluster,
                    render_inputs={},
                    hosted_cluster_applications=(),
                    kustomize_applications=(),
                )
                for cluster in inventory.clusters
            ),
        )
        for output_format in ("text", "markdown"):
            with self.subTest(format=output_format):
                self.assertEqual(
                    render_chart_inventory(
                        inventory, view="cluster", format=output_format
                    ),
                    render_chart_inventory(
                        stripped, view="cluster", format=output_format
                    ),
                )
        current = json.loads(
            render_chart_inventory(inventory, view="cluster", format="json")
        )
        baseline = json.loads(
            render_chart_inventory(
                without_parameters, view="cluster", format="json"
            )
        )
        self.assertEqual(list(current["clusters"]), list(baseline["clusters"]))
        for name, entry in baseline["clusters"].items():
            old_rows = entry["charts"]
            new_rows = current["clusters"][name]["charts"]
            self.assertEqual(len(old_rows), len(new_rows))
            for old_row, new_row in zip(old_rows, new_rows):
                self.assertIn("helm_parameters", new_row)
                self.assertEqual(
                    {
                        key: value
                        for key, value in new_row.items()
                        if key != "helm_parameters"
                    },
                    old_row,
                )


if __name__ == "__main__":
    unittest.main()
