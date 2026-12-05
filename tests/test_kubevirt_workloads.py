"""Offline hosted-workload regressions using invented clusters and hosts."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yaml

from moc_env import cli
from moc_env.checks import StatusChecker, list_environments
from moc_env.github import GitHubClient, GitHubError, RateLimitError
from moc_env.model import Environment
from moc_env.observed import (
    BARE_METAL_WORKLOAD_CHECKS,
    INVENTORY_PATH,
    SourceValue,
    discover_workload_clusters,
    is_kubevirt_hosted,
    read_apps_observation,
    read_infra_observation,
)
from moc_env.registry import EnvironmentRegistry
from moc_env.report import render_environment_list_text, render_markdown, render_text
from moc_env.report_fields import failing_field_rows
from moc_env.repositories import EVERPURE_REPOSITORY, OAC_APPS_REPOSITORY, OAC_INFRA_REPOSITORY

ENVIRONMENT = "nebula"
HUB = "nebula-infra"
INFRASTRUCTURE = "nebula-workload0"
GUEST = "paper-kite"
CHECK_ID = "workload.kubevirt_infrastructure_cluster"
GUEST_PATH = f"hosted-clusters/{HUB}/{GUEST}/values.yaml"
INFRASTRUCTURE_PATH = f"hosted-clusters/{HUB}/{INFRASTRUCTURE}/values.yaml"
HCP_PATH = f"values/{HUB}/local-cluster/hcp-config.yaml"
COMPONENT_PATH = f"values/{HUB}/{INFRASTRUCTURE}/hypervisor-cluster.yaml"
FIXED_TIME = datetime(2026, 1, 2, tzinfo=timezone.utc)


class OfflineKubeVirtClient(GitHubClient):
    """All repository calls are served from in-memory, synthetic YAML."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.rate_limit_remaining = 5000
        self.files = {
            OAC_INFRA_REPOSITORY: {
                INVENTORY_PATH: yaml.safe_dump(
                    {
                        "all": {
                            "children": {
                                "hub": {
                                    "vars": {"cluster": HUB},
                                    "hosts": {
                                        "orbit-controller": {
                                            "boot_image_url": f"https://boot.example.test/{HUB}.iso",
                                        }
                                    },
                                },
                                "compute": {
                                    "vars": {"cluster": INFRASTRUCTURE},
                                    "hosts": {
                                        "orbit-compute": {
                                            "mac_addr": "02:00:00:00:00:01",
                                            "resource_class": "orbit-compute",
                                            "boot_image_url": f"https://boot.example.test/{HUB}-agent.iso",
                                        }
                                    },
                                },
                            }
                        }
                    }
                ),
                "hub-images/inventory.yml": yaml.safe_dump(
                    {
                        "all": {"children": {HUB: {}}},
                    }
                ),
                f"hub-images/group_vars/{HUB}/vars.yml": yaml.safe_dump(
                    {
                        "cluster_domain_name": ENVIRONMENT,
                        "base_domain": "example.test",
                        "machine_network": "192.0.2.0/24",
                        "api_ip": "192.0.2.2",
                        "ingress_ip": "192.0.2.3",
                        "dns_ip": "192.0.2.4",
                    }
                ),
                "infra/update-agents.yaml": "{}\n",
            },
            OAC_APPS_REPOSITORY: {
                GUEST_PATH: yaml.safe_dump(
                    {
                        "clusterName": GUEST,
                        "platform": {
                            "type": "KubeVirt",
                            "kubevirt": {
                                "infraKubeConfigSecretName": f"{INFRASTRUCTURE}-kubeconfig",
                            },
                        },
                        "nodePools": [{"name": "guest-pool", "replicas": 2}],
                    }
                ),
                INFRASTRUCTURE_PATH: yaml.safe_dump(
                    {
                        "clusterName": INFRASTRUCTURE,
                        "platform": {"type": "Agent"},
                        "nodePools": [{"name": "compute", "replicas": 1}],
                    }
                ),
                f"hosted-clusters/{HUB}/values.yaml": "baseDomain: example.test\n",
                HCP_PATH: yaml.safe_dump({"hypervisorClusters": [{"name": INFRASTRUCTURE}]}),
                COMPONENT_PATH: yaml.safe_dump({"hostedClusters": [GUEST]}),
            },
        }

    def resolve_commit(self, repository: str, ref: str = "main") -> str:
        self.record_source(repository, self.ref_for(repository), "1" * 40)
        return "1" * 40

    def get_tree(self, repository: str, ref: str = "main"):
        self.resolve_commit(repository)
        return {path: {"path": path} for path in self.files.get(repository, {})}

    def get_file(self, repository: str, path: str, ref: str = "main") -> str:
        self.resolve_commit(repository)
        try:
            return self.files[repository][path]
        except KeyError:
            raise GitHubError(f"GitHub file unavailable (404): {repository}/{path}") from None

    def get_json(self, path_or_url: str):
        raise AssertionError(f"Unexpected HTTP request: {path_or_url}")

    def pulls(self, repository: str, state: str = "all"):
        return iter(())


def registry(*test_clusters: str) -> EnvironmentRegistry:
    return EnvironmentRegistry.from_document(
        {
            "defaults": {
                "required_local_cluster_components": [],
                "optional_local_cluster_components": [],
            },
            "environments": {},
            "cluster_scope": {
                "deployment_hub_patterns": ["nebula*"],
                "test_clusters": list(test_clusters),
            },
        }
    )


def report_for(client=None, *, workload=None, test_clusters=()):
    client = client or OfflineKubeVirtClient()
    checker = StatusChecker(
        client, include_prs=False, registry=registry(*test_clusters), clock=lambda: FIXED_TIME
    )
    if workload:
        return checker.run_workload(
            Environment(ENVIRONMENT, workload_clusters=(workload,)),
            workload=workload,
        )
    return checker.run(Environment(ENVIRONMENT))


class KubeVirtWorkloadTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        environment = patch.dict(os.environ, {"MOC_ENV_CACHE_DIR": directory.name})
        environment.start()
        self.addCleanup(environment.stop)

    def check(self, report):
        return next(
            check for check in report.checks if check.id == CHECK_ID and check.cluster == GUEST
        )

    def update_guest(self, client, **platform):
        files = client.files[OAC_APPS_REPOSITORY]
        values = yaml.safe_load(files[GUEST_PATH])
        values["platform"].update(platform)
        files[GUEST_PATH] = yaml.safe_dump(values)

    def test_inventory_then_apps_only_guest_and_infrastructure_checks(self):
        client = OfflineKubeVirtClient()
        observation = read_infra_observation(client, Environment(ENVIRONMENT))
        self.assertEqual(observation.discovered_workload_clusters, (INFRASTRUCTURE, GUEST))
        rows = list_environments(client)
        self.assertEqual(
            [row["cluster"] for row in rows if row["type"] == "workload"], [INFRASTRUCTURE, GUEST]
        )
        report = report_for(client)
        self.assertEqual(report.environment.workload_clusters, (INFRASTRUCTURE, GUEST))
        guest_ids = {check.id for check in report.checks if check.cluster == GUEST}
        self.assertTrue(BARE_METAL_WORKLOAD_CHECKS.isdisjoint(guest_ids))
        infrastructure_ids = {
            check.id for check in report.checks if check.cluster == INFRASTRUCTURE
        }
        self.assertTrue(BARE_METAL_WORKLOAD_CHECKS <= infrastructure_ids)
        self.assertNotIn(CHECK_ID, infrastructure_ids)
        check = self.check(report)
        self.assertEqual(check.state, "declared_in_main")
        self.assertEqual(check.severity, "info")
        self.assertEqual(check.stage, "Hardware and inventory")
        self.assertEqual(check.scope, "workload")
        self.assertEqual(check.reason, f"{GUEST} runs its VMs on {INFRASTRUCTURE}.")

    def test_kubevirt_without_ingress_pool_has_no_ingress_network_check(self):
        for vlans_available in (False, True):
            with self.subTest(vlans_available=vlans_available):
                client = OfflineKubeVirtClient()
                if vlans_available:
                    client.files["CCI-MOC/ansible-switches"] = {
                        "group_vars/all/vlans.yaml": "vlans: []\n",
                    }
                values = yaml.safe_load(client.files[OAC_APPS_REPOSITORY][GUEST_PATH])
                self.assertNotIn("poolAddress", values.get("ingress", {}))
                report = report_for(client, workload=GUEST)
                self.assertFalse(any(
                    check.id == "workload.ingress_address_network"
                    for check in report.checks
                ))

    def test_bare_metal_without_ingress_pool_is_still_blocking(self):
        client = OfflineKubeVirtClient()
        client.files["CCI-MOC/ansible-switches"] = {
            "group_vars/all/vlans.yaml": "vlans: []\n",
        }
        values = yaml.safe_load(client.files[OAC_APPS_REPOSITORY][INFRASTRUCTURE_PATH])
        self.assertNotIn("poolAddress", values.get("ingress", {}))
        report = report_for(client, workload=INFRASTRUCTURE)
        check = next(
            check for check in report.checks
            if check.id == "workload.ingress_address_network"
        )
        self.assertEqual(check.cluster, INFRASTRUCTURE)
        self.assertEqual(check.state, "missing")
        self.assertEqual(check.severity, "blocking")
        self.assertEqual(check.reason, "The ingress pool address is absent from ingress.poolAddress.")

    def test_kubevirt_without_realm_has_no_realm_check(self):
        for realms_available in (False, True):
            with self.subTest(realms_available=realms_available):
                client = OfflineKubeVirtClient()
                if realms_available:
                    client.files[EVERPURE_REPOSITORY] = {
                        "ansible/group_vars/all/realms.yaml": "realms: []\n",
                    }
                report = report_for(client, workload=GUEST)
                self.assertFalse(any(
                    check.id == "workload.pure_storage_realm"
                    for check in report.checks
                ))

    def test_bare_metal_without_realm_is_still_blocking(self):
        client = OfflineKubeVirtClient()
        client.files[EVERPURE_REPOSITORY] = {
            "ansible/group_vars/all/realms.yaml": "realms: []\n",
        }
        report = report_for(client, workload=INFRASTRUCTURE)
        check = next(
            check for check in report.checks
            if check.id == "workload.pure_storage_realm"
        )
        self.assertEqual(check.cluster, INFRASTRUCTURE)
        self.assertEqual(check.state, "missing")
        self.assertEqual(check.severity, "blocking")
        self.assertEqual(check.reason, f"No Pure storage realm named {INFRASTRUCTURE} was found.")

    def test_lowercase_type_and_name_without_environment_prefix(self):
        client = OfflineKubeVirtClient()
        self.update_guest(client, type="kubevirt")
        self.assertFalse(GUEST.startswith(f"{ENVIRONMENT}-"))
        self.assertIn(GUEST, discover_workload_clusters(client, Environment(ENVIRONMENT)))
        apps = read_apps_observation(client, Environment(ENVIRONMENT), include_pull_requests=False)
        self.assertEqual(apps.workload_platform_types[GUEST_PATH].value, "kubevirt")
        self.assertEqual(apps.workload_platform_types[GUEST_PATH].path, GUEST_PATH)
        self.assertTrue(is_kubevirt_hosted(apps, HUB, GUEST))
        self.assertEqual(self.check(report_for(client)).state, "declared_in_main")

    def test_apps_only_bare_metal_is_not_discovered_and_guests_are_sorted_last(self):
        client = OfflineKubeVirtClient()
        files = client.files[OAC_APPS_REPOSITORY]
        for name, platform in (
            ("aardvark", "KubeVirt"),
            ("zephyr", "KubeVirt"),
            ("nebula-workload9", "Agent"),
        ):
            files[f"hosted-clusters/{HUB}/{name}/values.yaml"] = yaml.safe_dump(
                {"platform": {"type": platform}}
            )
        expected = (INFRASTRUCTURE, "aardvark", GUEST, "zephyr")
        self.assertEqual(discover_workload_clusters(client, Environment(ENVIRONMENT)), expected)
        self.assertEqual(
            discover_workload_clusters(
                client,
                Environment(ENVIRONMENT),
                ["nebula-workload8", INFRASTRUCTURE, INFRASTRUCTURE],
            ),
            ("nebula-workload8", INFRASTRUCTURE, "aardvark", GUEST, "zephyr"),
        )

    def test_each_infrastructure_requirement_fails_with_path_in_both_outputs(self):
        for failed in (1, 2, 3, 4):
            with self.subTest(requirement=failed):
                client = OfflineKubeVirtClient()
                files = client.files[OAC_APPS_REPOSITORY]
                if failed == 1:
                    self.update_guest(client, kubevirt={})
                    item, path = "infraKubeConfigSecretName", GUEST_PATH
                elif failed == 2:
                    files[HCP_PATH] = "hypervisorClusters: []\n"
                    item, path = "infrastructure cluster registration", HCP_PATH
                elif failed == 3:
                    files[COMPONENT_PATH] = "hostedClusters: []\n"
                    item, path = "guest registration", COMPONENT_PATH
                else:
                    del files[INFRASTRUCTURE_PATH]
                    item, path = "infrastructure cluster values", INFRASTRUCTURE_PATH
                report = report_for(client, workload=GUEST)
                check = self.check(report)
                self.assertEqual(check.state, "value_mismatch")
                self.assertEqual(check.severity, "blocking")
                self.assertTrue(check.next_action)
                if failed != 1:
                    self.assertEqual(len(check.missing), 1)
                    self.assertEqual(len(failing_field_rows(check.to_dict())), 1)
                for output in (
                    " ".join(render_text(report.to_dict()).split()),
                    render_markdown(report.to_dict()),
                ):
                    self.assertIn(item, output)
                    self.assertIn(path, output)
                    self.assertIn("infrastructure cluster", output)
                self.assertIn("\nNEXT\n", render_text(report.to_dict()))

    def test_secret_requires_nonempty_cluster_and_exact_suffix(self):
        for secret in (
            None,
            "",
            "-kubeconfig",
            "nebula-workload0",
            "nebula-workload0-KUBECONFIG",
            7,
        ):
            with self.subTest(secret=secret):
                client = OfflineKubeVirtClient()
                self.update_guest(client, kubevirt={"infraKubeConfigSecretName": secret})
                check = self.check(report_for(client, workload=GUEST))
                self.assertEqual(check.severity, "blocking")
                self.assertIn("infraKubeConfigSecretName", check.reason)
                self.assertIn(GUEST_PATH, check.reason)

    def test_absent_platform_observations_are_not_kubevirt(self):
        for observation in (
            None,
            SimpleNamespace(),
            SimpleNamespace(workload_platform_types=None),
            SimpleNamespace(
                workload_platform_types={
                    GUEST_PATH: SourceValue(None, OAC_APPS_REPOSITORY, GUEST_PATH)
                }
            ),
        ):
            with self.subTest(observation=observation):
                self.assertFalse(is_kubevirt_hosted(observation, HUB, GUEST))

    def test_bare_metal_without_inventory_is_still_blocking(self):
        client = OfflineKubeVirtClient()
        self.update_guest(client, type="Agent")
        self.assertNotIn(GUEST, discover_workload_clusters(client, Environment(ENVIRONMENT)))
        report = report_for(client, workload=GUEST)
        inventory = next(check for check in report.checks if check.id == "workload.inventory")
        self.assertEqual(inventory.cluster, GUEST)
        self.assertEqual(inventory.state, "partial")
        self.assertEqual(inventory.severity, "blocking")
        self.assertFalse(any(check.id == CHECK_ID for check in report.checks))

    def test_kubevirt_with_inventory_still_omits_bare_metal_checks(self):
        client = OfflineKubeVirtClient()
        files = client.files[OAC_INFRA_REPOSITORY]
        inventory = yaml.safe_load(files[INVENTORY_PATH])
        inventory["all"]["children"]["guest"] = {
            "vars": {"cluster": GUEST},
            "hosts": {"orbit-guest": {}},
        }
        files[INVENTORY_PATH] = yaml.safe_dump(inventory)
        report = report_for(client, workload=GUEST)
        self.assertTrue(BARE_METAL_WORKLOAD_CHECKS.isdisjoint(check.id for check in report.checks))

    def test_only_guest_has_no_agent_not_checked_or_rate_limited_placeholders(self):
        client = OfflineKubeVirtClient()
        report = report_for(client, workload=GUEST)
        self.assertEqual(report.to_dict()["not_checked"], [])
        for output in (render_text(report.to_dict()), render_markdown(report.to_dict())):
            phase_lines = [
                line
                for line in output.splitlines()
                if "Agent ISO boot" in line or "Agent visibility" in line
            ]
            self.assertEqual(len(phase_lines), 2)
            self.assertTrue(all("not applicable" in line for line in phase_lines))
        apps = read_apps_observation(client, Environment(ENVIRONMENT), include_pull_requests=False)
        checker = StatusChecker(client, include_prs=False, registry=registry())
        environment = Environment(ENVIRONMENT, workload_clusters=(INFRASTRUCTURE, GUEST))
        checks = checker._rate_limited_checks(environment, "workload", apps)
        self.assertTrue(
            BARE_METAL_WORKLOAD_CHECKS.isdisjoint(
                check.id for check in checks if check.cluster == GUEST
            )
        )
        self.assertTrue(
            BARE_METAL_WORKLOAD_CHECKS
            <= {check.id for check in checks if check.cluster == INFRASTRUCTURE}
        )
        self.assertEqual([check.cluster for check in checks if check.id == CHECK_ID], [GUEST])
        with patch(
            "moc_env.checks.cross_repository_checks", side_effect=RateLimitError("quota exhausted")
        ):
            limited = report_for(client, workload=GUEST)
        self.assertTrue(limited.rate_limited)
        self.assertEqual(limited.to_dict()["not_checked"], [])
        self.assertTrue(BARE_METAL_WORKLOAD_CHECKS.isdisjoint(check.id for check in limited.checks))

    def test_other_workload_verdicts_and_reasons_do_not_change_with_platform(self):
        kubevirt = report_for(workload=GUEST)
        client = OfflineKubeVirtClient()
        self.update_guest(client, type="Agent")
        bare_metal = report_for(client, workload=GUEST)

        def other_checks(report):
            return {
                check.id: (check.state, check.severity, check.reason)
                for check in report.checks
                if check.scope == "workload"
                and check.id not in BARE_METAL_WORKLOAD_CHECKS | {CHECK_ID}
            }

        self.assertTrue(other_checks(kubevirt))
        self.assertEqual(other_checks(kubevirt), other_checks(bare_metal))

    def run_cli(self, client, arguments, configuration=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(cli, "GitHubClient", return_value=client),
            patch.object(cli, "_resolve_github_token", return_value=None),
            patch.object(cli.EnvironmentRegistry, "load", return_value=configuration or registry()),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = cli.main(arguments, clock=lambda: FIXED_TIME)
        self.assertEqual(code, 0, stderr.getvalue())
        return stdout.getvalue()

    def test_test_cluster_default_exclusion_explicit_selection_and_list_note(self):
        client = OfflineKubeVirtClient()
        configuration = registry(GUEST)
        data = json.loads(
            self.run_cli(
                client, ["status", ENVIRONMENT, "--format", "json", "--no-prs"], configuration
            )
        )
        self.assertEqual(data["environment"]["workload_clusters"], [INFRASTRUCTURE])
        self.assertFalse(any(check["cluster"] == GUEST for check in data["checks"]))
        selected = json.loads(
            self.run_cli(
                client,
                [
                    "status-workload",
                    ENVIRONMENT,
                    "--workload",
                    GUEST,
                    "--format",
                    "json",
                    "--no-prs",
                ],
                configuration,
            )
        )
        self.assertEqual(selected["environment"]["workload_clusters"], [GUEST])
        self.assertTrue(any(check["id"] == CHECK_ID for check in selected["checks"]))
        self.assertEqual(
            report_for(client, test_clusters=(GUEST,)).environment.workload_clusters,
            (INFRASTRUCTURE,),
        )
        rows = list_environments(client, configuration)
        guest = next(row for row in rows if row["cluster"] == GUEST)
        self.assertEqual(guest["type"], "workload")
        self.assertIn("test cluster", guest["note"].lower())
        self.assertIn("Test cluster", render_environment_list_text(rows))
        self.assertIn("Test cluster", self.run_cli(client, ["list"], configuration))

    def test_export_accepts_apps_only_guest(self):
        output = self.run_cli(OfflineKubeVirtClient(), ["export-workload", ENVIRONMENT, GUEST])
        self.assertIn(GUEST, output)
        self.assertIn("WorkloadCluster", output)

    def test_success_is_rendered_in_text_and_markdown(self):
        report = report_for(workload=GUEST)
        check = self.check(report)
        report = replace(report, checks=[check], overall_state="DECLARED_IN_MAIN")
        for output in (
            render_text(report.to_dict()),
            render_markdown(report.to_dict()),
        ):
            self.assertIn(check.reason, " ".join(output.replace("`", "").split()))
        self.assertIn(
            "Workload KubeVirt infrastructure cluster", render_text(report.to_dict(), details=True)
        )
        self.assertIn("Workload KubeVirt infrastructure cluster", render_markdown(report.to_dict()))


if __name__ == "__main__":
    unittest.main()
