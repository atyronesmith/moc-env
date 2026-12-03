"""The agent-label check runs for hub hosts as well as workloads."""

from __future__ import annotations

import unittest

from moc_env.checks import StatusChecker
from moc_env.model import Environment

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


if __name__ == "__main__":
    unittest.main()
