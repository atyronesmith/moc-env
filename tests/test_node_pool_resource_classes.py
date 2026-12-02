"""Offline classification and rendering acceptance tests for node-pool hosts."""

from __future__ import annotations

from types import SimpleNamespace
import unittest

import yaml

from moc_env.cross_repo import _workload_value_checks
from moc_env.model import Environment, StatusReport
from moc_env.observed import parse_hardware_resource_classes
from moc_env.phases import annotate_and_sort_checks
from moc_env.report import _action_evidence, _node_pool_unknown_lines, _rendered_field_rows
from moc_env.report import render_markdown, render_text


WORKLOAD = "aurora-workload0"
REQUIRED = "forge-accelerator"
ENVIRONMENT = Environment(name="aurora", workload_clusters=(WORKLOAD,))


class RepositoryInputs:
    def resolve_commit(self, repository, ref="main"):
        return "a" * 40

    def get_file(self, repository, path, ref="main"):
        return "vlans: []\n"

    def get_tree(self, repository, ref="main"):
        return {}


def host(name="aurora-node-1", **fields):
    return {"node_name": name, "cluster": WORKLOAD, "bm_management": "openstack", **fields}


def pool(name="accelerators", replicas=1, required=REQUIRED):
    return {
        "name": name,
        "replicas": replicas,
        "agentLabelSelector": {
            "massopen.cloud/cluster": WORKLOAD,
            "openstack/resource-class": required,
        },
    }


def capacity_check(hosts, documented=None, pools=None):
    path = f"hosted-clusters/aurora-infra/{WORKLOAD}/values.yaml"
    hardware_table = "| Node Name | Resource Class |\n|---|---|\n" + "".join(
        f"| {name} | {value} |\n" for name, value in (documented or {}).items()
    )
    infra = SimpleNamespace(
        clusters={WORKLOAD: SimpleNamespace(hosts=SimpleNamespace(value=hosts))},
        hardware_resource_classes=SimpleNamespace(
            value=parse_hardware_resource_classes(hardware_table)
        ),
    )
    apps = SimpleNamespace(
        paths=SimpleNamespace(value=[path]),
        files={path: yaml.safe_dump({"nodePools": pools if pools is not None else [pool()]})},
    )
    checks = _workload_value_checks(
        RepositoryInputs(), ENVIRONMENT, infra, apps,
        {"machine_network": "192.0.2.0/24"},
        {"baseDomain": "aurora.example.test", "hcpExternalDomain": "aurora.example.test"},
        None,
    )
    return next(check for check in checks if check.id == "workload.node_pool_hosts")


def rendered_report(check):
    annotate_and_sort_checks([check])
    report = StatusReport(
        environment=ENVIRONMENT, checks=[check], overall_state=check.state,
    ).to_dict()
    return render_text(report), render_text(report, details=True), render_markdown(report)


class NodePoolResourceClassTest(unittest.TestCase):
    def test_two_pools_name_unlabelled_bmc_hosts_once_per_check(self):
        names = [f"aurora-bmc-{index}" for index in range(3)]
        check = capacity_check(
            [host(name, bm_management="bmc") for name in names],
            pools=[
                pool(name="aurora-compute", required="aurora-compute"),
                pool(name="aurora-accelerators", required="aurora-accelerator"),
            ],
        )
        self.assertEqual((check.state, check.severity), ("value_mismatch", "blocking"))
        self.assertEqual(check.reason.count("will not label them"), 1)
        for name in names:
            self.assertEqual(check.reason.count(name), 1)
        data = check.to_dict()
        self.assertEqual(data["evidence"]["unlabelled_hosts"], names)
        self.assertEqual(data["evidence"]["unclassified_hosts"], [])
        action = _action_evidence(data, {})
        self.assertEqual(action.count("will not label them"), 1)
        self.assertTrue(all(action.count(name) == 1 for name in names))
        rows = _rendered_field_rows(data)
        self.assertTrue(all("will not label" not in row[2] for row in rows))
        self.assertTrue(all("confirmed matching hosts" in row[2] for row in rows))

    def test_two_unknown_pools_share_one_explanation_and_host_list(self):
        names = ["aurora-node-1", "aurora-node-2"]
        pools = [
            pool(name="aurora-compute", required="aurora-compute-class"),
            pool(name="aurora-accelerators", required="aurora-accelerator-class"),
        ]
        check = capacity_check([host(name) for name in names], pools=pools)
        self.assertEqual((check.state, check.severity), ("unknown", "advisory"))
        self.assertEqual(check.reason.count("not recorded in the repositories"), 1)
        for item in pools:
            self.assertIn(item["name"], check.reason)
            self.assertIn(item["agentLabelSelector"]["openstack/resource-class"], check.reason)
        data = check.to_dict()
        self.assertEqual(data["evidence"]["unlabelled_hosts"], [])
        self.assertEqual(data["evidence"]["unclassified_hosts"], names)
        lines = _node_pool_unknown_lines([data])
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0].count("not recorded in the repositories"), 1)
        self.assertEqual(_action_evidence(data, {}).count("not recorded in the repositories"), 1)
        self.assertTrue(all(
            "not recorded in the repositories" not in row[2]
            for row in _rendered_field_rows(data)
        ))
        for output in rendered_report(check):
            self.assertIn("not recorded in the repositories", output)

    def test_unknown_summary_line_count_does_not_grow_with_pool_count(self):
        counts = []
        for pool_count in (1, 3):
            check = capacity_check(
                [host()],
                pools=[
                    pool(name=f"aurora-pool-{index}", required=f"aurora-class-{index}")
                    for index in range(pool_count)
                ],
            )
            output = rendered_report(check)[0]
            counts.append(sum(line.startswith("UNKNOWN: Pool") for line in output.splitlines()))
        self.assertGreater(counts[0], 0)
        self.assertEqual(counts[0], counts[1])

    def test_two_pools_keep_singular_unlabelled_host_wording(self):
        check = capacity_check(
            [host("aurora-bmc-1", bm_management="bmc")],
            pools=[pool(name=f"aurora-pool-{index}") for index in range(2)],
        )
        self.assertEqual(check.reason.count(
            "aurora-bmc-1: no resource_class in the inventory, so "
            "update-agents.yaml will not label it; see workload.agent_labels_inputs."
        ), 1)

    def test_mixed_pools_keep_verdicts_and_shared_evidence_separate(self):
        check = capacity_check(
            [host("aurora-bmc-1", bm_management="bmc"), host("aurora-openstack-1")],
            pools=[pool(name="aurora-unknown"), pool(name="aurora-short", replicas=3)],
        )
        self.assertEqual((check.state, check.severity), ("value_mismatch", "blocking"))
        self.assertEqual([item["state"] for item in check.actual], ["unknown", "value_mismatch"])
        self.assertEqual(check.reason.count("aurora-bmc-1"), 1)
        self.assertEqual(check.reason.count("not recorded in the repositories"), 1)
        action = _action_evidence(check.to_dict(), {})
        self.assertIn("aurora-unknown", action)
        self.assertIn("aurora-short", action)
        self.assertEqual(action.count("aurora-bmc-1"), 1)
        self.assertEqual(action.count("not recorded in the repositories"), 1)

    def test_passing_pools_name_unclassified_candidates_once(self):
        check = capacity_check(
            [host(resource_class=REQUIRED), host("aurora-unclassified-1")],
            pools=[pool(name=f"aurora-pool-{index}") for index in range(2)],
        )
        self.assertEqual((check.state, check.severity), ("declared_in_main", "info"))
        self.assertEqual(check.reason.count("aurora-unclassified-1"), 1)
        self.assertEqual(check.evidence["unclassified_hosts"], ["aurora-unclassified-1"])
        self.assertTrue(all(
            "aurora-unclassified-1" not in " ".join(item.get("notes", []))
            for item in check.actual
        ))

    def test_single_malformed_unknown_pool_keeps_action_reason(self):
        invalid = pool(name="aurora-invalid", required="aurora-class")
        invalid["agentLabelSelector"]["aurora-invalid-selector"] = 7
        check = capacity_check([host()], pools=[invalid])
        self.assertEqual((check.state, check.severity), ("value_mismatch", "blocking"))
        self.assertIn("Malformed nodePools configuration", check.reason)
        self.assertEqual(_action_evidence(check.to_dict(), {}), check.reason)

    def assert_unknown_output(self, check, unclassified):
        self.assertEqual(check.state, "unknown")
        self.assertNotEqual(check.severity, "blocking")
        self.assertEqual(check.actual[0]["unclassified_hosts"], unclassified)
        for output in rendered_report(check):
            with self.subTest(output=output[:30]):
                compact = " ".join(output.split())
                self.assertIn("UNKNOWN", compact)
                self.assertIn("0 blocking gaps", compact)
                self.assertIn("accelerators", compact)
                self.assertIn(REQUIRED, compact)
                self.assertIn("CCI-MOC/oac-infra", compact)
                self.assertIn("infra/inventory/00hosts.yaml", compact)
                self.assertIn("docs/hardware-and-network-configuration.md", compact)
                self.assertIn("no resource_class", compact.lower())
                self.assertIn("no documented class", compact.lower())
                self.assertIn(f"{unclassified} hosts matched the cluster selector", compact)
                self.assertIn("held in OpenStack", compact)
                self.assertIn("not recorded in the repositories", compact)
                lines = output.splitlines()
                for index, line in enumerate(lines):
                    if "UNKNOWN" not in line or line.startswith("- UNKNOWN:"):
                        continue
                    # Summary, phase and detailed UNKNOWN markers must each
                    # carry the explanation on that line or directly below it.
                    adjacent = " ".join(lines[index:index + 4])
                    self.assertIn("accelerators", adjacent)
                    self.assertIn(REQUIRED, adjacent)

    def test_inventory_equal_matches_on_inventory_basis(self):
        check = capacity_check([host(resource_class=REQUIRED)])
        self.assertEqual(check.state, "declared_in_main")
        self.assertEqual(check.actual[0]["matching_hosts"], 1)
        self.assertEqual(check.actual[0]["basis"], "inventory")
        self.assertIn("1 (basis: inventory)", rendered_report(check)[1])

    def test_inventory_mismatch_cannot_be_overridden_by_documentation(self):
        for inventory_class in ("other-accelerator", "accelerator"):
            with self.subTest(inventory_class=inventory_class):
                check = capacity_check(
                    [host(resource_class=inventory_class)],
                    {"aurora-node-1": "accelerator"},
                )
                self.assertEqual(check.state, "value_mismatch")
                self.assertEqual(check.actual[0]["matching_hosts"], 0)
                self.assertEqual(check.actual[0]["basis"], "inventory")

    def test_documented_exact_or_hyphen_suffix_matches(self):
        for documented in (REQUIRED, "accelerator"):
            with self.subTest(documented=documented):
                check = capacity_check([host()], {"aurora-node-1": documented})
                self.assertEqual(check.state, "declared_in_main")
                self.assertEqual(check.actual[0]["matching_hosts"], 1)
                self.assertEqual(check.actual[0]["basis"], "documented class")
                self.assertIn("1 (basis: documented class)", rendered_report(check)[1])

    def test_documented_substrings_or_nonfinal_tokens_do_not_match(self):
        for required in ("forgeaccelerator", "forge-accelerator-extra", "forge-accelerators"):
            with self.subTest(required=required):
                check = capacity_check(
                    [host()], {"aurora-node-1": "accelerator"},
                    [pool(required=required)],
                )
                self.assertEqual(check.state, "value_mismatch")
                self.assertEqual(check.severity, "blocking")
                self.assertEqual(check.actual[0]["matching_hosts"], 0)

    def test_missing_both_classes_is_unknown_in_all_renderers(self):
        check = capacity_check([host(), host("aurora-node-2")])
        self.assertIsNone(check.actual[0]["matching_hosts"])
        self.assert_unknown_output(check, 2)
        self.assertIn("matching count undetermined", rendered_report(check)[1])

    def test_partial_classification_reports_known_count_and_unknown_remainder(self):
        check = capacity_check(
            [host(resource_class=REQUIRED), host("aurora-node-2")],
            pools=[pool(replicas=2)],
        )
        self.assert_unknown_output(check, 1)
        self.assertEqual(check.actual[0]["matching_hosts"], 1)
        self.assertEqual(check.actual[0]["classified_hosts"], 1)
        self.assertEqual(check.actual[0]["basis"], "inventory")
        for output in rendered_report(check):
            self.assertIn("1 confirmed matching hosts", output)

    def test_enough_confirmed_matches_pass_with_unclassified_candidates_noted(self):
        check = capacity_check([host(resource_class=REQUIRED), host("aurora-node-2")])
        self.assertEqual(check.state, "declared_in_main")
        for output in rendered_report(check)[1:]:
            compact = " ".join(output.split())
            self.assertIn("Note: 1 unclassified hosts (aurora-node-2)", compact)
            self.assertNotIn("UNKNOWN", output)

    def test_two_confirmed_one_unclassified_for_five_is_blocking(self):
        check = capacity_check(
            [host(f"aurora-node-{i}", resource_class=REQUIRED) for i in range(2)]
            + [host("aurora-node-unclassified")],
            pools=[pool(replicas=5)],
        )
        self.assertEqual(check.state, "value_mismatch")
        self.assertEqual(check.severity, "blocking")
        self.assertIn("2 confirmed matching hosts; 1 unclassified host.", check.reason)
        self.assertIn("short even if every unclassified host matched", check.reason)
        for output in rendered_report(check):
            self.assertIn("2 confirmed matching hosts; 1 unclassified host.", " ".join(output.split()))
            self.assertNotIn("UNKNOWN", output)

    def test_four_confirmed_one_unclassified_for_five_is_unknown(self):
        check = capacity_check(
            [host(f"aurora-node-{i}", resource_class=REQUIRED) for i in range(4)]
            + [host("aurora-node-unclassified")],
            pools=[pool(replicas=5)],
        )
        self.assert_unknown_output(check, 1)
        self.assertEqual(check.actual[0]["matching_hosts"], 4)

    def test_determined_pools_report_zero_when_all_candidates_are_unclassified(self):
        for replicas, state in ((0, "declared_in_main"), (2, "value_mismatch")):
            with self.subTest(replicas=replicas):
                check = capacity_check([host()], pools=[pool(replicas=replicas)])
                self.assertEqual(check.state, state)
                self.assertEqual(check.actual[0]["matching_hosts"], 0)
                self.assertEqual(check.actual[0]["unclassified_hosts"], 1)
                self.assertNotIn("matching count undetermined", rendered_report(check)[1])

    def test_non_openstack_missing_inventory_class_does_not_use_documentation(self):
        for management in ("bmc", "redfish", None):
            with self.subTest(management=management):
                candidate = host(bm_management=management)
                if management is None:
                    candidate.pop("bm_management")
                check = capacity_check([candidate], {"aurora-node-1": "accelerator"})
                self.assertEqual(check.state, "value_mismatch")
                self.assertEqual(check.severity, "blocking")
                self.assertEqual(check.actual[0]["matching_hosts"], 0)
                self.assertEqual(check.actual[0]["unclassified_hosts"], 0)
                self.assertIn("workload.agent_labels_inputs", check.reason)
                self.assertNotIn("OpenStack", check.reason)
                self.assertNotIn("OpenStack", check.next_action)
                for output in rendered_report(check)[1:]:
                    compact = " ".join(output.split())
                    self.assertIn("aurora-node-1: no resource_class in the inventory", compact)
                    self.assertIn("update-agents.yaml will not label it", compact)
                    self.assertIn("workload.agent_labels_inputs", output)
                    self.assertNotIn("OpenStack", output)
                    self.assertNotIn("UNKNOWN", output)

    def test_four_classified_matching_hosts_for_five_is_blocking_on_either_basis(self):
        for basis in ("inventory", "documented class"):
            with self.subTest(basis=basis):
                hosts = [
                    host(f"aurora-node-{i}", **({"resource_class": REQUIRED} if basis == "inventory" else {}))
                    for i in range(4)
                ]
                documented = {item["node_name"]: "accelerator" for item in hosts}
                check = capacity_check(hosts, documented, [pool(replicas=5)])
                self.assertEqual(check.state, "value_mismatch")
                self.assertEqual(check.severity, "blocking")
                self.assertEqual(check.actual[0]["matching_hosts"], 4)
                self.assertEqual(check.actual[0]["basis"], basis)
                self.assertEqual(check.actual[0]["unclassified_hosts"], 0)

    def test_unknown_host_in_other_cluster_is_not_a_candidate(self):
        check = capacity_check([
            host(resource_class=REQUIRED), host("aurora-node-2", cluster="other-aurora-workload0"),
        ])
        self.assertEqual(check.state, "declared_in_main")
        self.assertEqual(check.actual[0]["unclassified_hosts"], 0)

    def test_mixed_bases_are_recorded(self):
        check = capacity_check(
            [host(resource_class=REQUIRED), host("aurora-node-2")],
            {"aurora-node-2": "accelerator"}, [pool(replicas=2)],
        )
        self.assertEqual(check.state, "declared_in_main")
        self.assertEqual(check.actual[0]["matching_hosts"], 2)
        self.assertEqual(check.actual[0]["basis"], "documented class, inventory")

    def test_basis_describes_matches_not_other_classified_hosts(self):
        check = capacity_check(
            [host(resource_class="other-class"), host("aurora-node-2")],
            {"aurora-node-2": "accelerator"},
        )
        self.assertEqual(check.state, "declared_in_main")
        self.assertEqual(check.actual[0]["matching_hosts"], 1)
        self.assertEqual(check.actual[0]["basis"], "documented class")
