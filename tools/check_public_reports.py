#!/usr/bin/env python3
"""Fail when a public report contains cluster-command instructions.

Published reports must describe repository configuration only. Chart-value
notes sometimes carry runbook commands such as ``oc get pvc``; those belong in
an operator runbook, not on the public report site.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path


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

CLUSTER_COMMAND = re.compile(
    r"(?<![\w.-])(?:oc|kubectl)\s+"
    r"(?:get|describe|apply|create|delete|patch|replace|edit|exec|rsh|cp|"
    r"logs|rollout|scale|debug|port-forward|auth|config|login|logout|whoami|"
    r"project|new-project|adm|expose|set|annotate|label|process|new-app|"
    r"start-build|policy|idp|observe|status|version|api-resources|explain)\b"
    r"|(?<![\w.-])openshift-install\b"
)
CLUSTER_FLAGS = re.compile(r"(?<![\w.-])(?:oc|kubectl)\s+--?[A-Za-z]")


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


def find_cluster_commands(text: str) -> list[tuple[int, int, str]]:
    findings: list[tuple[int, int, str]] = []
    seen: set[int] = set()
    for pattern in (CLUSTER_COMMAND, CLUSTER_FLAGS):
        for match in pattern.finditer(text):
            start = match.start()
            if start in seen:
                continue
            seen.add(start)
            line = text.count("\n", 0, start) + 1
            column = start - text.rfind("\n", 0, start)
            findings.append((line, column, match.group(0)))
    return sorted(findings)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Fail when a public report contains oc, kubectl, or "
            "openshift-install commands."
        )
    )
    parser.add_argument("paths", nargs="+", metavar="PATH", help="Report file or directory")
    args = parser.parse_args(argv)

    count = 0
    for path in iter_report_files(args.paths):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"check-public-reports: could not read {path}: {exc}", file=sys.stderr)
            return 2
        for line, column, value in find_cluster_commands(text):
            print(f"{path}:{line}:{column}: cluster command: {value}")
            count += 1
    if count:
        print(
            f"check-public-reports: {count} cluster-command instruction(s) found",
            file=sys.stderr,
        )
        return 1
    print("check-public-reports: no cluster commands found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
