"""Offline ancestor-variable regressions with invented aurora-* inventory."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yaml

from moc_env.checks import StatusChecker
from moc_env.github import GitHubClient, GitHubError
from moc_env.model import Environment
from moc_env.observed import (
    INVENTORY_PATH,
    find_cluster_group,
    find_cluster_hosts,
    flatten_host,
    read_infra_observation,
)
from moc_env.repositories import (
    MOC_KEYCLOAK_REPOSITORY,
    OAC_APPS_REPOSITORY,
    OAC_INFRA_REPOSITORY,
)
from moc_env.verify_live import verify_live

ENVIRONMENT = "aurora-lab"
HUB = f"{ENVIRONMENT}-infra"
WORKLOAD = f"{ENVIRONMENT}-workload0"
SIBLING = f"{ENVIRONMENT}-workload1"


def inventory():
    return {
        "all": {
            "vars": {"bm_management": "openstack", "location": "aurora-root"},
            "children": {
                "aurora-hub": {
                    "vars": {"cluster": HUB},
                    "hosts": {"aurora-controller-0": {}},
                },
                "aurora-parent": {
                    "vars": {"rack": "aurora-rack", "location": "aurora-parent"},
                    "children": {
                        "aurora-workload": {
                            "vars": {"cluster": WORKLOAD},
                            "children": {
                                "aurora-compute": {
                                    "hosts": {
                                        "aurora-compute-0": {},
                                        "aurora-compute-1": {},
                                    },
                                },
                            },
                        },
                    },
                },
                "aurora-sibling": {
                    "vars": {"cluster": SIBLING, "bm_management": "bmc"},
                    "hosts": {"aurora-bmc-0": {}},
                },
            },
        },
    }


class AuroraInventoryClient(GitHubClient):
    """Serve only synthetic in-memory repository files, never HTTP."""

    def __init__(self, document):
        super().__init__()
        self.rate_limit_remaining = 5000
        self.files = {
            MOC_KEYCLOAK_REPOSITORY: {"main.tf": ""},
            OAC_INFRA_REPOSITORY: {
                INVENTORY_PATH: yaml.safe_dump(document),
                "infra/update-agents.yaml": "{}\n",
            },
            OAC_APPS_REPOSITORY: {
                f"hosted-clusters/{HUB}/{WORKLOAD}/values.yaml": yaml.safe_dump({
                    "platform": {"type": "Agent"},
                    "nodePools": [{
                        "name": "aurora-compute",
                        "replicas": 2,
                        "agentLabelSelector": {
                            "massopen.cloud/cluster": WORKLOAD,
                            "resource_class": "aurora-compute",
                        },
                    }],
                }),
            },
        }

    def resolve_commit(self, repository, ref="main"):
        self.record_source(repository, self.ref_for(repository), "1" * 40)
        return "1" * 40

    def get_tree(self, repository, ref="main"):
        self.resolve_commit(repository)
        return {path: {} for path in self.files.get(repository, {})}

    def get_file(self, repository, path, ref="main"):
        self.resolve_commit(repository)
        try:
            return self.files[repository][path]
        except KeyError:
            raise GitHubError(f"Synthetic file unavailable: {repository}/{path}") from None

    def get_json(self, path_or_url):
        raise AssertionError(f"Unexpected HTTP request: {path_or_url}")


class InventoryInheritanceTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        cache = patch.dict(os.environ, {"MOC_ENV_CACHE_DIR": temporary.name})
        cache.start()
        self.addCleanup(cache.stop)
        self.document = inventory()
        self.parent = self.document["all"]["children"]["aurora-parent"]
        self.group = self.parent["children"]["aurora-workload"]
        self.compute = self.group["children"]["aurora-compute"]
        self.environment = Environment(ENVIRONMENT, workload_clusters=(WORKLOAD, SIBLING))

    def observe(self):
        return read_infra_observation(AuroraInventoryClient(self.document), self.environment)

    def test_all_vars_reach_every_host_in_the_cluster(self):
        observation = self.observe()
        for cluster, count in ((HUB, 1), (WORKLOAD, 2)):
            with self.subTest(cluster=cluster):
                hosts = observation.clusters[cluster].hosts.value
                self.assertEqual(len(hosts), count)
                self.assertTrue(all(host["bm_management"] == "openstack" for host in hosts))

    def test_sibling_cluster_keeps_its_nearer_management_override(self):
        observation = self.observe()
        hosts = observation.clusters[SIBLING].hosts.value
        self.assertEqual([host["bm_management"] for host in hosts], ["bmc"])
        self.assertTrue(all(
            host["bm_management"] == "openstack"
            for host in observation.clusters[WORKLOAD].hosts.value
        ))

    def test_intermediate_parent_vars_reach_hosts_and_override_root(self):
        hosts = self.observe().clusters[WORKLOAD].hosts.value
        self.assertEqual([host["rack"] for host in hosts], ["aurora-rack"] * 2)
        self.assertEqual([host["location"] for host in hosts], ["aurora-parent"] * 2)
        self.group["vars"]["location"] = "aurora-cluster"
        self.compute["vars"] = {"location": "aurora-compute"}
        hosts = self.observe().clusters[WORKLOAD].hosts.value
        self.assertEqual([host["location"] for host in hosts], ["aurora-compute"] * 2)

    def test_host_values_override_every_group(self):
        self.parent["vars"]["bm_management"] = "bmc"
        self.group["vars"]["bm_management"] = "ipmi"
        self.compute["vars"] = {"bm_management": "openstack"}
        self.compute["hosts"]["aurora-compute-0"] = {"bm_management": "redfish"}
        hosts = self.observe().clusters[WORKLOAD].hosts.value
        self.assertEqual(
            {host["name"]: host["bm_management"] for host in hosts},
            {"aurora-compute-0": "redfish", "aurora-compute-1": "openstack"},
        )

    def test_direct_flatten_host_behavior_is_unchanged(self):
        group = find_cluster_group(self.document, WORKLOAD)
        self.assertIs(group, self.group)
        hosts = flatten_host(group)
        self.assertEqual(len(hosts), 2)
        self.assertTrue(all("bm_management" not in host for host in hosts))
        inherited = {"bm_management": "bmc"}
        hosts = flatten_host(group, inherited)
        self.assertTrue(all(host["bm_management"] == "bmc" for host in hosts))
        self.assertEqual(inherited, {"bm_management": "bmc"})

    def test_absent_and_empty_cluster_groups_remain_distinct(self):
        self.assertIsNone(find_cluster_hosts(self.document, "aurora-absent"))
        self.group["children"] = {}
        self.assertEqual(find_cluster_hosts(self.document, WORKLOAD), [])
        observation = self.observe().clusters[WORKLOAD]
        self.assertTrue(observation.group_found.value)
        self.assertEqual(observation.hosts.value, ())

    def test_status_uses_inherited_openstack_management_without_loosening_checks(self):
        report = StatusChecker(
            AuroraInventoryClient(self.document), include_prs=False
        ).run_workload(self.environment, workload=WORKLOAD)
        checks = {check.id: check for check in report.checks}
        labels = checks["workload.agent_labels_inputs"]
        self.assertEqual(labels.state, "declared_in_main")
        self.assertEqual(labels.severity, "info")
        self.assertIn("All hosts use bm_management openstack", labels.reason)
        capacity = checks["workload.node_pool_hosts"]
        self.assertEqual(capacity.state, "unknown")
        self.assertNotEqual(capacity.state, "value_mismatch")
        self.assertIn("no documented class", capacity.reason)

    def test_verify_live_nodes_use_ancestor_vars_and_host_overrides(self):
        self.parent["vars"]["node_name"] = "aurora-node-0"
        self.compute["hosts"]["aurora-compute-1"]["node_name"] = "aurora-node-1"
        nodes = [{"metadata": {"name": f"aurora-node-{index}"}} for index in range(2)]
        snapshot = SimpleNamespace(
            manifest={"workload": WORKLOAD},
            read=lambda key: (nodes if key == "nodes" else [], ""),
        )
        charts = SimpleNamespace(clusters=[SimpleNamespace(error="", rows=[])], sha="1" * 40)
        with (
            patch("moc_env.verify_live.Snapshot", return_value=snapshot),
            patch("moc_env.verify_live.collect_chart_inventory", return_value=charts),
        ):
            report = verify_live(
                AuroraInventoryClient(self.document), ENVIRONMENT, WORKLOAD, Path("aurora-snapshot")
            )
        rows = report["sections"]["Nodes"]
        self.assertEqual(rows[0]["declared"], 2)
        self.assertEqual(rows[0]["live"], 2)
        self.assertTrue(all(row["verdict"] == "match" for row in rows))
        self.assertEqual(
            {row["name"] for row in rows[1:]},
            {"aurora-node-0 (aurora-compute-0)", "aurora-node-1 (aurora-compute-1)"},
        )
