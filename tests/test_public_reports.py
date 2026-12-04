from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import yaml

from moc_env import cli
from moc_env.public_reports import (
    ReportSetError,
    load_report_set,
    render_index,
    render_report_set,
)
from moc_env.redaction import find_identifiers

from fakes import FakeGitHubClient


KEY_HEX = "c3" * 32


def write_config(directory: Path, reports: list[dict], **extra) -> Path:
    path = directory / "reports.yml"
    path.write_text(
        yaml.safe_dump({"reports": reports, **extra}, sort_keys=False),
        encoding="utf-8",
    )
    return path


class ReportSetParsingTest(unittest.TestCase):
    def test_loads_reports_and_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = write_config(
                Path(directory),
                [
                    {
                        "id": "status",
                        "title": "Status",
                        "command": ["status", "bu-ist-demo", "--no-prs"],
                    }
                ],
                index_title="Reports",
                moc_env_ref="v0.2.0",
            )
            report_set = load_report_set(path)

        self.assertEqual(report_set.index_title, "Reports")
        self.assertEqual(report_set.moc_env_ref, "v0.2.0")
        self.assertEqual(report_set.reports[0].id, "status")
        self.assertEqual(report_set.reports[0].command[:2], ("status", "bu-ist-demo"))

    def test_rejects_duplicate_ids_output_and_paths(self) -> None:
        cases = [
            [
                {"id": "same", "title": "A", "command": ["status", "bu-ist-demo"]},
                {"id": "same", "title": "B", "command": ["status", "bu-ist-demo"]},
            ],
            [{"id": "x", "title": "A", "command": ["status", "--output", "x.md"]}],
            [{"id": "../x", "title": "A", "command": ["status", "bu-ist-demo"]}],
            [{"id": "x", "title": "", "command": ["status", "bu-ist-demo"]}],
        ]
        for reports in cases:
            with self.subTest(reports=reports), tempfile.TemporaryDirectory() as directory:
                path = write_config(Path(directory), reports)
                with self.assertRaises(ReportSetError):
                    load_report_set(path)


class RenderReportSetTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cache = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache.cleanup)
        self.output = tempfile.TemporaryDirectory()
        self.addCleanup(self.output.cleanup)
        self.environment = patch.dict(
            os.environ,
            {
                "MOC_ENV_CACHE_DIR": self.cache.name,
                "MOC_ENV_REDACTION_KEY": KEY_HEX,
            },
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.directory = Path(self.output.name)
        self.config = write_config(
            self.directory,
            [
                {
                    "id": "status",
                    "title": "bu-ist-demo status",
                    "command": [
                        "status",
                        "bu-ist-demo",
                        "--format",
                        "markdown",
                        "--no-prs",
                    ],
                }
            ],
            index_title="moc-env test reports",
        )

    def render(self, *, clock=None, refs=()):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(cli, "_resolve_github_token", return_value=None),
            patch.object(cli, "GitHubClient", FakeGitHubClient),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            manifest = render_report_set(
                load_report_set(self.config),
                self.directory / "site",
                refs=refs,
                moc_env_ref="v0.2.0",
                clock=clock,
            )
        return manifest, stdout.getvalue(), stderr.getvalue()

    def test_writes_redacted_markdown_manifest_and_index(self) -> None:
        fixed = lambda: datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)  # noqa: E731
        manifest, _stdout, _stderr = self.render(
            clock=fixed, refs=("oac-apps=abc1234", "oac-infra=def5678")
        )

        site = self.directory / "site"
        markdown = (site / "status.md").read_text(encoding="utf-8")
        stored = json.loads((site / "manifest.json").read_text(encoding="utf-8"))
        index = (site / "index.html").read_text(encoding="utf-8")

        self.assertEqual(manifest["generated_at"], "2026-12-04T12:00:00Z")
        self.assertEqual(manifest["sources"], {"oac-apps": "abc1234", "oac-infra": "def5678"})
        self.assertEqual(manifest["moc_env_ref"], "v0.2.0")
        self.assertEqual(stored["redaction"]["key_fingerprint"], manifest["redaction"]["key_fingerprint"])
        self.assertIn("Redacted for publication", markdown)
        self.assertIn("bu-ist-demo status", index)
        self.assertEqual(find_identifiers(markdown), [])
        self.assertNotIn("10.2.0.82", markdown)

    def test_failure_raises_and_does_not_write_manifest(self) -> None:
        config = write_config(
            self.directory,
            [
                {
                    "id": "bad",
                    "title": "Bad",
                    "command": ["status", "does-not-exist"],
                }
            ],
        )
        with (
            patch.object(cli, "_resolve_github_token", return_value=None),
            patch.object(cli, "GitHubClient", FakeGitHubClient),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            with self.assertRaises(ReportSetError):
                render_report_set(load_report_set(config), self.directory / "failed")

        self.assertFalse((self.directory / "failed" / "manifest.json").exists())

    def test_index_without_html_links_markdown(self) -> None:
        report_set = load_report_set(self.config)
        manifest = {
            "generated_at": "2026-12-04T12:00:00Z",
            "moc_env_ref": "v0.2.0",
            "sources": {"oac-apps": "abc1234"},
            "redaction": {"key_fingerprint": "abcd"},
            "reports": [
                {"id": "status", "title": "Status", "file": "status.md", "exit_code": 0, "status": "ok"}
            ],
        }
        index = render_index(report_set, manifest, html=False)
        self.assertIn('href="status.md"', index)
        self.assertNotIn('href="status.html"', index)

    def test_index_with_html_links_separates_formats(self) -> None:
        report_set = load_report_set(self.config)
        manifest = {
            "generated_at": "2026-12-04T12:00:00Z",
            "moc_env_ref": "v0.2.0",
            "sources": {"oac-apps": "abc1234"},
            "redaction": {"key_fingerprint": "abcd"},
            "reports": [
                {"id": "status", "title": "Status", "file": "status.md", "exit_code": 0, "status": "ok"}
            ],
        }
        index = render_index(report_set, manifest, html=True)
        self.assertIn('href="status.html">HTML</a>, <a href="status.md">Markdown', index)


if __name__ == "__main__":
    unittest.main()
