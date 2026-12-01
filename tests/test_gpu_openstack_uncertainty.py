"""GPU support must remain unknown when OpenStack owns unrecorded classes."""

from __future__ import annotations

import json
from types import SimpleNamespace
import unittest

import yaml

from moc_env.check_descriptions import CHECK_DESCRIPTIONS
from moc_env.cross_repo import _workload_value_checks
from moc_env.model import Environment, StatusReport
from moc_env.observed import HARDWARE_NETWORK_DOC_PATH, INVENTORY_PATH
from moc_env.phases import annotate_and_sort_checks
from moc_env.report import render_json, render_markdown, render_text


WORKLOAD = "aurora-lab-workload0"
ENVIRONMENT = Environment(name="aurora-lab", workload_clusters=(WORKLOAD,))
GPU_CHECK = "workload.gpu_without_hosts"
MISMATCH_REASON = (
    "clusterLabels.massopen.cloud/feature-gpu is true, "
    "but no GPU hosts were found in the inventory."
)


class AuroraRepositoryInputs:
    def resolve_commit(self, repository, ref="main"):
        return "a" * 40

    def get_file(self, repository, path, ref="main"):
        return "vlans: []\n"

    def get_tree(self, repository, ref="main"):
        return {}


def aurora_host(name="aurora-node-1", **fields):
    return {
        "name": name,
        "node_name": name,
        "cluster": WORKLOAD,
        "bm_management": "openstack",
        **fields,
    }


def workload_checks(hosts, *, documented=None, enabled=True, pools=None):
    path = f"hosted-clusters/{ENVIRONMENT.infra_cluster}/{WORKLOAD}/values.yaml"
    infra = SimpleNamespace(
        clusters={WORKLOAD: SimpleNamespace(hosts=SimpleNamespace(value=hosts))},
        hardware_resource_classes=SimpleNamespace(value=documented or {}),
    )
    values = {"clusterLabels": {"massopen.cloud/feature-gpu": enabled}}
    if pools is not None:
        values["nodePools"] = pools
    apps = SimpleNamespace(
        paths=SimpleNamespace(value=[path]),
        files={path: yaml.safe_dump(values)},
    )
    return _workload_value_checks(
        AuroraRepositoryInputs(), ENVIRONMENT, infra, apps,
        {"machine_network": "192.0.2.0/24"},
        {"baseDomain": "aurora-lab.example.test"}, None,
    )


def gpu_check(hosts, **kwargs):
    return next(check for check in workload_checks(hosts, **kwargs) if check.id == GPU_CHECK)


def report_for(checks):
    annotate_and_sort_checks(checks)
    return StatusReport(
        environment=ENVIRONMENT, checks=checks, overall_state="unknown",
    ).to_dict()


class GpuOpenStackUncertaintyTest(unittest.TestCase):
    def assert_unknown(self, check, names):
        self.assertEqual((check.state, check.severity), ("unknown", "advisory"))
        self.assertNotEqual(check.severity, "blocking")
        self.assertIn(f"{len(names)} OpenStack-managed", check.reason)
        self.assertIn(INVENTORY_PATH, check.reason)
        self.assertIn(HARDWARE_NETWORK_DOC_PATH, check.reason)
        self.assertIn("held in OpenStack", check.reason)
        self.assertIn("not recorded in the repositories", check.reason)
        self.assertEqual(check.next_action, "Verify the hosts' resource classes in OpenStack.")
        self.assertEqual(check.evidence["unclassified_hosts"], names)
        self.assertEqual(check.evidence["gpu_hosts"], [])
        self.assertEqual(check.actual["gpu_host_count"], 0)
        for name in names:
            self.assertNotIn(name, check.reason)

    def test_all_openstack_hosts_unclassified_without_node_pools(self):
        names = ["aurora-node-1", "aurora-node-2"]
        self.assert_unknown(gpu_check([aurora_host(name) for name in names]), names)

    def test_classified_bmc_hosts_keep_the_existing_advisory(self):
        check = gpu_check([
            aurora_host("aurora-node-1", bm_management="bmc", resource_class="aurora-compute"),
            aurora_host("aurora-node-2", bm_management="bmc", resource_class="aurora-storage"),
        ])
        self.assertEqual((check.state, check.severity), ("value_mismatch", "advisory"))
        self.assertEqual(check.reason, MISMATCH_REASON)
        self.assertEqual(check.evidence, {"gpu_hosts": []})
        self.assertEqual(
            check.next_action,
            "Disable feature-gpu or add GPU hosts to the workload inventory.",
        )

    def test_one_non_gpu_class_and_one_unclassified_openstack_host(self):
        self.assert_unknown(gpu_check([
            aurora_host("aurora-node-1", resource_class="aurora-compute"),
            aurora_host("aurora-node-2"),
        ]), ["aurora-node-2"])

    def test_recorded_non_gpu_classes_do_not_trigger_unknown(self):
        for recorded in ("inventory", "documentation"):
            with self.subTest(recorded=recorded):
                check = gpu_check(
                    [aurora_host(**(
                        {"resource_class": "aurora-compute"} if recorded == "inventory" else {}
                    ))],
                    documented=(
                        {"aurora-node-1": "aurora-compute"} if recorded == "documentation" else {}
                    ),
                )
                self.assertEqual((check.state, check.severity), ("value_mismatch", "advisory"))
                self.assertEqual(check.reason, MISMATCH_REASON)

    def test_bmc_unclassified_hosts_do_not_trigger_unknown(self):
        check = gpu_check([aurora_host(bm_management="bmc")])
        self.assertEqual((check.state, check.severity), ("value_mismatch", "advisory"))
        self.assertEqual(check.reason, MISMATCH_REASON)

    def test_no_hosts_keeps_the_existing_advisory(self):
        check = gpu_check([])
        self.assertEqual((check.state, check.severity), ("value_mismatch", "advisory"))
        self.assertEqual(check.reason, MISMATCH_REASON)

    def test_existing_gpu_signals_pass_despite_other_unclassified_hosts(self):
        for fields, documented in (
            ({"resource_class": "aurora-h100"}, {}),
            ({"resource_class": "aurora-a100"}, {}),
            ({"resource_class": "aurora-gpu"}, {}),
            ({"flavor": "aurora-gpu"}, {}),
            ({"gpu": True}, {}),
            ({}, {"aurora-node-1": "aurora-h100"}),
        ):
            for other in (
                aurora_host("aurora-node-2"),
                aurora_host("aurora-node-2", bm_management="bmc"),
            ):
                with self.subTest(fields=fields, documented=documented, other=other):
                    check = gpu_check([aurora_host(**fields), other], documented=documented)
                    self.assertEqual((check.state, check.severity), ("declared_in_main", "info"))
                    self.assertEqual(check.actual["gpu_host_count"], 1)
                    self.assertEqual(check.evidence["gpu_hosts"], ["aurora-node-1"])
                    self.assertIsNone(check.next_action)

    def test_feature_gpu_false_passes(self):
        for enabled in (False, "false"):
            with self.subTest(enabled=enabled):
                check = gpu_check([aurora_host()], enabled=enabled)
                self.assertEqual((check.state, check.severity), ("declared_in_main", "info"))
                self.assertIsNone(check.next_action)

    def test_host_and_group_names_are_not_gpu_evidence(self):
        check = gpu_check([aurora_host(
            "aurora-gpu-h100", groups=["aurora-gpu"], resource_class="aurora-compute",
        )])
        self.assertEqual(check.state, "value_mismatch")
        self.assertEqual(check.reason, MISMATCH_REASON)
        self.assert_unknown(
            gpu_check([aurora_host("aurora-gpu-h100", groups=["aurora-gpu"])]),
            ["aurora-gpu-h100"],
        )

    def test_unknown_evidence_falls_back_to_inventory_host_name(self):
        candidate = aurora_host()
        candidate.pop("node_name")
        self.assert_unknown(gpu_check([candidate]), ["aurora-node-1"])

    def test_unknown_reason_is_rendered_at_every_unknown_marker(self):
        check = gpu_check([aurora_host(), aurora_host("aurora-node-2")])
        report = report_for([check])
        self.assertEqual(json.loads(render_json(report))["checks"][0]["reason"], check.reason)
        for output in (render_text(report), render_text(report, details=True), render_markdown(report)):
            with self.subTest(output=output[:40]):
                self.assertIn("0 blocking gaps", output)
                self.assertIn("0 advisories", output)
                self.assertIn("Workload GPU feature support", output)
                self.assertNotIn("Disable feature-gpu or add GPU hosts", output)
                lines = output.splitlines()
                for index, line in enumerate(lines):
                    if "UNKNOWN" not in line or line.startswith("- UNKNOWN:"):
                        continue
                    # Detailed text wraps the reason over several lines.
                    paragraph = "\n".join(lines[index:]).split("\n\n", 1)[0]
                    self.assertIn(check.reason, " ".join(paragraph.split()))

    def test_node_pool_and_gpu_unknowns_both_have_reasons(self):
        checks = workload_checks([aurora_host()], pools=[{
            "name": "aurora-pool", "replicas": 1,
            "agentLabelSelector": {"openstack/resource-class": "aurora-compute"},
        }])
        report = report_for([
            check for check in checks if check.id in {GPU_CHECK, "workload.node_pool_hosts"}
        ])
        for output in (render_text(report), render_markdown(report)):
            self.assertIn(
                "UNKNOWN: Workload node-pool host capacity, Workload GPU feature support", output,
            )
            self.assertIn("UNKNOWN: Pool aurora-pool", output)
            self.assertIn("UNKNOWN: clusterLabels.massopen.cloud/feature-gpu is true", output)

    def test_description_covers_unknown_openstack_classes(self):
        description = CHECK_DESCRIPTIONS[GPU_CHECK].verifies
        for phrase in (
            "unknown", "OpenStack-managed", "inventory resource_class", "documented class",
            "held in OpenStack", "not recorded in the repositories",
        ):
            self.assertIn(phrase, description)
