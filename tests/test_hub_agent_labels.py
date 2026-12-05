"""The agent-label check runs for hub hosts as well as workloads."""

from __future__ import annotations

import unittest

from moc_env.checks import StatusChecker
from moc_env.model import Environment
from moc_env.observed import parse_hub_variable_macs
from moc_env.report import render_markdown

from fakes import FakeGitHubClient


class HubWithoutAgentInputsClient(FakeGitHubClient):
    """The hub's control host is missing mac_addr and resource_class."""

    def get_file(self, repository: str, path: str, ref: str = "main") -> str:
        text = super().get_file(repository, path, ref)
        if repository == "CCI-MOC/oac-infra" and path == "infra/inventory/00hosts.yaml":
            return text.replace(
                """                control-0:
                  node_name: MOC-R4PAC10U31-S1A
                  mac_addr: 00:11:22:33:44:55
                  resource_class: bu-ist-demo-control
""",
                """                control-0:
                  node_name: MOC-R4PAC10U31-S1A
""",
            )
        return text


class HubMacFromImageVarsClient(HubWithoutAgentInputsClient):
    """The missing control MAC is documented in the hub-image variables."""

    def get_file(self, repository: str, path: str, ref: str = "main") -> str:
        text = super().get_file(repository, path, ref)
        if (
            repository == "CCI-MOC/oac-infra"
            and path == "hub-images/group_vars/bu-ist-demo-infra/vars.yml"
        ):
            return (
                text
                + '\nmaster1_hostname: "moc-r4pac10u31-s1a"\n'
                + 'master1_mac: "aa:bb:cc:dd:ee:ff"\n'
                + 'workers:\n'
                + '  - hostname: "moc-r4pac10u31-s1b"\n'
                + '    mac: "11:22:33:44:55:66"\n'
            )
        return text


def check(report, check_id: str):
    return next(item for item in report.checks if item.id == check_id)


class HubAgentLabelsTest(unittest.TestCase):
    def test_complete_hub_inputs_pass(self) -> None:
        report = StatusChecker(FakeGitHubClient()).run(
            Environment(name="bu-ist-demo", issue_number=666)
        )
        hub = check(report, "hub.agent_labels_inputs")
        self.assertEqual(hub.state, "declared_in_main")
        self.assertEqual(hub.severity, "info")
        self.assertEqual(hub.phase, 3)
        self.assertIsNone(hub.next_action)

    def test_missing_hub_inputs_fail(self) -> None:
        report = StatusChecker(HubWithoutAgentInputsClient()).run(
            Environment(name="bu-ist-demo", issue_number=666)
        )
        hub = check(report, "hub.agent_labels_inputs")
        self.assertIn(hub.state, {"missing", "partial"})
        self.assertEqual(hub.severity, "blocking")
        self.assertEqual(hub.phase, 3)
        self.assertIn("mac_addr", hub.next_action or "")

    def test_missing_hub_mac_uses_hub_image_variables(self) -> None:
        report = StatusChecker(HubMacFromImageVarsClient()).run(
            Environment(name="bu-ist-demo", issue_number=666)
        )
        hub = check(report, "hub.agent_labels_inputs")
        self.assertEqual(hub.state, "partial")
        row = next(
            row for row in hub.evidence["agent_label_hosts"]
            if row["host"] == "control-0"
        )
        self.assertEqual(row["documented_mac_addr"], "aa:bb:cc:dd:ee:ff")
        self.assertEqual(
            hub.evidence["mac_documentation_path"],
            "hub-images/group_vars/bu-ist-demo-infra/vars.yml",
        )
        markdown = render_markdown(report.to_dict())
        self.assertIn(
            "Documented value: `aa:bb:cc:dd:ee:ff` from "
            "[hub-images/group_vars/bu-ist-demo-infra/vars.yml]",
            markdown,
        )
        self.assertIn("Documented value: `bu-ist-demo-control`", markdown)
        self.assertNotIn("verify the NodePool selector", markdown)

        redacted = render_markdown(report.to_dict(), redact=True)
        self.assertNotIn("aa:bb:cc:dd:ee:ff", redacted)
        self.assertIn(
            "A MAC address is documented from "
            "[hub-images/group_vars/bu-ist-demo-infra/vars.yml]",
            redacted,
        )

    def test_parse_hub_variable_macs_handles_scalars_and_lists(self) -> None:
        macs = parse_hub_variable_macs(
            {
                "master1_hostname": "MOC-R4PAC10U33-S1A",
                "master1_mac": "aa:bb:cc:dd:ee:ff",
                "workers": [
                    {"hostname": "moc-r4pac10u11-s3", "mac": "24:8a:07:1e:2b:d6"}
                ],
            }
        )
        self.assertEqual(
            macs,
            {
                "moc-r4pac10u33-s1a": "aa:bb:cc:dd:ee:ff",
                "moc-r4pac10u11-s3": "24:8a:07:1e:2b:d6",
            },
        )


if __name__ == "__main__":
    unittest.main()
