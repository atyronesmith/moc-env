"""Markdown links in chart views point back to the exact source snapshot."""

from __future__ import annotations

import json
import re
import unittest
from dataclasses import replace

from moc_env.chart_page import heading_id, render_chart_page
from moc_env.chart_reference import ChartEntry, ChartList, ChartReference, ValuesReference
from moc_env.charts import (
    ChartCluster,
    ChartInventory,
    _row as _collect_hub_row,
    collect_chart_inventory,
    render_chart_inventory,
)


_SHA = "d7" * 20
_REPOSITORY = "CCI-MOC/oac-apps"


class AuroraNavigationClient:
    """Minimal invented-name repository snapshot for collector coverage."""

    TREE = {
        "values/aurora-hub/aurora-comet.yaml",
        "values/aurora-hub/aurora-sentinel.yaml",
        "values/aurora-hub/local-cluster/aurora-sentinel.yaml",
        "values/aurora-hub/local-cluster/acm-placements.yaml",
        "values/aurora-hub/aurora-worker-east/aurora-comet.yaml",
        "hosted-clusters/aurora-hub/values.yaml",
        "hosted-clusters/aurora-hub/aurora-worker-east/values.yaml",
        "applicationsets/templates/hub/aurora-hub-components.yaml",
        "applicationsets/templates/managed/aurora-components.yaml",
        "charts/aurora-comet/Chart.yaml",
        "charts/aurora-comet/values.yaml",
        "charts/aurora-sentinel/Chart.yaml",
        "charts/aurora-sentinel/values.yaml",
    }
    HUB_APPLICATION_SET = """\
apiVersion: argoproj.io/v1alpha1
kind: ApplicationSet
metadata:
  name: aurora-hub-components
spec:
  generators:
    - list:
        elements:
          - component: aurora-sentinel
  template:
    spec:
      source:
        path: "charts/{{component}}"
        helm:
          valueFiles:
            - "/values/{{ $hub }}/{{`{{component}}`}}.yaml"
            - "/values/{{ $hub }}/local-cluster/{{`{{component}}`}}.yaml"
"""
    APPLICATION_SET = """\
apiVersion: argoproj.io/v1alpha1
kind: ApplicationSet
metadata:
  name: aurora-components
spec:
  generators:
    - clusterDecisionResource:
        configMapRef: acm-placement
        labelSelector:
          matchLabels:
            cluster.open-cluster-management.io/placement: all-managed-clusters
    - list:
        elements:
          - component: aurora-comet
  template:
    metadata:
      annotations:
        cluster.open-cluster-management.io/placement: all-managed-clusters
    spec:
      source:
        path: "charts/{{component}}"
        helm:
          valueFiles:
            - "/values/{{ $hub }}/{{`{{component}}`}}.yaml"
            - "/values/{{ $hub }}/{{`{{name}}`}}/{{`{{component}}`}}.yaml"
"""

    def record_source(self, repository: str, ref: str, sha: str) -> None:
        return None

    def ref_for(self, repository: str) -> str:
        return "main"

    def resolve_commit(self, repository: str, ref: str = "main") -> str:
        return _SHA

    def get_tree(self, repository: str, ref: str = "main"):
        return {path: {"path": path} for path in self.TREE}

    def get_file(self, repository: str, path: str, ref: str = "main") -> str:
        if path == "applicationsets/templates/hub/aurora-hub-components.yaml":
            return self.HUB_APPLICATION_SET
        if path == "applicationsets/templates/managed/aurora-components.yaml":
            return self.APPLICATION_SET
        if path == "values/aurora-hub/local-cluster/acm-placements.yaml":
            return "placements:\n  - name: all-managed-clusters\n    matchLabels: {}\n"
        if path.startswith("hosted-clusters/"):
            return "clusterLabels: {}\n"
        if path == "charts/aurora-comet/values.yaml":
            return "replicas: 1\n"
        return "{}\n"


def _row(
    chart: str,
    *,
    hub_path: str | None,
    cluster_path: str | None,
    application_set: str = "aurora-components",
    feature_label: str = "baseline",
    placement: str | None = "aurora-workers",
) -> dict[str, object]:
    return {
        "chart": chart,
        "application_set": application_set,
        "placement": placement,
        "feature_label": feature_label,
        "hub_values_file": hub_path is not None,
        "cluster_values_file": cluster_path is not None,
        "unmet_required_values": [],
    }


def _overrides(cluster: str) -> tuple[dict[str, object], ...]:
    source = f"values/aurora-hub/{cluster}/aurora-comet.yaml"
    return ({
        "chart": "aurora-comet",
        "manifest": "applicationsets/templates/managed/aurora-components.yaml",
        "files": [source],
        "overrides": [{
            "key": "replicas",
            "status": "changed",
            "default": 1,
            "value": 3,
            "source": source,
        }],
        "restated": 0,
    },)


def _inventory() -> ChartInventory:
    hub_chart_path = "values/aurora-hub/aurora-sentinel.yaml"
    hub_local_path = "values/aurora-hub/local-cluster/aurora-sentinel.yaml"
    hub = ChartCluster(
        name="aurora-hub",
        kind="hub",
        environment="aurora",
        rows=(
            _row(
                "aurora-sentinel",
                hub_path=hub_chart_path,
                cluster_path=hub_local_path,
                application_set="hub-components",
                feature_label="hub",
                placement=None,
            ),
            _row(
                "aurora-inert",
                hub_path=None,
                cluster_path=None,
                application_set="hub-components",
                feature_label="hub",
                placement=None,
            ),
        ),
        value_file_paths={
            "aurora-sentinel": (hub_chart_path, hub_local_path),
            "aurora-inert": (None, None),
        },
    )
    workers = tuple(
        ChartCluster(
            name=cluster,
            kind="workload",
            environment="aurora",
            rows=(
                _row(
                    "aurora-comet",
                    hub_path="values/aurora-hub/aurora-comet.yaml",
                    cluster_path=f"values/aurora-hub/{cluster}/aurora-comet.yaml",
                ),
                _row("aurora-inert", hub_path=None, cluster_path=None),
            ),
            override_charts=_overrides(cluster),
            value_file_paths={
                "aurora-comet": (
                    "values/aurora-hub/aurora-comet.yaml",
                    f"values/aurora-hub/{cluster}/aurora-comet.yaml",
                ),
                "aurora-inert": (None, None),
            },
        )
        for cluster in ("aurora-worker-east", "aurora-worker-west")
    )
    reference = ChartReference(
        ref="main",
        sha=_SHA,
        footer="Example source.",
        hub_always=("aurora-sentinel",),
        hub_gated=(),
        hub_drop_ins=(),
        workload_creators=(),
        workload_baseline=("aurora-comet", "aurora-inert"),
        workload_features=(ChartList("aurora-workers", ("aurora-comet", "aurora-inert")),),
        charts=tuple(
            ChartEntry(name, f"{name} test chart", (), ValuesReference(present=False))
            for name in ("aurora-comet", "aurora-inert", "aurora-sentinel")
        ),
        undeployed_count=0,
        library_count=0,
    )
    return ChartInventory(
        "main",
        _SHA,
        (hub, *workers),
        reference=reference,
    )


def _heading_ids(page: str) -> list[str]:
    return [
        heading_id(match.group(1))
        for match in re.finditer(r"^#{2,4} +(.+?)\s*$", page, re.MULTILINE)
    ]


class ChartMarkdownNavigationTest(unittest.TestCase):
    def test_cluster_markdown_links_present_values_and_leaves_absent_files_plain(self) -> None:
        markdown = render_chart_inventory(_inventory(), view="cluster", format="markdown")
        hub_values = (
            f"https://github.com/{_REPOSITORY}/blob/{_SHA}/"
            "values/aurora-hub/aurora-sentinel.yaml"
        )
        local_values = (
            f"https://github.com/{_REPOSITORY}/blob/{_SHA}/"
            "values/aurora-hub/local-cluster/aurora-sentinel.yaml"
        )
        workload_hub_values = (
            f"https://github.com/{_REPOSITORY}/blob/{_SHA}/"
            "values/aurora-hub/aurora-comet.yaml"
        )
        worker_values = (
            f"https://github.com/{_REPOSITORY}/blob/{_SHA}/"
            "values/aurora-hub/aurora-worker-east/aurora-comet.yaml"
        )
        sentinel_chart = (
            f"https://github.com/{_REPOSITORY}/tree/{_SHA}/charts/aurora-sentinel"
        )
        inert_chart = (
            f"https://github.com/{_REPOSITORY}/tree/{_SHA}/charts/aurora-inert"
        )
        comet_chart = (
            f"https://github.com/{_REPOSITORY}/tree/{_SHA}/charts/aurora-comet"
        )
        self.assertIn(
            f"| [aurora-sentinel]({sentinel_chart}) | hub-components | - | hub | "
            f"[yes]({hub_values}) | [yes]({local_values}) | - |",
            markdown,
        )
        self.assertIn(
            f"| [aurora-inert]({inert_chart}) | hub-components | - | hub | no | no | - |",
            markdown,
        )
        self.assertIn(
            f"| [aurora-comet]({comet_chart}) | aurora-components | aurora-workers | "
            f"baseline | [yes]({workload_hub_values}) | [yes]({worker_values}) | - |",
            markdown,
        )
        self.assertNotIn("[no](", markdown)
        self._assert_path_links_pin_full_sha(markdown)

    def test_collectors_retain_exact_hub_and_workload_values_paths(self) -> None:
        hub_path = "values/aurora-hub/aurora-sentinel.yaml"
        local_path = "values/aurora-hub/local-cluster/aurora-sentinel.yaml"
        workload_hub_path = "values/aurora-hub/aurora-comet.yaml"
        workload_path = "values/aurora-hub/aurora-worker-east/aurora-comet.yaml"
        tree = {
            path: {"path": path}
            for path in (
                hub_path,
                local_path,
                workload_hub_path,
                workload_path,
                "charts/aurora-comet/values.yaml",
            )
        }

        hub_row = _collect_hub_row(
            tree, "aurora-hub", "aurora-sentinel", "hub-components", "hub"
        )
        self.assertTrue(hub_row["hub_values_file"])
        self.assertTrue(hub_row["cluster_values_file"])
        self.assertFalse(any(key.startswith("_") for key in hub_row))

        inventory = collect_chart_inventory(AuroraNavigationClient(), "aurora-hub")
        hub = next(cluster for cluster in inventory.clusters if cluster.kind == "hub")
        self.assertEqual(
            hub.value_file_paths["aurora-sentinel"], (hub_path, local_path)
        )
        workload = next(
            cluster for cluster in inventory.clusters if cluster.name == "aurora-worker-east"
        )
        self.assertEqual(len(workload.rows), 1)
        workload_row = workload.rows[0]
        self.assertTrue(workload_row["hub_values_file"])
        self.assertTrue(workload_row["cluster_values_file"])
        self.assertFalse(any(key.startswith("_") for key in workload_row))
        self.assertEqual(
            workload.value_file_paths["aurora-comet"],
            (workload_hub_path, workload_path),
        )
        public_inventory = json.loads(
            render_chart_inventory(inventory, view="cluster", format="json")
        )
        public_rows = public_inventory["clusters"][workload.name]["charts"]
        self.assertEqual(public_rows, [dict(row) for row in workload.rows])

    def test_page_links_chart_directories_override_sources_and_unique_cluster_targets(self) -> None:
        page = render_chart_page(_inventory())

        self.assertIn("[aurora-comet](#aurora-comet)", page)
        hub_source = "values/aurora-hub/aurora-comet.yaml"
        hub_url = f"https://github.com/{_REPOSITORY}/blob/{_SHA}/{hub_source}"
        self.assertIn(f"[yes]({hub_url})", page)
        for cluster in ("aurora-worker-east", "aurora-worker-west"):
            source = f"values/aurora-hub/{cluster}/aurora-comet.yaml"
            source_url = f"https://github.com/{_REPOSITORY}/blob/{_SHA}/{source}"
            self.assertIn(f"[`{source}`]({source_url})", page)
            self.assertIn(f"[yes]({source_url})", page)
            self.assertIn(f"#### aurora-comet overrides on {cluster}", page)
            self.assertIn(
                f"#### aurora-comet overrides on {cluster}\n\n"
                "| Key | Status | Default | Value | Set in |",
                page,
            )

        targets = re.findall(r"\[overrides\]\(#([^)]+)\)", page)
        self.assertEqual(len(targets), 2)
        self.assertEqual(len(set(targets)), 2)
        ids = _heading_ids(page)
        all_targets = re.findall(r"\]\(#([^)\s]+)\)", page)
        self.assertTrue(all_targets)
        for target in all_targets:
            self.assertEqual(ids.count(target), 1, target)
        self._assert_path_links_pin_full_sha(page)

    def test_standalone_overrides_markdown_links_each_set_in_source(self) -> None:
        markdown = render_chart_inventory(_inventory(), view="overrides", format="markdown")
        for cluster in ("aurora-worker-east", "aurora-worker-west"):
            source = f"values/aurora-hub/{cluster}/aurora-comet.yaml"
            url = f"https://github.com/{_REPOSITORY}/blob/{_SHA}/{source}"
            self.assertIn(f"[`{source}`]({url})", markdown)
        self._assert_path_links_pin_full_sha(markdown)

    def _assert_path_links_pin_full_sha(self, markdown: str) -> None:
        refs = re.findall(
            rf"https://github\.com/{re.escape(_REPOSITORY)}/(?:tree|blob)/([^/)]+)/",
            markdown,
        )
        self.assertTrue(refs)
        self.assertEqual(set(refs), {_SHA})
        self.assertEqual(len(_SHA), 40)

    def test_value_file_paths_metadata_does_not_change_text_or_json_views(self) -> None:
        inventory = _inventory()
        without_paths = replace(
            inventory,
            clusters=tuple(
                replace(cluster, value_file_paths={})
                for cluster in inventory.clusters
            ),
        )
        for view in ("summary", "cluster", "reference", "overrides"):
            for output_format in ("text", "json"):
                with self.subTest(view=view, format=output_format):
                    self.assertEqual(
                        render_chart_inventory(inventory, view=view, format=output_format),
                        render_chart_inventory(without_paths, view=view, format=output_format),
                    )


if __name__ == "__main__":
    unittest.main()
