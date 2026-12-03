"""Boot-image exemptions for host groups that intentionally carry no URL."""

from __future__ import annotations

import unittest

from moc_env.checks import StatusChecker, _boot_image_exempt_groups
from moc_env.model import Environment
from moc_env.observed import flatten_host
from moc_env.registry import DEFAULT_REGISTRY_PATH, EnvironmentRegistry, RegistryError

from fakes import FakeGitHubClient


def registry_document(**extra):
    document = {
        "defaults": {
            "required_local_cluster_components": ["acm.yaml"],
            "optional_local_cluster_components": [],
        },
    }
    document.update(extra)
    return document


class NoWorkloadBootImageClient(FakeGitHubClient):
    """The workload's compute group boots by hand, so it has no URL."""

    def get_file(self, repository: str, path: str, ref: str = "main") -> str:
        text = super().get_file(repository, path, ref)
        if repository == "CCI-MOC/oac-infra" and path == "infra/inventory/00hosts.yaml":
            return text.replace(
                """            compute:
              vars:
                boot_image_url: http://10.2.0.82/boot/discovery.iso
""",
                """            compute:
              vars: {}
""",
            )
        return text


class RegistryTest(unittest.TestCase):
    def test_exempt_groups_default_and_explicit(self) -> None:
        default = EnvironmentRegistry.load(DEFAULT_REGISTRY_PATH)
        self.assertIn(
            "compliant_dev_workload0_gpu", default.boot_image_exempt_groups
        )
        self.assertTrue(default.boot_image_exempt("compliant_dev_workload0_gpu"))
        self.assertFalse(default.boot_image_exempt("compute"))
        self.assertFalse(default.boot_image_exempt(None))

        empty = EnvironmentRegistry.from_document(registry_document())
        self.assertEqual(empty.boot_image_exempt_groups, ())

        listed = EnvironmentRegistry.from_document(
            registry_document(boot_image_exempt_groups=["compute"])
        )
        self.assertTrue(listed.boot_image_exempt("compute"))

    def test_exempt_groups_reject_bad_values(self) -> None:
        for value in ("compute", ["compute", "compute"], [1]):
            with self.subTest(value=value):
                with self.assertRaises(RegistryError):
                    EnvironmentRegistry.from_document(
                        registry_document(boot_image_exempt_groups=value)
                    )


class FlattenHostTest(unittest.TestCase):
    def test_hosts_carry_the_group_that_holds_them(self) -> None:
        hosts = flatten_host(
            {
                "vars": {"cluster": "fixture-workload0"},
                "children": {
                    "fixture-workload0_gpu": {
                        "vars": {"bm_management": "bmc"},
                        "hosts": {"gpu-0": {"node_name": "node-0"}},
                    },
                },
            }
        )
        self.assertEqual(
            [(host["name"], host["ansible_group"]) for host in hosts],
            [("gpu-0", "fixture-workload0_gpu")],
        )


class ExemptGroupsTest(unittest.TestCase):
    def test_all_missing_hosts_exempt(self) -> None:
        hosts = [
            {"name": "gpu-0", "ansible_group": "gpu"},
            {"name": "gpu-1", "ansible_group": "gpu"},
        ]
        self.assertEqual(_boot_image_exempt_groups(hosts, ("gpu",)), ["gpu"])

    def test_unlisted_group_still_requires_a_url(self) -> None:
        hosts = [
            {"name": "gpu-0", "ansible_group": "gpu"},
            {"name": "compute-0", "ansible_group": "compute"},
        ]
        self.assertEqual(_boot_image_exempt_groups(hosts, ("gpu",)), [])

    def test_no_exempt_groups_configured(self) -> None:
        hosts = [{"name": "gpu-0", "ansible_group": "gpu"}]
        self.assertEqual(_boot_image_exempt_groups(hosts, ()), [])


class StatusCheckerTest(unittest.TestCase):
    def report(self, exempt: list[str]):
        registry = EnvironmentRegistry.from_document(
            registry_document(boot_image_exempt_groups=exempt)
        )
        return StatusChecker(
            NoWorkloadBootImageClient(), registry=registry
        ).run(Environment(name="bu-ist-demo", issue_number=666))

    def test_exempt_group_is_not_applicable(self) -> None:
        check = next(
            check
            for check in self.report(["compute"]).checks
            if check.id == "workload.boot_image"
        )
        self.assertEqual(check.state, "not_applicable")
        self.assertEqual(check.severity, "info")
        self.assertIsNone(check.next_action)
        self.assertIn("boot_image_exempt_groups", check.reason)

    def test_missing_url_without_exemption_still_fails(self) -> None:
        check = next(
            check
            for check in self.report([]).checks
            if check.id == "workload.boot_image"
        )
        self.assertEqual(check.state, "missing")
        self.assertEqual(check.severity, "blocking")
        self.assertIsNotNone(check.next_action)


if __name__ == "__main__":
    unittest.main()
