from __future__ import annotations

import unittest

from moc_env.registry import DEFAULT_REGISTRY_PATH, EnvironmentRegistry


class RegistryIssuesTest(unittest.TestCase):
    def test_known_environment_issue_numbers(self) -> None:
        registry = EnvironmentRegistry.load(DEFAULT_REGISTRY_PATH)

        self.assertEqual(registry.issue("bu-ist-demo"), 666)
        self.assertEqual(registry.issue("oac-prod"), 322)
        self.assertEqual(registry.issue("compliant-dev"), 787)
        self.assertIsNone(registry.issue("unregistered-environment"))


if __name__ == "__main__":
    unittest.main()
