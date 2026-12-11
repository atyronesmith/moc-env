"""The `targets` command: show which clusters this login can reach."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .checks import list_environments
from .cli_support import (add_credential_arguments, add_format_argument, add_output,
                        print_unknown_environment, resolve_output_format, write_output)
from .completion import mark_environment_argument
from .github import GitHubError, RateLimitError
from .report import REPORT_TEXT_WIDTH, report_text_width
from .targets import TargetsError, load_targets, probe_all, targets_path
from .text_table import append_text_table


def configure_targets(parser: argparse.ArgumentParser) -> None:
    mark_environment_argument(parser.add_argument(
        "environment", nargs="?", help="Limit to one environment, such as oac-prod"))
    parser.add_argument("--template", action="store_true",
                        help="Print a targets file skeleton for the listed clusters and run no oc")
    add_format_argument(parser, ("text", "json"))
    add_output(parser, "Write the report to this file instead of stdout", infers_format=True)
    add_credential_arguments(parser)


def render_template(rows: list[dict[str, Any]]) -> str:
    lines = [
        "# moc-env targets: map each cluster to the oc context that reaches it.",
        "# List contexts with: oc config get-contexts -o name",
        "# Only `context` is allowed per cluster; never store tokens or credentials here.",
        "# Uncomment and fill in the clusters you can reach; this file is valid (and empty) as printed.",
        "clusters:",
    ]
    for row in rows:
        lines.extend([f"  # {row['cluster']}:", "  #   context: CONTEXT"])
    return "\n".join(lines) + "\n"


def render_text(results: list[dict[str, Any]], path: Any, width: int) -> str:
    lines = [f"Fleet targets ({path})"]
    rows = [[r["cluster"], r["type"], r["context"] or "-", r["state"], r["user"] or "-",
            r["api_host"] or "-", r["identity"] or "-"] for r in results]
    append_text_table(lines, ["Cluster", "Type", "Context", "State", "User", "API host", "Identity"],
                    rows, max_width=width)
    notes = [f"  {r['cluster']}: {r['reason']}" for r in results
            if r["reason"] and r["state"] != "unmapped"]
    if notes:
        lines.extend(["Notes:", *notes, ""])
    unmapped = sum(r["state"] == "unmapped" for r in results)
    if unmapped:
        lines.append(f"{unmapped} cluster{'s' if unmapped != 1 else ''} unmapped; "
                    "run `moc-env targets --template` for a targets file skeleton.")
    return "\n".join(lines).rstrip() + "\n"


def targets_handler(args: argparse.Namespace, **context: Any) -> int:
    from .cli import _new_github_client, _resolve_github_token

    args.format = resolve_output_format(args, default="text", supported=("text", "json"))
    try:
        client = _new_github_client(args, _resolve_github_token(args))
        rows = list_environments(client, context.get("registry"))
        if args.environment:
            known = sorted({row["environment"] for row in rows})
            if args.environment not in known:
                print_unknown_environment(args.environment, known)
                return 2
            rows = [row for row in rows if row["environment"] == args.environment]
        if args.template:
            return write_output(args, render_template(rows), "targets template")
        results = probe_all(rows, load_targets(), client)
    except (GitHubError, RateLimitError, TargetsError) as exc:
        print(f"moc-env: {exc}", file=sys.stderr)
        return 2
    rendered = (json.dumps(results, indent=2, sort_keys=True) + "\n" if args.format == "json" else
                render_text(results, targets_path(),
                            REPORT_TEXT_WIDTH if args.output else report_text_width(default=REPORT_TEXT_WIDTH)))
    code = write_output(args, rendered, f"{args.format} targets report")
    failed = any(r["state"] in ("not-logged-in", "unreachable") or r["identity"] == "mismatch"
                for r in results)
    return code or int(failed)
