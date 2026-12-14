from __future__ import annotations

import socket
import subprocess
import threading
import unittest
from unittest.mock import patch

from moc_env.dns_resolver import (DIG_MISSING, DigResolver, SystemResolver, dig_argv, find_dig, parse_dig,
                                  valid_server)

NOERROR = """;; Got answer:
;; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 1234
;; flags: qr aa rd; QUERY: 1, ANSWER: 2, AUTHORITY: 0, ADDITIONAL: 1

;; ANSWER SECTION:
Api.example.test.\t300\tIN\tA\t192.0.2.1
api.example.test.\t300\tIN\tA\t192.0.2.2
"""
CNAME_CHAIN = """;; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 7
;; flags: qr rd ra; QUERY: 1, ANSWER: 2, AUTHORITY: 0, ADDITIONAL: 1

www.example.test.\t60\tIN\tCNAME\tedge.example.test.
edge.example.test.\t60\tIN\tA\t198.51.100.7
"""
NXDOMAIN = """;; ->>HEADER<<- opcode: QUERY, status: NXDOMAIN, id: 9
;; flags: qr aa rd; QUERY: 1, ANSWER: 0, AUTHORITY: 1, ADDITIONAL: 1
"""
SERVFAIL = ";; ->>HEADER<<- opcode: QUERY, status: SERVFAIL, id: 9\n;; flags: qr rd ra; QUERY: 1, ANSWER: 0\n"
REFUSED = ";; ->>HEADER<<- opcode: QUERY, status: REFUSED, id: 9\n;; flags: qr rd; QUERY: 1, ANSWER: 0\n"
TIMEOUT = ";; connection timed out; no servers could be reached\n"
NS_ANSWER = (";; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 1\n;; flags: qr rd ra; QUERY: 1\n"
             "hcp.example.test.\t172800\tIN\tNS\tNS1.example.test.\n")


class ParseDigTest(unittest.TestCase):
    def test_noerror_with_aa(self) -> None:
        answer = parse_dig(NOERROR, "ns1.example.test")
        self.assertEqual((answer.rcode, answer.authoritative, answer.server), ("NOERROR", True, "ns1.example.test"))
        self.assertEqual(answer.records, (("api.example.test", "A", "192.0.2.1"), ("api.example.test", "A", "192.0.2.2")))

    def test_without_aa(self) -> None:
        answer = parse_dig(CNAME_CHAIN, None)
        self.assertFalse(answer.authoritative)
        self.assertEqual(answer.server, "default")
        self.assertEqual(answer.records, (("www.example.test", "CNAME", "edge.example.test"),
                                          ("edge.example.test", "A", "198.51.100.7")))

    def test_rcodes(self) -> None:
        for text, rcode in ((NXDOMAIN, "NXDOMAIN"), (SERVFAIL, "SERVFAIL"), (REFUSED, "REFUSED")):
            answer = parse_dig(text, "192.0.2.53")
            self.assertEqual((answer.rcode, answer.records), (rcode, ()), rcode)
        self.assertTrue(parse_dig(NXDOMAIN, None).authoritative)
        self.assertFalse(parse_dig(SERVFAIL, None).authoritative)

    def test_timeout_and_garbage(self) -> None:
        self.assertEqual(parse_dig(TIMEOUT, "192.0.2.53").rcode, "TIMEOUT")
        self.assertEqual(parse_dig(";; communications error: timed out\n", None).rcode, "TIMEOUT")
        garbage = parse_dig(";; communications error to 192.0.2.53#53: connection refused\n", None)
        self.assertEqual(garbage.rcode, "ERROR")
        self.assertIn("refused", garbage.detail or "")
        self.assertEqual(parse_dig("", None).rcode, "ERROR")

    def test_ns_records(self) -> None:
        self.assertEqual(parse_dig(NS_ANSWER, None).records, (("hcp.example.test", "NS", "NS1.example.test"),))


class ArgvTest(unittest.TestCase):
    def test_builds_the_argument_list(self) -> None:
        self.assertEqual(dig_argv("/usr/bin/dig", "API.example.test.", "A", "ns1.example.test", False, 2.2),
                         ["/usr/bin/dig", "+time=3", "+tries=1", "+noall", "+answer", "+comments",
                          "+norecurse", "@ns1.example.test", "api.example.test", "A"])
        self.assertEqual(dig_argv("dig", "x.example.test", "NS", "2001:DB8::1", True, 0.1)[-4:],
                         ["+comments", "@2001:db8::1", "x.example.test", "NS"])
        self.assertNotIn("+norecurse", dig_argv("dig", "x.example.test", "SOA", None, True, 3))
        self.assertFalse(any(item.startswith("@") for item in dig_argv("dig", "x.example.test", "SOA", None, True, 3)))

    def test_rejects_anything_unvalidated(self) -> None:
        bad = [("-x.example.test", "A", None), ("x.example.test", "A; rm", None), ("x.example.test", "AXFR", None),
               ("x.example.test", "IXFR", None), ("x.example.test", "A", "-f"), ("x.example.test", "A", "a b"),
               ("*.example.test", "A", None), ("x.example.test +all", "A", None), ("", "A", None),
               ("x.example.test", "A", "ns1;ls")]
        for name, rtype, server in bad:
            with self.assertRaises(ValueError, msg=(name, rtype, server)):
                dig_argv("dig", name, rtype, server, True, 3)

    def test_valid_server(self) -> None:
        self.assertEqual(valid_server("192.0.2.1"), "192.0.2.1")
        self.assertEqual(valid_server("NS1.Example.test."), "ns1.example.test")
        for value in ("-x", "", None, "a b", "@x"):
            self.assertIsNone(valid_server(value))


class FakeRun:
    def __init__(self, stdout: str = "", stderr: str = "", code: int = 0, raises: Exception | None = None) -> None:
        self.stdout, self.stderr, self.code, self.raises, self.calls = stdout, stderr, code, raises, []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(argv, self.code, self.stdout, self.stderr)


class DigResolverTest(unittest.TestCase):
    def test_runs_without_a_shell(self) -> None:
        run = FakeRun(NOERROR)
        answer = DigResolver("/usr/bin/dig", 3, run).query("api.example.test", "A", "192.0.2.53", recurse=False)
        self.assertEqual(answer.rcode, "NOERROR")
        argv, kwargs = run.calls[0]
        self.assertIsInstance(argv, list)
        self.assertEqual(argv[0], "/usr/bin/dig")
        self.assertNotIn("shell", kwargs)
        self.assertNotIn("env", kwargs)
        self.assertEqual((kwargs["capture_output"], kwargs["text"], kwargs["check"], kwargs["timeout"]),
                         (True, True, False, 5))

    def test_failures(self) -> None:
        self.assertEqual(DigResolver("dig", 3, FakeRun(code=9)).query("x.example.test", "A", None).rcode, "TIMEOUT")
        self.assertEqual(DigResolver("dig", 3, FakeRun(raises=subprocess.TimeoutExpired("dig", 5))).query(
            "x.example.test", "A", None).rcode, "TIMEOUT")
        missing = DigResolver("dig", 3, FakeRun(raises=FileNotFoundError("dig"))).query("x.example.test", "A", None)
        self.assertEqual(missing.rcode, "ERROR")
        self.assertEqual(DigResolver("dig", 3, FakeRun(stderr=TIMEOUT)).query("x.example.test", "A", None).rcode, "TIMEOUT")

    def test_bad_input_never_runs(self) -> None:
        run = FakeRun()
        for name, rtype, server in (("x.example.test", "AXFR", None), ("x.example.test", "A", "-f"),
                                    ("*.example.test", "A", None), ("ns_1.example.test", "A", None)):
            answer = DigResolver("dig", 3, run).query(name, rtype, server)
            self.assertEqual((answer.rcode, answer.server), ("ERROR", server or "default"), (name, rtype, server))
            self.assertIn("not queried", answer.detail or "")
        self.assertEqual(run.calls, [])

    def test_version(self) -> None:
        self.assertEqual(DigResolver("dig", 3, FakeRun(stderr="DiG 9.99.0\nmore\n")).version(), "DiG 9.99.0")
        self.assertIsNone(DigResolver("dig", 3, FakeRun()).version())
        self.assertIsNone(DigResolver("dig", 3, FakeRun(raises=OSError("x"))).version())

    def test_find_dig(self) -> None:
        with patch("moc_env.dns_resolver.shutil.which", return_value=None) as which:
            self.assertIsNone(find_dig())
        which.assert_called_once_with("dig")
        self.assertIn("dig", DIG_MISSING)


def infos(*addresses: str):
    return [(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))
            for address in addresses]


class SystemResolverTest(unittest.TestCase):
    def lookup(self, result=None, error=None, timeout=1.0):
        def fake(name, port, type=0):
            self.assertEqual((port, type), (None, socket.SOCK_STREAM))
            if error:
                raise error
            return result
        return SystemResolver(timeout, fake)

    def test_success_is_deduplicated_and_sorted(self) -> None:
        resolver = self.lookup(infos("192.0.2.2", "192.0.2.1", "192.0.2.2", "2001:DB8::5"))
        self.assertEqual(resolver.addresses("API.example.test"),
                         resolver.addresses("api.example.test."))
        self.assertEqual(resolver.addresses("api.example.test").addresses, ("192.0.2.1", "192.0.2.2", "2001:db8::5"))
        self.assertEqual(resolver.addresses("api.example.test").status, "ok")

    def test_scope_ids_and_empty_results(self) -> None:
        scoped = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1%en0", 0, 0, 1))]
        self.assertEqual(self.lookup(scoped).addresses("x.example.test").addresses, ("fe80::1",))
        self.assertEqual(self.lookup([]).addresses("x.example.test").status, "no_data")

    def test_gaierror_codes(self) -> None:
        cases = {socket.EAI_NONAME: "nxdomain", socket.EAI_AGAIN: "timeout", socket.EAI_FAIL: "error"}
        for code, status in cases.items():
            lookup = self.lookup(error=socket.gaierror(code, "msg")).addresses("x.example.test")
            self.assertEqual((lookup.status, lookup.detail), (status, "msg"), code)
        with patch("moc_env.dns_resolver.NO_DATA", 99):
            self.assertEqual(self.lookup(error=socket.gaierror(99, "no data")).addresses("x.example.test").status, "no_data")
        self.assertEqual(self.lookup(error=OSError("boom")).addresses("x.example.test").status, "error")

    def test_hang_times_out(self) -> None:
        release = threading.Event()

        def hang(name, port, type=0):
            release.wait(5)
            return infos("192.0.2.1")

        self.addCleanup(release.set)
        lookup = SystemResolver(0.05, hang).addresses("x.example.test")
        self.assertEqual(lookup.status, "timeout")

    def test_invalid_name_is_not_looked_up(self) -> None:
        def explode(*args, **kwargs):
            raise AssertionError("must not resolve")

        self.assertEqual(SystemResolver(1, explode).addresses("-bad.example.test").status, "error")


if __name__ == "__main__":
    unittest.main()
