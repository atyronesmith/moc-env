#!/usr/bin/env python3
"""Fail when published report files still contain raw identifiers."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from moc_env.redaction import find_identifiers  # noqa: E402


TEXT_SUFFIXES = {
    ".csv",
    ".htm",
    ".html",
    ".json",
    ".md",
    ".markdown",
    ".txt",
    ".yaml",
    ".yml",
}


def iter_report_files(paths: list[str]):
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            for candidate in sorted(path.rglob("*")):
                if candidate.is_file() and candidate.suffix.lower() in TEXT_SUFFIXES:
                    yield candidate
        elif path.is_file():
            yield path
        else:
            raise FileNotFoundError(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Scan rendered reports for raw IP and MAC addresses, node names, "
            "and personal identifiers before publishing."
        )
    )
    parser.add_argument(
        "paths",
        nargs="+",
        metavar="PATH",
        help="Report file or directory to scan",
    )
    parser.add_argument(
        "--term",
        action="append",
        default=[],
        metavar="TERM",
        help="Additional literal identifier that must not appear (repeatable)",
    )
    args = parser.parse_args(argv)

    count = 0
    for path in iter_report_files(args.paths):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"check-redaction: could not read {path}: {exc}", file=sys.stderr)
            return 2
        for finding in find_identifiers(text, terms=args.term):
            line, column = finding.location(text)
            print(f"{path}:{line}:{column}: {finding.kind}: {finding.value}")
            count += 1
    if count:
        print(f"check-redaction: {count} raw identifier(s) found", file=sys.stderr)
        return 1
    print("check-redaction: no raw identifiers found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
