"""Offline chart role tables with invented aurora-* clusters and charts."""

from __future__ import annotations

import json
import unittest

import yaml

from moc_env import chart_reference
from moc_env.charts import _summary_tables, collect_chart_inventory, render_chart_inventory
from moc_env.github import GitHubClient

from test_charts_summary import managed_template

HUB = "aurora-infra"
INFRASTRUCTURE = "aurora-workload0"
GUEST = "aurora-guest0"
GUEST_PATH = f"hosted-clusters/{HUB}/{GUEST}/values.yaml"


class InfrastructureChartClient(GitHubClient):
    def __init__(self):
        super().__init__()
        self.reads = []
        self.files = {
            "applicationsets/templates/managed/aurora-baseline.yaml": managed_template(("aurora-chart",)),
            f"values/{HUB}/local-cluster/acm-placements.yaml": "placements: []\n",
            f"hosted-clusters/{HUB}/{INFRASTRUCTURE}/values.yaml": yaml.safe_dump({
                "platform": {"type": "Agent"}, "clusterLabels": {},
            }),
            GUEST_PATH: yaml.safe_dump({
                "platform": {
                    "type": "KubeVirt",
                    "kubevirt": {"infraKubeConfigSecretName": f"{INFRASTRUCTURE}-kubeconfig"},
                },
                "clusterLabels": {},
            }),
        }

    def get_tree(self, repository, ref="main"):
        return {path: {} for path in self.files}

    def get_file(self, repository, path, ref="main"):
        self.reads.append(path)
        return self.files[path]

    def resolve_commit(self, repository, ref="main"):
        self.record_source(repository, self.ref_for(repository), "a" * 40)
        return "a" * 40

    def get_json(self, path_or_url):
        raise AssertionError(f"Unexpected HTTP request: {path_or_url}")


class ChartInfrastructureClustersTest(unittest.TestCase):
    def setUp(self):
        self.client = InfrastructureChartClient()

    def inventory(self, **options):
        return collect_chart_inventory(self.client, deployment_patterns=("aurora-*",), **options)

    def test_agent_workload_is_also_an_infrastructure_role_in_all_formats(self):
        inventory = self.inventory()
        tables = _summary_tables(inventory)
        names = [table.name for table in tables]
        self.assertEqual(names[names.index("Hub add-ons") + 1], "Infrastructure clusters")
        table = next(table for table in tables if table.name == "Infrastructure clusters")
        self.assertEqual(table.columns, ("Infrastructure cluster", "Hub", "Runs VMs for"))
        self.assertEqual(table.rows, ((INFRASTRUCTURE, HUB, (GUEST,)),))
        self.assertEqual(
            next(cluster.kind for cluster in inventory.clusters if cluster.name == INFRASTRUCTURE),
            "workload",
        )
        for format in ("text", "markdown"):
            with self.subTest(format=format):
                output = render_chart_inventory(inventory, format=format)
                section = output.split("Infrastructure clusters", 1)[1].split("Charts not deployed", 1)[0]
                self.assertIn(INFRASTRUCTURE, section)
                self.assertIn(HUB, section)
                self.assertIn(GUEST, section)
        document = json.loads(render_chart_inventory(inventory, format="json"))
        self.assertEqual(document["tables"]["infrastructure_clusters"]["rows"], [
            [INFRASTRUCTURE, HUB, [GUEST]],
        ])

    def test_no_kubevirt_workloads_omit_the_table_and_json_key(self):
        values = yaml.safe_load(self.client.files[GUEST_PATH])
        values["platform"]["type"] = "Agent"
        self.client.files[GUEST_PATH] = yaml.safe_dump(values)
        inventory = self.inventory()
        self.assertEqual(inventory.infrastructure_clusters, ())
        for format in ("text", "markdown"):
            self.assertNotIn("Infrastructure clusters", render_chart_inventory(inventory, format=format))
        document = json.loads(render_chart_inventory(inventory, format="json"))
        self.assertNotIn("infrastructure_clusters", document["tables"])

    def test_hidden_guest_is_not_read_or_shown_until_all_clusters(self):
        hidden = self.inventory(test_clusters=(GUEST,))
        self.assertNotIn(GUEST_PATH, self.client.reads)
        self.assertEqual(hidden.infrastructure_clusters, ())
        self.assertNotIn("Infrastructure clusters", render_chart_inventory(hidden))
        shown = self.inventory(test_clusters=(GUEST,), all_clusters=True)
        self.assertIn(GUEST_PATH, self.client.reads)
        self.assertEqual(shown.infrastructure_clusters, ((INFRASTRUCTURE, HUB, (GUEST,)),))

    def test_several_guests_share_one_row_and_are_comma_separated(self):
        second = "aurora-guest1"
        self.client.files[f"hosted-clusters/{HUB}/{second}/values.yaml"] = self.client.files[GUEST_PATH]
        inventory = self.inventory()
        self.assertEqual(inventory.infrastructure_clusters, ((INFRASTRUCTURE, HUB, (GUEST, second)),))
        for format in ("text", "markdown"):
            self.assertIn(f"{GUEST}, {second}", render_chart_inventory(inventory, format=format))

    def test_hidden_guests_are_excluded_from_a_shared_infrastructure_row(self):
        second = "aurora-guest1"
        self.client.files[f"hosted-clusters/{HUB}/{second}/values.yaml"] = self.client.files[GUEST_PATH]
        inventory = self.inventory(test_clusters=(second,))
        self.assertEqual(inventory.infrastructure_clusters, ((INFRASTRUCTURE, HUB, (GUEST,)),))

    def test_lowercase_kubevirt_type_still_produces_a_role_row(self):
        values = yaml.safe_load(self.client.files[GUEST_PATH])
        values["platform"]["type"] = "kubevirt"
        self.client.files[GUEST_PATH] = yaml.safe_dump(values)
        self.assertEqual(self.inventory().infrastructure_clusters, ((INFRASTRUCTURE, HUB, (GUEST,)),))

    def test_unusable_infrastructure_secrets_do_not_invent_rows(self):
        for secret in (None, "", "-kubeconfig", INFRASTRUCTURE, 7):
            with self.subTest(secret=secret):
                values = yaml.safe_load(self.client.files[GUEST_PATH])
                values["platform"]["kubevirt"]["infraKubeConfigSecretName"] = secret
                self.client.files[GUEST_PATH] = yaml.safe_dump(values)
                self.assertEqual(self.inventory().infrastructure_clusters, ())

    def test_reference_explains_infrastructure_as_a_workload_role_once(self):
        reference = chart_reference.ChartReference(
            ref="main", sha="a" * 40, footer="Aurora source.", hub_always=(), hub_gated=(),
            hub_drop_ins=(), workload_creators=(), workload_baseline=(), workload_features=(),
            charts=(), undeployed_count=0, library_count=0,
        )
        sentence = (
            "An infrastructure cluster is a workload cluster that also runs the worker "
            "VMs of KubeVirt hosted clusters; it is a role, not a third kind of cluster."
        )
        for render in (chart_reference.render_text, chart_reference.render_markdown):
            self.assertEqual(render(reference).count(sentence), 1)
