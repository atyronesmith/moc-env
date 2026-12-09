from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from moc_env import cli
from moc_env.redaction import (
    RedactionError,
    Redactor,
    collect_sensitive_terms,
    find_identifiers,
    load_key,
    mark_redacted,
)

from fakes import FakeGitHubClient


ROOT = Path(__file__).resolve().parent.parent
KEY_HEX = "a1" * 32
OTHER_KEY_HEX = "b2" * 32
TOKEN = re.compile(r"\b(?:ip|mac|host|email|uuid|phone|user):[0-9a-f]{10}\b")
RAW_EMAIL = "user" + "@" + "example.org"
RAW_PHONE = "617" + "-555" + "-0100"
RAW_UUID = "3f2a1c4e" + "-5b6d-4e8f-9a0b-1c2d3e4f5a6b"
RAW_USER_DIR = "/Users/" + "aasmith"
RAW_HOME = RAW_USER_DIR + "/code"


class RedactorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.redactor = Redactor(bytes.fromhex(KEY_HEX))

    def test_ipv4_occurrences_share_one_token(self) -> None:
        text = "Address 10.20.9.11 appears again as http://10.20.9.11/status and 010.020.009.011."
        redacted = self.redactor.redact(text)

        self.assertNotIn("10.20.9.11", redacted)
        self.assertNotIn("010.020.009.011", redacted)
        self.assertEqual(len(set(re.findall(r"ip:[0-9a-f]{10}", redacted))), 1)

    def test_invalid_ipv4_is_untouched(self) -> None:
        redacted = self.redactor.redact("version 999.1.1.1 is not an address")
        self.assertIn("999.1.1.1", redacted)

    def test_ipv6_is_redacted(self) -> None:
        redacted = self.redactor.redact("peer fd00:1234::56 and fe80::1%eth0")
        self.assertNotIn("fd00:1234::56", redacted)
        self.assertNotIn("fe80::1", redacted)
        self.assertEqual(len(re.findall(r"ip:[0-9a-f]{10}", redacted)), 2)

    def test_time_like_colons_are_not_mistaken_for_ipv6(self) -> None:
        redacted = self.redactor.redact("Generated 2026-11-19 21:01:09 UTC")
        self.assertIn("21:01:09", redacted)

    def test_ipv4_mapped_ipv6_is_fully_redacted(self) -> None:
        text = "BMC ::ffff:10.20.9.11 and again ::FFFF:10.20.9.11"
        redacted = self.redactor.redact(text)

        self.assertNotIn("10.20.9.11", redacted)
        self.assertNotIn(".20.9.11", redacted)
        tokens = re.findall(r"ip:[0-9a-f]{10}", redacted)
        self.assertEqual(len(tokens), 2)
        self.assertEqual(len(set(tokens)), 1)
        self.assertEqual(find_identifiers(redacted), [])

    def test_ipv4_mapped_loopback_is_preserved(self) -> None:
        text = "local ::ffff:127.0.0.1"
        self.assertEqual(self.redactor.redact(text), text)
        self.assertEqual(find_identifiers(text), [])

    def test_loopback_and_unspecified_addresses_are_preserved(self) -> None:
        text = ":: ::1 127.0.0.1 ::-webkit-scrollbar"
        self.assertEqual(self.redactor.redact(text), text)
        self.assertEqual(find_identifiers(text), [])

    def test_mac_formats_share_one_token(self) -> None:
        text = "aa:bb:cc:dd:ee:ff AA-BB-CC-DD-EE-FF aabb.ccdd.eeff"
        redacted = self.redactor.redact(text)

        tokens = set(re.findall(r"mac:[0-9a-f]{10}", redacted))
        self.assertEqual(len(tokens), 1)
        self.assertNotIn("aa:bb:cc:dd:ee:ff", redacted)

    def test_node_names_are_replaced_as_terms(self) -> None:
        redactor = Redactor(bytes.fromhex(KEY_HEX), ("MOC-R4PAC10U31-S1A",))
        redacted = redactor.redact("node MOC-R4PAC10U31-S1A and role control-0")
        self.assertNotIn("MOC-R4PAC10U31-S1A", redacted)
        self.assertIn("control-0", redacted)
        self.assertIn("host:", redacted)

    def test_personal_identifiers_are_replaced(self) -> None:
        text = f"{RAW_EMAIL} {RAW_PHONE} {RAW_UUID} {RAW_HOME}"
        redacted = self.redactor.redact(text)

        for raw, prefix in (
            (RAW_EMAIL, "email:"),
            (RAW_PHONE, "phone:"),
            (RAW_UUID, "uuid:"),
            (RAW_USER_DIR, "user:"),
        ):
            self.assertNotIn(raw, redacted)
            self.assertIn(prefix, redacted)
        self.assertIn("/Users/", redacted)

    def test_placeholder_uuid_is_preserved(self) -> None:
        placeholder = "00000000-0000-0000-0000-000000000000"
        self.assertIn(placeholder, self.redactor.redact(placeholder))

    def test_same_key_is_deterministic_and_different_key_differs(self) -> None:
        text = "10.20.9.11 aa:bb:cc:dd:ee:ff"
        first = self.redactor.redact(text)
        again = self.redactor.redact(text)
        other = Redactor(bytes.fromhex(OTHER_KEY_HEX)).redact(text)

        self.assertEqual(first, again)
        self.assertNotEqual(first, other)
        self.assertEqual(first, self.redactor.redact(first))

    def test_find_identifiers_is_empty_after_redaction(self) -> None:
        text = (
            f"10.20.9.11 fd00::1 aa:bb:cc:dd:ee:ff {RAW_EMAIL} "
            f"{RAW_PHONE} {RAW_UUID} {RAW_USER_DIR}"
        )
        self.assertTrue(find_identifiers(text))
        self.assertEqual(find_identifiers(self.redactor.redact(text)), [])

    def test_key_must_be_long_enough(self) -> None:
        with self.assertRaises(RedactionError):
            load_key(environ={"MOC_ENV_REDACTION_KEY": "short"})
        with self.assertRaises(RedactionError):
            Redactor(b"short")

    def test_load_key_reads_environment_and_file(self) -> None:
        self.assertEqual(
            load_key(environ={"MOC_ENV_REDACTION_KEY": KEY_HEX}),
            bytes.fromhex(KEY_HEX),
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "key"
            path.write_text(KEY_HEX + "\n", encoding="utf-8")
            self.assertEqual(load_key(key_file=path), bytes.fromhex(KEY_HEX))


class TermCollectionTest(unittest.TestCase):
    def test_collects_node_names_only(self) -> None:
        report = {
            "checks": [
                {
                    "evidence": {
                        "hosts": [
                            {
                                "name": "control-0",
                                "node_name": "MOC-R4PAC10U31-S1A",
                                "bmc_addr": "10.2.13.171",
                            }
                        ]
                    }
                }
            ]
        }
        self.assertEqual(
            collect_sensitive_terms(report), ("MOC-R4PAC10U31-S1A",)
        )


class MarkRedactedTest(unittest.TestCase):
    def test_markdown_footer(self) -> None:
        marked = mark_redacted("# Report\n", "markdown", "abc123")
        self.assertIn("Redacted for publication", marked)
        self.assertIn("abc123", marked)
        self.assertEqual(marked, mark_redacted(marked, "markdown", "abc123"))

    def test_json_metadata(self) -> None:
        marked = mark_redacted('{"a": 1}\n', "json", "abc123")
        data = json.loads(marked)
        self.assertEqual(data["redaction"]["key_fingerprint"], "abc123")
        self.assertEqual(data["redaction"]["mode"], "keyed-pseudonyms")

    def test_yaml_uses_a_comment(self) -> None:
        marked = mark_redacted("a: b\n", "yaml", "abc123")
        self.assertIn("# Redacted for publication", marked)
        self.assertTrue(marked.endswith("\n"))


class RedactionCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cache = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache.cleanup)
        self.output_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.output_directory.cleanup)
        self.environment = patch.dict(
            os.environ,
            {
                "MOC_ENV_CACHE_DIR": self.cache.name,
                "MOC_ENV_REDACTION_KEY": KEY_HEX,
            },
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def run_cli(self, arguments: list[str]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(cli, "_resolve_github_token", return_value=None),
            patch.object(cli, "GitHubClient", FakeGitHubClient),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            exit_code = cli.main(arguments)
        return exit_code, stdout.getvalue(), stderr.getvalue()

    def status_arguments(self, name: str, *extra: str) -> list[str]:
        return [
            "status",
            "bu-ist-demo",
            "--format",
            "markdown",
            "--no-prs",
            "--output",
            str(Path(self.output_directory.name) / name),
            *extra,
        ]

    def test_status_redacts_addresses_node_names_and_macs(self) -> None:
        path = Path(self.output_directory.name) / "status.md"
        exit_code, _stdout, stderr = self.run_cli(
            self.status_arguments("status.md", "--redact")
        )

        self.assertEqual(exit_code, 0, stderr)
        text = path.read_text(encoding="utf-8")
        for raw in (
            "10.2.0.82",
            "00:11:22:33:44:55",
            "MOC-R4PAC10U31-S1A",
        ):
            self.assertNotIn(raw, text)
        self.assertIn("ip:", text)
        self.assertIn("mac:", text)
        self.assertIn("host:", text)
        self.assertIn("Redacted for publication", text)
        self.assertEqual(find_identifiers(text), [])
        self.assertIn("key fingerprint", stderr)

    def test_tokens_are_stable_across_runs_and_key_dependent(self) -> None:
        first = Path(self.output_directory.name) / "first.md"
        second = Path(self.output_directory.name) / "second.md"
        other = Path(self.output_directory.name) / "other.md"

        self.assertEqual(self.run_cli(self.status_arguments("first.md", "--redact"))[0], 0)
        self.assertEqual(self.run_cli(self.status_arguments("second.md", "--redact"))[0], 0)
        first_tokens = set(TOKEN.findall(first.read_text(encoding="utf-8")))
        second_tokens = set(TOKEN.findall(second.read_text(encoding="utf-8")))
        self.assertTrue(first_tokens)
        self.assertEqual(first_tokens, second_tokens)

        with patch.dict(os.environ, {"MOC_ENV_REDACTION_KEY": OTHER_KEY_HEX}):
            self.assertEqual(self.run_cli(self.status_arguments("other.md", "--redact"))[0], 0)
        other_tokens = set(TOKEN.findall(other.read_text(encoding="utf-8")))
        self.assertNotEqual(first_tokens, other_tokens)

    def test_missing_key_fails_before_writing(self) -> None:
        path = Path(self.output_directory.name) / "nokey.md"
        with patch.dict(os.environ, {"MOC_ENV_REDACTION_KEY": ""}):
            exit_code, _stdout, stderr = self.run_cli(
                self.status_arguments("nokey.md", "--redact")
            )

        self.assertEqual(exit_code, 2)
        self.assertFalse(path.exists())
        self.assertIn("redaction needs a key", stderr)

    def test_publish_guard_rejects_unredacted_output(self) -> None:
        path = Path(self.output_directory.name) / "guard.md"
        with patch.dict(os.environ, {"MOC_ENV_REQUIRE_REDACTION": "1"}):
            exit_code, _stdout, stderr = self.run_cli(self.status_arguments("guard.md"))

        self.assertEqual(exit_code, 2)
        self.assertFalse(path.exists())
        self.assertIn("refusing to emit unredacted report output", stderr)

    def test_json_output_carries_redaction_metadata(self) -> None:
        path = Path(self.output_directory.name) / "status.json"
        arguments = [
            "status",
            "bu-ist-demo",
            "--format",
            "json",
            "--no-prs",
            "--redact",
            "--output",
            str(path),
        ]
        exit_code, _stdout, stderr = self.run_cli(arguments)

        self.assertEqual(exit_code, 0, stderr)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["redaction"]["mode"], "keyed-pseudonyms")
        self.assertEqual(find_identifiers(path.read_text(encoding="utf-8")), [])

    def test_diff_publish_guard_rejects_unredacted_output(self) -> None:
        path = Path(self.output_directory.name) / "diff-guard.md"
        with patch.dict(os.environ, {"MOC_ENV_REQUIRE_REDACTION": "1"}):
            exit_code, _stdout, stderr = self.run_cli(
                [
                    "diff",
                    "bu-ist-demo",
                    "bu-ist-demo",
                    "--format",
                    "markdown",
                    "--output",
                    str(path),
                ]
            )

        self.assertEqual(exit_code, 2)
        self.assertFalse(path.exists())
        self.assertIn("refusing to emit unredacted report output", stderr)

    def test_diff_redacted_output_succeeds(self) -> None:
        path = Path(self.output_directory.name) / "diff-redacted.md"
        exit_code, _stdout, stderr = self.run_cli(
            [
                "diff",
                "bu-ist-demo",
                "bu-ist-demo",
                "--format",
                "markdown",
                "--redact",
                "--output",
                str(path),
            ]
        )

        self.assertEqual(exit_code, 0, stderr)
        self.assertIn("Redacted for publication", path.read_text(encoding="utf-8"))


class VerifyLiveRedactionTest(unittest.TestCase):
    """The verify-live report must redact what its rows and manifest embed."""

    def setUp(self) -> None:
        self.cache = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache.cleanup)
        self.output_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.output_directory.cleanup)
        self.environment = patch.dict(
            os.environ,
            {
                "MOC_ENV_CACHE_DIR": self.cache.name,
                "MOC_ENV_REDACTION_KEY": KEY_HEX,
            },
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def run_verify(self, *extra: str) -> tuple[int, str]:
        fixtures = Path(__file__).parent / "fixtures/live"
        stdout = io.StringIO()
        stderr = io.StringIO()
        arguments = [
            "verify-live",
            "test-env",
            "--workload",
            "workload0",
            "--snapshot",
            str(fixtures / "workload0"),
            "--repository-root",
            str(fixtures / "repos"),
            *extra,
        ]
        with (
            patch.object(cli, "_resolve_github_token", side_effect=AssertionError("no credentials")),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
            patch.dict(os.environ, {"PATH": ""}),
        ):
            exit_code = cli.main(arguments)
        return exit_code, stdout.getvalue()

    def test_redacted_verify_live_report_hides_node_names_user_and_api_host(self) -> None:
        path = Path(self.output_directory.name) / "verify.md"
        # The fixture report contains drift, so the command exits 1 on success.
        exit_code, _stdout = self.run_verify(
            "--redact", "--format", "markdown", "--output", str(path)
        )
        self.assertEqual(exit_code, 1)

        text = path.read_text(encoding="utf-8")
        self.assertIn("Redacted for publication", text)
        for raw in (
            "NODE-A01",
            "node-a01",
            "fixture-reader",
            "api.fixture.invalid",
        ):
            self.assertNotIn(raw, text)
        self.assertEqual(find_identifiers(text), [])
        # Role-and-ordinal host names and cluster names stay visible by design.
        self.assertIn("test-env-workload0-gpu-6", text)

    def test_redacted_verify_live_json_hides_manifest_identity(self) -> None:
        path = Path(self.output_directory.name) / "verify.json"
        exit_code, _stdout = self.run_verify(
            "--redact", "--format", "json", "--output", str(path)
        )
        self.assertEqual(exit_code, 1)

        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
        self.assertEqual(data["redaction"]["mode"], "keyed-pseudonyms")
        for raw in (
            "NODE-A01",
            "node-a01",
            "fixture-reader",
            "api.fixture.invalid",
        ):
            self.assertNotIn(raw, text)
        self.assertEqual(find_identifiers(text), [])


class CheckRedactionToolTest(unittest.TestCase):
    def run_tool(self, *paths: str) -> subprocess.CompletedProcess[str]:        return subprocess.run(
            [sys.executable, str(ROOT / "tools" / "check_redaction.py"), *paths],
            text=True,
            capture_output=True,
            check=False,
        )

    def test_raw_identifier_fails_and_redacted_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "raw.md"
            raw.write_text("BMC 10.2.13.171 MAC aa:bb:cc:dd:ee:ff\n", encoding="utf-8")
            result = self.run_tool(directory)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("10.2.13.171", result.stdout)

            redacted = Redactor(bytes.fromhex(KEY_HEX)).redact(
                raw.read_text(encoding="utf-8")
            )
            raw.write_text(redacted, encoding="utf-8")
            result = self.run_tool(directory)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
