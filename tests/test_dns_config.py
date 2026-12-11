from __future__ import annotations

import unittest

from moc_env.registry import EnvironmentRegistry, RegistryError

BASE = {"defaults": {"required_local_cluster_components": ["a.yaml"], "optional_local_cluster_components": []}}


def registry(environments=None, defaults=None) -> EnvironmentRegistry:
    document = {"defaults": {**BASE["defaults"], **(defaults or {})}, "environments": environments or {}}
    return EnvironmentRegistry.from_document(document)


class DnsCanaryTest(unittest.TestCase):
    def test_override_is_normalized(self) -> None:
        loaded = registry({"ex": {"dns_canary": "Canary.Example.test."}, "other": {}})
        self.assertEqual(loaded.dns_canary("ex"), "canary.example.test")
        self.assertIsNone(loaded.dns_canary("other"))
        self.assertIsNone(loaded.dns_canary("unknown"))

    def test_default_applies_to_every_environment(self) -> None:
        loaded = registry({"ex": {}, "no": {"dns_canary": ""}}, {"dns_canary": "c.example.test"})
        self.assertEqual(loaded.dns_canary("ex"), "c.example.test")
        self.assertIsNone(loaded.dns_canary("no"))

    def test_invalid_values_are_rejected(self) -> None:
        for value in ("bad name", "-x.example.test", 5, "*.example.test", ["a"]):
            with self.assertRaises(RegistryError, msg=value):
                registry({"ex": {"dns_canary": value}})
        with self.assertRaises(RegistryError):
            registry(defaults={"dns_canary": "bad_name"})

    def test_packaged_default_is_empty(self) -> None:
        loaded = EnvironmentRegistry.load()
        self.assertEqual(loaded.dns_canaries, {})


if __name__ == "__main__":
    unittest.main()
