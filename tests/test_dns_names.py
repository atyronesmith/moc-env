from __future__ import annotations

import unittest

from moc_env.dns_names import valid_dns_name


class ValidDnsNameTest(unittest.TestCase):
    def test_accepts_and_normalizes_host_names(self) -> None:
        self.assertEqual(valid_dns_name("API.Example.test."), "api.example.test")
        self.assertEqual(valid_dns_name("a-b.example.test"), "a-b.example.test")

    def test_rejects_everything_else(self) -> None:
        for value in (None, 5, "", ".", "-x.example.test", "x_y.example.test", "*.example.test",
                      "a b.example.test", "a..example.test", ("a" * 64) + ".example.test",
                      ".".join(["abcdefgh"] * 32)):
            self.assertIsNone(valid_dns_name(value), value)


if __name__ == "__main__":
    unittest.main()
