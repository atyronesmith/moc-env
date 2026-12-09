"""Multi-workload identity regressions for PR annotations and boot-image severity.

Per-workload checks share their id and display label across clusters, so any
lookup that matches on (id, label) alone can attach one workload's evidence to
another workload's check. These tests pin the (id, cluster) identity for both
known cases: open-PR candidate matching and the boot-image severity downgrade.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from moc_env.checks import StatusChecker
from moc_env.model import Environment

from fakes import MultiWorkloadFakeGitHubClient

WORKLOAD0_VALUES = "hosted-clusters/oac-dev-infra/oac-dev-workload0/values.yaml"
WORKLOAD1_VALUES = "hosted-clusters/oac-dev-infra/oac-dev-workload1/values.yaml"


def _values_text(workload: str, api_ip: str) -> str:
    return f"""
clusterName: {workload}
services:
  APIServer:
    ipAddress: {api_ip}
    externalIpAddress: 10.20.29.10
ingress:
  poolAddress: 10.20.28.10
  externalIpAddress: 10.20.29.11
dns:
  records:
    - hostname: api.{workload}.int.massopen.cloud
oauth:
  mocsso:
    enabled: true
nodePools:
  - name: compute
    replicas: 1
    agentLabelSelector:
      cluster: {workload}
      resource_class: fc430
"""


class MultiWorkloadPrClient(MultiWorkloadFakeGitHubClient):
    """Two workloads with failing API addresses; open PR #9 fixes only workload0.

    At ``main`` both workloads declare an API address outside the hub machine
    network (10.20.26.0/23). At the pull head workload0's address is fixed;
    workload1's stays invalid.
    """

    def get_tree(self, repository, ref="main"):
        tree = super().get_tree(repository, ref)
        if repository == "CCI-MOC/oac-apps":
            for path in (WORKLOAD0_VALUES, WORKLOAD1_VALUES):
                tree[path] = {"path": path}
        return tree

    def get_file(self, repository, path, ref="main"):
        if repository == "CCI-MOC/oac-apps" and path in {
            WORKLOAD0_VALUES, WORKLOAD1_VALUES,
        }:
            workload = path.split("/")[2]
            if path == WORKLOAD0_VALUES and self.ref_for(repository) == "pull/9/head":
                return _values_text(workload, "10.20.26.10")
            return _values_text(workload, "192.168.7.7")
        return super().get_file(repository, path, ref)

    def pulls(self, repository, state="all"):
        if repository == "CCI-MOC/oac-apps":
            yield {
                "number": 9,
                "state": "open",
                "title": "Fix workload0 API address",
                "body": "https://github.com/CCI-MOC/MOC-issues/issues/666",
                "head": {"ref": "fix-workload0-api", "sha": None},
            }

    def pr_files(self, repository, number):
        if repository == "CCI-MOC/oac-apps" and number == 9:
            yield {
                "filename": WORKLOAD0_VALUES,
                "patch": "+    ipAddress: 10.20.26.10",
            }


class MultiWorkloadBootImageClient(MultiWorkloadFakeGitHubClient):
    """Both workloads boot the generic discovery.iso; only workload1 has values.

    workload0 has no hosted-cluster values file, so no later-stage evidence can
    downgrade its generic boot image; workload1 has one, so its own downgrade
    must still apply.
    """

    def get_tree(self, repository, ref="main"):
        tree = super().get_tree(repository, ref)
        if repository == "CCI-MOC/oac-apps":
            tree[WORKLOAD1_VALUES] = {"path": WORKLOAD1_VALUES}
        return tree

    def get_file(self, repository, path, ref="main"):
        if repository == "CCI-MOC/oac-infra" and path == "infra/inventory/00hosts.yaml":
            return """
all:
  children:
    oac_dev_clusters:
      children:
        oac_dev_infra:
          vars:
            cluster: oac-dev-infra
          children:
            controller:
              hosts:
                control-0:
                  node_name: MOC-R4PAC10U31-S1A
                  mac_addr: 00:11:22:33:44:55
                  resource_class: bu-ist-demo-control
        oac_dev_workload0:
          vars:
            cluster: oac-dev-workload0
          children:
            compute:
              vars:
                boot_image_url: http://10.2.0.82/boot/discovery.iso
              hosts:
                compute-0:
                  node_name: MOC-R4PAC10U31-S1B
                  mac_addr: 00:11:22:33:44:56
                  resource_class: fc430
        oac_dev_workload1:
          vars:
            cluster: oac-dev-workload1
          children:
            compute:
              vars:
                boot_image_url: http://10.2.0.82/boot/discovery.iso
              hosts:
                compute-1:
                  node_name: MOC-R4PAC10U31-S1C
                  mac_addr: 00:11:22:33:44:57
                  resource_class: fc430
        dizzy_infra:
          vars:
            cluster: dizzy-infra
          children:
            controller:
              hosts:
                control-0:
                  node_name: MOC-R4PAC10U31-S1D
                  mac_addr: 00:11:22:33:44:58
                  resource_class: fc430
"""
        if repository == "CCI-MOC/oac-apps" and path == WORKLOAD1_VALUES:
            return _values_text("oac-dev-workload1", "10.20.26.12")
        return super().get_file(repository, path, ref)


class MultiWorkloadIdentityTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        environment = patch.dict(os.environ, {"MOC_ENV_CACHE_DIR": temporary.name})
        environment.start()
        self.addCleanup(environment.stop)

    def test_pr_annotation_stays_on_the_workload_the_pr_fixes(self) -> None:
        report = StatusChecker(MultiWorkloadPrClient()).run(
            Environment("oac-dev", 666)
        ).to_dict()
        by_cluster = {
            check["cluster"]: check
            for check in report["checks"]
            if check["id"] == "workload.api_address_network"
        }
        self.assertEqual(set(by_cluster), {"oac-dev-workload0", "oac-dev-workload1"})

        fixed = by_cluster["oac-dev-workload0"]
        self.assertEqual(fixed["state"], "value_mismatch")
        self.assertEqual(
            fixed["evidence"]["pr_evaluations"],
            ["fixed by open PR oac-apps#9"],
        )

        # workload1's check passes the candidacy gate because the PR touches a
        # values file listed in every per-workload check's candidate inputs,
        # but the PR does not fix workload1. Its annotation must not quote
        # workload0's replayed result.
        other = by_cluster["oac-dev-workload1"]
        self.assertEqual(other["state"], "value_mismatch")
        self.assertNotIn("pr_evaluations", other["evidence"])

    def test_boot_image_severity_downgrade_uses_own_workload_evidence(self) -> None:
        report = StatusChecker(
            MultiWorkloadBootImageClient(), include_prs=False
        ).run(Environment("oac-dev", 666)).to_dict()
        checks = {
            (check["id"], check["cluster"]): check for check in report["checks"]
        }

        values0 = checks[("workload.hosted_cluster_values", "oac-dev-workload0")]
        values1 = checks[("workload.hosted_cluster_values", "oac-dev-workload1")]
        self.assertEqual(values0["state"], "missing")
        self.assertEqual(values1["state"], "declared_in_main")

        boot0 = checks[("workload.boot_image", "oac-dev-workload0")]
        self.assertEqual(boot0["state"], "partial")
        # workload1's declared values file is later-stage evidence for
        # workload1 only; workload0's generic boot image stays blocking.
        self.assertEqual(boot0["severity"], "blocking")

        boot1 = checks[("workload.boot_image", "oac-dev-workload1")]
        self.assertEqual(boot1["state"], "partial")
        # workload1's own values file still downgrades its own check.
        self.assertEqual(boot1["severity"], "advisory")


if __name__ == "__main__":
    unittest.main()
