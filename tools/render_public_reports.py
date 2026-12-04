#!/usr/bin/env python3
"""Render and publish-ready report set from a YAML configuration."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from moc_env.public_reports import (  # noqa: E402
    ReportSetError,
    load_report_set,
    render_report_set,
)
from moc_env.redaction import RedactionError, key_fingerprint, load_key  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Render a redacted, publish-ready set of moc-env reports."
    )
    parser.add_argument("config", help="Path to the report-set YAML file")
    parser.add_argument(
        "--output",
        default="site",
        help="Directory for Markdown, HTML, manifest.json, and index.html (default: site)",
    )
    parser.add_argument(
        "--ref",
        action="append",
        default=[],
        metavar="REPO=REF",
        help="Pin a source repository, for example --ref oac-apps=<sha> (repeatable)",
    )
    parser.add_argument(
        "--moc-env-ref",
        help="moc-env tag or commit to record in the manifest (default: report-set value)",
    )
    parser.add_argument(
        "--redact-key-file",
        metavar="PATH",
        help="Read the redaction key from a file instead of MOC_ENV_REDACTION_KEY",
    )
    parser.add_argument("--html", action="store_true", help="Also render HTML with tools/md2html.sh")
    parser.add_argument(
        "--fingerprint",
        action="store_true",
        help="Print the redaction key fingerprint and exit",
    )
    parser.add_argument("--verbose", action="store_true", help="Print one line per report")
    args = parser.parse_args(argv)

    try:
        if args.fingerprint:
            print(key_fingerprint(load_key(key_file=args.redact_key_file)))
            return 0
        report_set = load_report_set(Path(args.config))
        manifest = render_report_set(
            report_set,
            Path(args.output),
            refs=args.ref,
            key_file=args.redact_key_file,
            moc_env_ref=args.moc_env_ref,
            html=args.html,
            verbose=args.verbose,
        )
    except (OSError, ReportSetError, RedactionError, subprocess.CalledProcessError) as exc:
        print(f"render-public-reports: {exc}", file=sys.stderr)
        return 2
    print(
        f"render-public-reports: wrote {len(manifest['reports'])} report(s) "
        f"to {args.output}"
    )
    return 0
if __name__ == "__main__":
    raise SystemExit(main())
