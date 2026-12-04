"""Render a configured set of redacted reports for publication.

The publisher workflow owns the schedule and deployment; this module owns the
report set so the same commands can run locally and in CI.
"""

from __future__ import annotations

import contextlib
import html as html_module
import io
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import yaml

from .redaction import key_fingerprint, load_key

Clock = Callable[[], datetime]

SENSITIVE_COMMAND_OPTIONS = {
    "--output",
    "--redact",
    "--redact-key-file",
    "--redact-term",
}


class ReportSetError(ValueError):
    """Raised when a report set cannot be rendered."""


@dataclass(frozen=True)
class ReportSpec:
    id: str
    title: str
    command: tuple[str, ...]


@dataclass(frozen=True)
class ReportSet:
    reports: tuple[ReportSpec, ...]
    index_title: str = "moc-env reports"
    moc_env_ref: str | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def load_report_set(path: Path) -> ReportSet:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ReportSetError(f"could not read report set {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ReportSetError(f"could not parse report set {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ReportSetError("report set must be a mapping")
    entries = raw.get("reports")
    if not isinstance(entries, list) or not entries:
        raise ReportSetError("report set needs a non-empty reports list")

    reports: list[ReportSpec] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ReportSetError("each report entry must be a mapping")
        report_id = entry.get("id")
        title = entry.get("title")
        command = entry.get("command")
        if not isinstance(report_id, str) or not report_id.strip():
            raise ReportSetError("each report needs a non-empty id")
        if report_id in seen:
            raise ReportSetError(f"duplicate report id: {report_id}")
        if "/" in report_id or "\\" in report_id or report_id in {".", ".."}:
            raise ReportSetError(f"report id must be a file name: {report_id!r}")
        seen.add(report_id)
        if not isinstance(title, str) or not title.strip():
            raise ReportSetError(f"report {report_id} needs a non-empty title")
        if (
            not isinstance(command, list)
            or not command
            or not all(isinstance(item, str) and item for item in command)
        ):
            raise ReportSetError(f"report {report_id} needs a command list")
        forbidden = sorted(set(command) & SENSITIVE_COMMAND_OPTIONS)
        if forbidden:
            raise ReportSetError(
                f"report {report_id} must not set {', '.join(forbidden)}; "
                "the renderer adds output and redaction options"
            )
        reports.append(ReportSpec(report_id, title.strip(), tuple(command)))

    index_title = raw.get("index_title", "moc-env reports")
    moc_env_ref = raw.get("moc_env_ref")
    if not isinstance(index_title, str) or not index_title.strip():
        raise ReportSetError("index_title must be a non-empty string")
    if moc_env_ref is not None and not isinstance(moc_env_ref, str):
        raise ReportSetError("moc_env_ref must be a string")
    return ReportSet(tuple(reports), index_title.strip(), moc_env_ref)


def render_report_set(
    report_set: ReportSet,
    output_directory: Path,
    *,
    refs: Sequence[str] = (),
    key_file: str | Path | None = None,
    moc_env_ref: str | None = None,
    html: bool = False,
    clock: Clock | None = None,
    verbose: bool = False,
) -> dict[str, Any]:
    """Render every report and return the manifest that was written."""

    from . import cli  # Imported lazily so tests can patch cli.GitHubClient.

    output_directory.mkdir(parents=True, exist_ok=True)
    key = load_key(key_file=key_file)
    fingerprint = key_fingerprint(key)
    ref_arguments = [item for value in refs for item in ("--ref", value)]
    key_arguments = ["--redact-key-file", str(key_file)] if key_file else []
    previous_requirement = os.environ.get("MOC_ENV_REQUIRE_REDACTION")
    os.environ["MOC_ENV_REQUIRE_REDACTION"] = "1"
    rendered: list[dict[str, Any]] = []
    failures: list[str] = []
    try:
        for spec in report_set.reports:
            destination = output_directory / f"{spec.id}.md"
            arguments = [
                *spec.command,
                "--redact",
                *key_arguments,
                *ref_arguments,
                "--output",
                str(destination),
            ]
            stdout = io.StringIO()
            stderr = io.StringIO()
            with (
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                exit_code = cli.main(arguments, clock=clock)
            if verbose:
                print(f"{spec.id}: exit {exit_code}", flush=True)
            if exit_code >= 2:
                failures.append(spec.id)
                print(
                    f"render-public-reports: {spec.id} failed ({exit_code})\n"
                    f"{stderr.getvalue()}",
                    flush=True,
                )
            rendered.append(
                {
                    "id": spec.id,
                    "title": spec.title,
                    "file": destination.name,
                    "exit_code": exit_code,
                    "status": "ok" if exit_code == 0 else "differences",
                }
            )
            if html and exit_code < 2:
                _render_html(destination, output_directory, spec.title)
    finally:
        if previous_requirement is None:
            os.environ.pop("MOC_ENV_REQUIRE_REDACTION", None)
        else:
            os.environ["MOC_ENV_REQUIRE_REDACTION"] = previous_requirement

    if failures:
        raise ReportSetError(
            "report rendering failed: " + ", ".join(sorted(failures))
        )

    manifest = {
        "generated_at": (clock or _now)().astimezone(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "moc_env_ref": moc_env_ref or report_set.moc_env_ref,
        "sources": _source_refs(refs),
        "redaction": {
            "mode": "keyed-pseudonyms",
            "key_fingerprint": fingerprint,
        },
        "reports": rendered,
    }
    (output_directory / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    (output_directory / "index.html").write_text(
        render_index(report_set, manifest, html=html), encoding="utf-8"
    )
    return manifest


def _source_refs(refs: Iterable[str]) -> dict[str, str]:
    sources: dict[str, str] = {}
    for value in refs:
        repository, separator, ref = value.partition("=")
        if separator and repository and ref:
            sources[repository] = ref
    return sources


def _render_html(markdown_path: Path, output_directory: Path, title: str) -> None:
    script = Path(__file__).resolve().parent.parent.parent / "tools" / "md2html.sh"
    if shutil.which("pandoc") is None:
        raise ReportSetError("--html needs pandoc on PATH")
    subprocess.run(
        [
            "bash",
            str(script),
            str(markdown_path),
            str(markdown_path.with_suffix(".html")),
            title,
        ],
        check=True,
        cwd=script.parent.parent,
    )


def render_index(report_set: ReportSet, manifest: dict[str, Any], *, html: bool) -> str:
    rows = []
    for report in manifest["reports"]:
        markdown = html_module.escape(report["file"])
        link = markdown
        links = [f'<a href="{link}">Markdown</a>']
        html_file = Path(report["file"]).with_suffix(".html").name
        if html:
            links.insert(0, f'<a href="{html_module.escape(html_file)}">HTML</a>')
        rows.append(
            "<tr>"
            f"<td><strong>{html_module.escape(report['title'])}</strong><br>"
            f"<span class=\"muted\">{html_module.escape(report['id'])}</span></td>"
            f"<td>{', '.join(links)}</td>"
            f"<td>{html_module.escape(report['status'])}</td>"
            "</tr>"
        )
    sources = ", ".join(
        f"{html_module.escape(repository)} @ {html_module.escape(ref[:12])}"
        for repository, ref in sorted(manifest["sources"].items())
    ) or "not pinned"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html_module.escape(report_set.index_title)}</title>
<style>
body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  max-width: 960px; margin: 2rem auto; padding: 0 1rem; line-height: 1.5; }}
table {{ border-collapse: collapse; width: 100%; }}
th, td {{ text-align: left; padding: .6rem; border-bottom: 1px solid #d0d7de; }}
.muted {{ color: #59636e; font-size: .9em; }}
code {{ background: #f6f8fa; padding: .1rem .3rem; border-radius: 4px; }}
</style>
</head>
<body>
<h1>{html_module.escape(report_set.index_title)}</h1>
<p>Generated <code>{html_module.escape(manifest['generated_at'])}</code> from
<code>{html_module.escape(str(manifest.get('moc_env_ref') or 'unknown moc-env ref'))}</code>.</p>
<p>Sources: {sources}</p>
<p class="muted">Identifiers are redacted with stable keyed pseudonyms
(key {html_module.escape(manifest['redaction']['key_fingerprint'])}).</p>
<table>
<thead><tr><th>Report</th><th>Download</th><th>Status</th></tr></thead>
<tbody>
{chr(10).join(rows)}
</tbody>
</table>
</body>
</html>
"""
