"""Structured summary extras keep complete chart names in every renderer."""

from __future__ import annotations

import json
import unittest

from moc_env.charts import ChartCluster, ChartInventory, render_chart_inventory


def differing_inventory(*, disjoint: bool = False) -> ChartInventory:
    names = ("common-chart", "alpha-chart", "beta-chart")
    clusters = []
    for cluster, extra in (("alpha-worker", names[1]), ("beta-worker", names[2])):
        charts = (extra,) if disjoint else (names[0], extra)
        clusters.append(ChartCluster(
            name=cluster, kind="workload", environment="example",
            rows=tuple({
                "chart": chart, "application_set": "extra-set",
                "placement": "all-managed-clusters",
            } for chart in charts),
        ))
    return ChartInventory(
        "main", "abcdef0", tuple(clusters),
        gated_application_sets=("extra-set",),
    )


class SummaryExtrasTest(unittest.TestCase):
    def test_json_keeps_chart_lists_and_optional_structured_extras(self) -> None:
        document = json.loads(render_chart_inventory(differing_inventory(), format="json"))
        rows = document["tables"]["workload_features"]["rows"]
        self.assertTrue(all(isinstance(row[1], list) for row in rows))
        self.assertEqual(rows, [
            ["baseline", []],
            ["extra-set", ["common-chart"], {"extras": {
                "alpha-worker": ["alpha-chart"], "beta-worker": ["beta-chart"],
            }}],
        ])

    def test_text_and_markdown_keep_the_existing_wording(self) -> None:
        for disjoint, expected in (
            (False, "common-chart; also on alpha-worker: alpha-chart; also on beta-worker: beta-chart"),
            (True, "also on alpha-worker: alpha-chart; also on beta-worker: beta-chart"),
        ):
            for fmt in ("text", "markdown"):
                with self.subTest(disjoint=disjoint, format=fmt):
                    output = render_chart_inventory(differing_inventory(disjoint=disjoint), format=fmt)
                    self.assertIn(expected, " ".join(output.split()) if fmt == "text" else output)

    def test_original_short_chart_wording_is_verbatim_in_both_formats(self) -> None:
        for chart_sets, expected in (
            ((("c",), ("c", "d")), "c; also on beta-worker: d"),
            ((("c", "d"), ("c", "e")), "c; also on beta-worker: d; also on gamma-worker: e"),
            ((("a",), ("b",)), "also on alpha-worker: a; also on beta-worker: b"),
        ):
            cluster_names = (
                ("beta-worker", "gamma-worker") if "gamma-worker" in expected
                else ("alpha-worker", "beta-worker")
            )
            inventory = ChartInventory("main", "abcdef0", tuple(
                ChartCluster(name, "workload", "example", tuple({
                    "chart": chart, "application_set": "extra-set",
                    "placement": "all-managed-clusters",
                } for chart in charts))
                for name, charts in zip(cluster_names, chart_sets)
            ), gated_application_sets=("extra-set",))
            for fmt in ("text", "markdown"):
                with self.subTest(expected=expected, format=fmt):
                    self.assertIn(expected, render_chart_inventory(inventory, format=fmt))


if __name__ == "__main__":
    unittest.main()
