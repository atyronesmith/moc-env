from __future__ import annotations

import unittest

from moc_env.zonefile import zone_records


class ZoneRecordsTest(unittest.TestCase):
    def test_parses_records(self) -> None:
        text = ("; comment 300 IN A 192.0.2.9\n"
                "example.test.\t900\tIN\tSOA\tns.example.test. host.example.test. 1 2 3 4 5\n"
                "Api.example.test. 300 IN A 192.0.2.1\n"
                "*.apps.example.test 300 in aaaa 2001:db8::1\n"
                "sub.example.test. IN NS ns1.example.test.\n"
                "\n"
                "not a record\n")
        self.assertEqual(zone_records(text), [
            ("example.test", "SOA", "ns.example.test"),
            ("Api.example.test", "A", "192.0.2.1"),
            ("*.apps.example.test", "AAAA", "2001:db8::1"),
            ("sub.example.test", "NS", "ns1.example.test"),
        ])


if __name__ == "__main__":
    unittest.main()
