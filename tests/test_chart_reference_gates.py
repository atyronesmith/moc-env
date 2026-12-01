"""Reference and page usage distinguish gated generators from baseline."""

from __future__ import annotations

import hashlib
import json
import unittest
from dataclasses import replace

from moc_env import chart_reference
from moc_env.chart_page import _page_chart_entries, render_chart_page
from moc_env.charts import collect_chart_inventory

from test_charts_summary import SummaryClient, managed_template


MARKER = "flags/{{ $hub }}/enabled.yaml"
CLUSTER_GATE = "values/{{ $hub }}/{{`{{name}}`}}/accelerator.yaml"


class GatedReferenceClient(SummaryClient):
    FILES = {
        **SummaryClient.FILES,
        "applicationsets/templates/managed/extra-set.yaml": (
            managed_template(("c",), MARKER)
            + managed_template(("d",), MARKER).replace(
                "all-managed-clusters", "feat-x"
            ).split("    generators:\n", 1)[1]
        ),
        "applicationsets/templates/managed/accelerator-set.yaml": (
            managed_template(("e",), MARKER)
            + '                - git:\n                    files:\n'
            f'                        - path: "{CLUSTER_GATE}"\n'
        ),
        **{
            f"values/{hub}-infra/local-cluster/acm-placements.yaml": (
                'placements:\n    - name: feat-x\n      matchLabels:\n'
                '        example.test/feature-x: "true"\n'
            )
            for hub in ("alpha", "beta")
        },
        **{f"charts/{name}/Chart.yaml": f"description: Chart {name}\n" for name in "abcde"},
    }


class UngatedReferenceClient(SummaryClient):
    FILES = {
        **SummaryClient.FILES,
        "applicationsets/templates/managed/extra-set.yaml": managed_template(("c", "d")),
        **{f"charts/{name}/Chart.yaml": f"description: Chart {name}\n" for name in "abcd"},
    }


class ReferenceGatesTest(unittest.TestCase):
    def inventory(self):
        return collect_chart_inventory(GatedReferenceClient(), include_reference=True)

    def test_gated_generators_have_separate_conditions_and_usage(self) -> None:
        inventory = self.inventory()
        reference = inventory.reference
        self.assertIsNotNone(reference)
        self.assertEqual(reference.workload_baseline, ("a", "b"))
        self.assertEqual(reference.workload_features[0].name, "x")
        self.assertEqual(reference.workload_features[0].charts, ())
        self.assertEqual(reference.workload_gated, (
            chart_reference.ChartList(
                "accelerator-set", ("e",),
                "marker flags/<hub>/enabled.yaml; requires values/<hub>/<cluster>/accelerator.yaml",
            ),
            chart_reference.ChartList("extra-set", ("c",), "marker flags/<hub>/enabled.yaml"),
            chart_reference.ChartList("extra-set", ("d",), "marker flags/<hub>/enabled.yaml; requires feature x"),
        ))
        by_name = {entry.name: entry for entry in reference.charts}
        for name, application_set in (("c", "extra-set"), ("d", "extra-set"), ("e", "accelerator-set")):
            self.assertEqual(by_name[name].used_by, (
                f"Workload cluster: {chart_reference.WORKLOAD_GATED_HEADING} ({application_set})",
            ))
        self.assertEqual(by_name["a"].used_by, ("Workload cluster: Baseline",))

    def test_reference_section_is_between_baseline_and_optional_features(self) -> None:
        reference = self.inventory().reference
        markdown = chart_reference.render_markdown(reference)
        section = markdown.split(f"### {chart_reference.WORKLOAD_GATED_HEADING}\n", 1)[1].split("### Optional features", 1)[0]
        self.assertEqual([line for line in section.splitlines() if line.startswith("- ")], [
            "- accelerator-set -> [e](#e) (marker `flags/<hub>/enabled.yaml`; requires `values/<hub>/<cluster>/accelerator.yaml`)",
            "- extra-set -> [c](#c) (marker `flags/<hub>/enabled.yaml`)",
            "- extra-set -> [d](#d) (marker `flags/<hub>/enabled.yaml`; requires feature x)",
        ])
        self.assertLess(markdown.index("### Baseline"), markdown.index(f"### {chart_reference.WORKLOAD_GATED_HEADING}"))
        text = chart_reference.render_text(reference)
        self.assertIn("extra-set -> d (marker flags/<hub>/enabled.yaml; requires feature x)", text)
        gated = json.loads(chart_reference.render_json(reference))["workload"]["gated"]
        self.assertEqual([item["charts"] for item in gated], [["e"], ["c"], ["d"]])

    def test_page_labels_gated_charts_by_application_set(self) -> None:
        inventory = self.inventory()
        entries = {entry.name: entry for entry in _page_chart_entries(inventory, inventory.reference)}
        page = render_chart_page(inventory)
        for name, application_set in (("c", "extra-set"), ("d", "extra-set"), ("e", "accelerator-set")):
            self.assertEqual(len(entries[name].used_by), 1)
            self.assertTrue(entries[name].used_by[0].startswith(f"Workload feature: {application_set}"))
            self.assertNotIn("baseline", entries[name].used_by[0])
            section = page.split(f"### {name}\n", 1)[1].split("### ", 1)[0]
            self.assertIn(f"Used by: Workload feature: {application_set}", section)

    def test_ungated_feature_installation_keeps_its_usage_label(self) -> None:
        class OverlapClient(GatedReferenceClient):
            FILES = {
                **GatedReferenceClient.FILES,
                "applicationsets/templates/managed/feature-set.yaml": managed_template(("e",)).replace(
                    "all-managed-clusters", "feat-x"
                ),
            }

        inventory = collect_chart_inventory(OverlapClient(), include_reference=True)
        reference = inventory.reference
        self.assertEqual(reference.workload_features[0].charts, ("e",))
        entry = next(item for item in reference.charts if item.name == "e")
        self.assertIn("Workload cluster: Feature: x", entry.used_by)
        self.assertNotIn("Workload cluster: Baseline", entry.used_by)

    def test_cluster_only_gate_is_not_baseline(self) -> None:
        class ClusterOnlyClient(GatedReferenceClient):
            FILES = {
                **GatedReferenceClient.FILES,
                "applicationsets/templates/managed/accelerator-set.yaml": managed_template(("e",), CLUSTER_GATE),
            }

        reference = collect_chart_inventory(ClusterOnlyClient(), include_reference=True).reference
        self.assertEqual(reference.workload_baseline, ("a", "b"))
        self.assertEqual(reference.workload_gated[0].detail, "requires values/<hub>/<cluster>/accelerator.yaml")

    def test_no_gated_entries_add_no_reference_section_or_json_key(self) -> None:
        reference = self.inventory().reference
        reference = replace(reference, workload_gated=())
        self.assertNotIn(f"### {chart_reference.WORKLOAD_GATED_HEADING}\n", chart_reference.render_markdown(reference))
        self.assertNotIn("gated", json.loads(chart_reference.render_json(reference))["workload"])

    def test_ungated_reference_output_is_byte_identical_to_d503c41(self) -> None:
        reference = collect_chart_inventory(UngatedReferenceClient(), include_reference=True).reference
        # Baseline from d503c41 plus only the infrastructure-role sentence.
        expected = {
            "text": "d6a6070ed8ddd9ef009df5c05f5dc0a43a0bd94f3e21048d7a41142a1c758a82",
            "markdown": "d8ad939cab13502e855099950381264f5a0b6e46354c6b485db6294acfe5982e",
            "json": "131da829e81510846b5b31e2836c4cf1fde91a0532bfa7dd7cf98b694ce3f7af",
        }
        for fmt, digest in expected.items():
            with self.subTest(format=fmt):
                output = chart_reference.render_chart_reference(reference, format=fmt)
                self.assertEqual(hashlib.sha256(output.encode()).hexdigest(), digest)


if __name__ == "__main__":
    unittest.main()
