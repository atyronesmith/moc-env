"""Phase guides that point at today's workload deployment subsections."""

from __future__ import annotations

import unittest

from moc_env.checks import StatusChecker
from moc_env.model import Environment
from moc_env.phases import phase_definitions
from moc_env.report import render_markdown

from fakes import FakeGitHubClient


class PhaseGuideTest(unittest.TestCase):
    def test_workload_values_and_services_link_their_subsections(self) -> None:
        phases = {phase.phase: phase for phase in phase_definitions("workload")}
        self.assertEqual(
            phases[6].guide.anchor, "phase-1-stand-up-the-cluster"
        )
        self.assertEqual(phases[7].guide.anchor, "phase-3-shared-services")
        for phase in phases.values():
            self.assertEqual(
                phase.guide.heading, "Cluster Deployment and Configuration"
                if phase.phase in {6, 7}
                else phase.guide.heading,
            )

    def test_markdown_guide_links_use_the_anchor(self) -> None:
        report = StatusChecker(FakeGitHubClient()).run(
            Environment(name="bu-ist-demo", issue_number=666)
        ).to_dict()
        output = render_markdown(report)
        self.assertIn("#phase-1-stand-up-the-cluster", output)
        self.assertNotIn("#cluster-deployment-and-configuration", output)


if __name__ == "__main__":
    unittest.main()
