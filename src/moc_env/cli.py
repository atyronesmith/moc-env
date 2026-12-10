"""Command-line entry point."""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from .checks import Clock, StatusChecker, list_environments, with_estimated_access
from .chart_reference import missing_description_warnings
from .chart_page import render_chart_page
from .charts import (
    ChartInventoryError,
    collect_chart_inventory,
    render_chart_inventory,
)
from .chart_values import documentation_directory, load_chart_values_manual, render_chart_values_markdown
from .chart_value_discovery import build_discovery_report, render_discovery_json, render_discovery_markdown, render_discovery_text
from .credentials import CredentialError, CredentialResolver  # noqa: F401
from .completion import (
    COMMANDS,
    ENVIRONMENT_COMPLETION,
    FILE_COMPLETION,
    WORKLOAD_COMPLETION,
    argument_completion,
    bash_completion_script,
    command_help_epilog,
    command_option_strings,
    command_parser,
    mark_environment_argument,
    mark_file_argument,
    mark_workload_argument,
    option_action,
    positional_actions,
    positional_index,
    zsh_completion_script,
)
from .doc_catalog import DocumentCatalogError, load_catalog_sources, refresh_document_catalog, render_catalog_refresh_json, render_catalog_refresh_text
from .environment_cache import read_environment_cache, write_environment_cache
from .github import GitHubClient as ApiGitHubClient, GitHubError, RateLimitError
from .github_tarball import DownloadError, new_github_client as GitHubClient, selected_backend
from .local_repository import LocalGitHubClient
from .model import Environment
from .live_cli import configure_capture, configure_verify, capture_handler, verify_handler
from .observed import discover_workload_clusters, read_chart_values_reference_observation
from .registry import DEFAULT_REGISTRY_PATH, EnvironmentRegistry, RegistryError
from .repositories import status_request_urls
from .report import (
    REPORT_LIST_TEXT_WIDTH,
    REPORT_TEXT_WIDTH,
    render_environment_list_json,
    render_environment_list_text,
    render_json,
    render_markdown,
    render_text,
    report_text_width,
)
from .cli_support import (
    ProgressReporter,
    _print_unauthenticated_warning,
    add_credential_arguments,
    add_format_argument,
    add_output,
    add_redaction_arguments,
    configure_diff,
    configure_status,
    diff_handler,
    print_unknown_environment,
    resolve_github_token,
    resolve_output_format,
    resolve_workload_argument,
    sanitize_command,
    write_output,
)

Handler = Callable[..., int]

_add_credential_arguments = add_credential_arguments
_add_output = add_output
_configure_status = configure_status


def _add_report_arguments(
    parser: argparse.ArgumentParser,
    *,
    no_prs: bool = False,
    credentials: bool = False,
    output_help: str = "Write the report to this file instead of stdout",
    formats: tuple[str, ...] = ("text", "json", "markdown"),
) -> None:
    add_format_argument(parser, formats)
    _add_output(parser, output_help, infers_format=True)
    if no_prs:
        parser.add_argument("--no-prs", action="store_true", help="Do not inspect pull requests")
    if credentials:
        _add_credential_arguments(parser)


def _configure_list(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--format", choices=("text", "json"), default="text", help="Output format")
    _add_credential_arguments(parser)
    add_redaction_arguments(parser)


def _configure_completion(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("shell", choices=("bash", "zsh"), help="Shell for which to print a completion script")


def _configure_document_values(parser: argparse.ArgumentParser) -> None:
    _add_output(parser, "Write the Markdown guide to this file instead of stdout")
    _add_credential_arguments(parser)


def _configure_refresh_doc_catalog(parser: argparse.ArgumentParser) -> None:
    mark_file_argument(parser.add_argument("--repository-root", default="../MOC", help="Directory containing local MOC repository clones (default: ../MOC)"))
    mark_file_argument(parser.add_argument("--cache-root", default=".cache/doc-catalog", help="Local documentation cache directory (default: .cache/doc-catalog)"))
    _add_report_arguments(parser, formats=("text", "json"), output_help="Write the refresh report to this file instead of stdout")


def _configure_discover_values(parser: argparse.ArgumentParser) -> None:
    mark_file_argument(parser.add_argument("--repository-root", default="../MOC", help="Directory containing local MOC repository clones (default: ../MOC)"))
    mark_file_argument(parser.add_argument("--cache-root", default=".cache/doc-catalog", help="Local documentation cache directory (default: .cache/doc-catalog)"))
    _add_report_arguments(
        parser,
        formats=("markdown", "text", "json"),
        output_help="Write the discovery report to this file instead of stdout",
    )


def _configure_charts(parser: argparse.ArgumentParser) -> None:
    mark_environment_argument(
        parser.add_argument(
            "environment",
            nargs="?",
            help="Environment name, such as bu-ist-demo; omit it for deployment hubs and workload clusters",
        )
    )
    parser.add_argument(
        "--all-clusters",
        action="store_true",
        help="Include test clusters when no environment is named",
    )
    mark_workload_argument(
        parser.add_argument(
            "--workload",
            help="Workload name, such as workload0 or bu-ist-demo-workload0",
        )
    )
    parser.add_argument(
        "--view",
        choices=("summary", "cluster", "reference", "overrides", "page"),
        default="summary",
        help="Feature summary tables, one section per cluster, the chart reference, per-cluster value overrides, or one Markdown page combining all three (default: summary)",
    )
    parser.add_argument(
        "--chart",
        action="append",
        default=[],
        metavar="NAME",
        help="Limit the reference and overrides views to the named chart; repeatable",
    )
    add_format_argument(parser, ("text", "markdown", "json"))
    parser.add_argument(
        "--ref",
        action="append",
        default=[],
        metavar="REPO=REF",
        help="Read oac-apps at a branch or pull-request head, for example --ref oac-apps=pull/246/head",
    )
    parser.add_argument(
        "--local",
        action="append",
        default=[],
        metavar="REPO=PATH",
        help="Read oac-apps from a checkout on disk without network access, for example --local oac-apps=../oac-apps",
    )
    add_credential_arguments(parser)
    add_output(
        parser,
        "Write the rendered chart inventory to this file instead of stdout",
        infers_format=True,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="moc-env",
        description="Report and manage CCI-MOC environment configuration state from public GitHub repositories",
        epilog=command_help_epilog(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    commands: dict[str, tuple[str, Callable[[argparse.ArgumentParser], None], Handler]] = {
        "capture-live": ("Capture read-only live JSON with an existing oc session", configure_capture, capture_handler),
        "verify-live": ("Compare repository declarations with an offline live snapshot", configure_verify, verify_handler),
        "status": ("Report combined hub and workload repository configuration state", _configure_status, _status_handler),
        "diff": ("Compare repository configuration state for two environments", configure_diff, _diff_handler),
        "status-hub": ("Report hub-cluster repository configuration state", _configure_status, _status_handler),
        "status-workload": ("Report workload-cluster repository configuration state", _configure_status, _status_handler),
        "charts": ("Print which charts each hub and workload cluster receives from oac-apps", _configure_charts, _charts_handler),
        "list": ("List environment names that can be passed to moc-env", _configure_list, _list_handler),
        "completion": ("Print a bash or zsh completion script", _configure_completion, _completion_handler),
        "document-values": ("Generate an environment-independent Markdown guide to hub and workload chart values", _configure_document_values, _document_values_handler),
        "refresh-doc-catalog": ("Refresh the local documentation catalog from local Git clones", _configure_refresh_doc_catalog, _refresh_doc_catalog_handler),
        "discover-values": ("Compare local oac-apps chart values with manual documentation", _configure_discover_values, _discover_values_handler),
    }
    for name, (description, configure, handler) in commands.items():
        command_parser = subparsers.add_parser(name, description=description, help=description)
        configure(command_parser)
        if name == "status-workload":
            mark_workload_argument(
                command_parser.add_argument("--workload", help="Workload name, such as workload1 or oac-dev-workload1")
            )
        command_parser.set_defaults(handler=handler)
    return parser


def build_parser() -> argparse.ArgumentParser:
    return _build_parser()


def build_list_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="moc-env list", description="List environment names that can be passed to moc-env")
    _configure_list(parser)
    return parser


def _resolve_github_token(args: argparse.Namespace) -> str | None:
    return resolve_github_token(args)


def _new_github_client(args: argparse.Namespace, github_token: str | None, refs: dict[str, str] | None = None) -> ApiGitHubClient:
    client = GitHubClient(
        token=github_token,
        timeout=args.timeout,
        refs=refs,
        offline=args.offline,
        refresh=args.refresh,
    )
    if github_token is None:
        client.on_response = _print_unauthenticated_warning
    return client


def _completion_handler(args: argparse.Namespace, **_context: Any) -> int:
    print(bash_completion_script() if args.shell == "bash" else zsh_completion_script(), end="")
    return 0


def _text_output_width(
    args: argparse.Namespace,
    *,
    default: int = REPORT_TEXT_WIDTH,
) -> int:
    if getattr(args, "output", None):
        return default
    return report_text_width(default=default)


def _list_handler(args: argparse.Namespace, **_context: Any) -> int:
    client = _new_github_client(args, _resolve_github_token(args))
    try:
        environments = list_environments(client, _context.get("registry"))
        environments = with_estimated_access(client, environments)
    except (GitHubError, RateLimitError) as exc:
        print(f"moc-env: {exc}", file=sys.stderr)
        return 2
    try:
        write_environment_cache(environments)
    except OSError as exc:
        print(f"moc-env: could not write environment cache: {exc}", file=sys.stderr)
    rendered = (
        render_environment_list_json(environments)
        if args.format == "json"
        else render_environment_list_text(
            environments,
            width=_text_output_width(args, default=REPORT_LIST_TEXT_WIDTH),
        )
    )
    return write_output(args, rendered, f"{args.format} environment list", source=environments)


def _refresh_doc_catalog_handler(args: argparse.Namespace, **_context: Any) -> int:
    args.format = resolve_output_format(
        args, default="text", supported=("text", "json")
    )
    try:
        report = refresh_document_catalog(
            load_catalog_sources(documentation_directory() / "sources.yaml"),
            Path(args.repository_root),
            Path(args.cache_root),
        )
    except DocumentCatalogError as exc:
        print(f"moc-env: {exc}", file=sys.stderr)
        return 2
    rendered = render_catalog_refresh_json(report) if args.format == "json" else render_catalog_refresh_text(report)
    return write_output(args, rendered, f"{args.format} catalog refresh report")


def _discover_values_handler(args: argparse.Namespace, **_context: Any) -> int:
    args.format = resolve_output_format(
        args, default="markdown", supported=("text", "json", "markdown")
    )
    try:
        report = build_discovery_report(
            load_chart_values_manual(),
            Path(args.repository_root) / "oac-apps",
            Path(args.cache_root),
        )
    except (OSError, ValueError) as exc:
        print(f"moc-env: {exc}", file=sys.stderr)
        return 2
    if args.format == "json":
        rendered = render_discovery_json(report)
    elif args.format == "text":
        rendered = render_discovery_text(report)
    else:
        rendered = render_discovery_markdown(report)
    return write_output(args, rendered, f"{args.format} discovery report")


def _document_values_handler(args: argparse.Namespace, **_context: Any) -> int:
    client = _new_github_client(args, _resolve_github_token(args))
    try:
        observation = read_chart_values_reference_observation(client, progress=ProgressReporter())
        rendered = render_chart_values_markdown(observation)
    except (GitHubError, RateLimitError) as exc:
        ProgressReporter.clear_all()
        print(f"moc-env: {exc}", file=sys.stderr)
        return 2
    return write_output(args, rendered, "chart-values reference")


def _charts_handler(
    args: argparse.Namespace,
    registry: EnvironmentRegistry,
    *,
    arguments: list[str] | None = None,
    **_context: Any,
) -> int:
    default_format = (
        "markdown" if args.view in {"reference", "page"} else "text"
    )
    args.format = resolve_output_format(
        args,
        default=default_format,
        supported=("text", "json", "markdown"),
    )
    if args.view == "page":
        if args.chart:
            print(
                "moc-env: --chart cannot be used with --view page",
                file=sys.stderr,
            )
            return 2
        if args.workload:
            print(
                "moc-env: --workload cannot be used with --view page",
                file=sys.stderr,
            )
            return 2
        if args.format != "markdown":
            print(
                "moc-env: --view page only supports Markdown output; use "
                "--format markdown or omit --format",
                file=sys.stderr,
            )
            return 2
    repository_refs: dict[str, str] = {}
    for repository_ref in args.ref:
        repository, separator, ref = repository_ref.partition("=")
        if not separator or not repository or not ref:
            args.parser.error("--ref must have the form REPO=REF")
        repository_refs[f"CCI-MOC/{repository}"] = ref
    local_repositories: dict[str, str] = {}
    for local_repository in getattr(args, "local", []):
        repository, separator, path = local_repository.partition("=")
        if not separator or not repository or not path:
            args.parser.error("--local must have the form REPO=PATH")
        repository_name = f"CCI-MOC/{repository}"
        if repository_name in repository_refs:
            print(
                f"moc-env: {repository} cannot be named in both --local and --ref",
                file=sys.stderr,
            )
            return 2
        local_repositories[repository_name] = path
    for path in local_repositories.values():
        local_path = Path(path)
        if not local_path.exists():
            print(
                f"moc-env: local repository path does not exist: {path}",
                file=sys.stderr,
            )
            return 2
        if not local_path.is_dir():
            print(
                f"moc-env: local repository path is not a directory: {path}",
                file=sys.stderr,
            )
            return 2
    client: ApiGitHubClient
    if local_repositories:
        # A local oac-apps read never consults GitHub, so no token is resolved.
        client = LocalGitHubClient(local_repositories, refs=repository_refs)
    else:
        client = _new_github_client(
            args, _resolve_github_token(args), repository_refs
        )
    output_format = args.format
    try:
        inventory = collect_chart_inventory(
            client,
            environment=args.environment,
            workload=args.workload,
            progress=ProgressReporter(),
            include_reference=args.view in {"reference", "page"},
            include_overrides=args.view in {"overrides", "page"},
            charts=args.chart,
            deployment_patterns=registry.deployment_hub_patterns,
            all_clusters=args.all_clusters,
            test_clusters=registry.test_clusters,
        )
    except (ChartInventoryError, RegistryError) as exc:
        ProgressReporter.clear_all()
        print(f"moc-env: {exc}", file=sys.stderr)
        return 2
    except (GitHubError, RateLimitError) as exc:
        ProgressReporter.clear_all()
        print(f"moc-env: {exc}", file=sys.stderr)
        return 2
    rendered = (
        render_chart_page(inventory)
        if args.view == "page"
        else render_chart_inventory(
            inventory,
            view=args.view,
            format=output_format,
            charts=args.chart,
            command=arguments or (),
        )
    )
    exit_code = write_output(
        args, rendered, f"{output_format} chart inventory"
    )
    if exit_code:
        return exit_code
    if args.view == "reference" and inventory.reference is not None:
        for line in missing_description_warnings(
            inventory.reference, args.chart
        ):
            print(line, file=sys.stderr)
    return 1 if inventory.has_errors or inventory.unrecognized else 0


def _status_handler(
    args: argparse.Namespace,
    registry: EnvironmentRegistry,
    clock: Clock | None,
    arguments: list[str],
) -> int:
    args.format = resolve_output_format(
        args, default="text", supported=("text", "json", "markdown")
    )
    if args.environment is None:
        if args.format == "markdown":
            args.parser.error("--format markdown requires an environment name")
        return _list_handler(args)
    issue_number = args.issue if args.issue is not None else registry.issue(args.environment)
    environment = Environment(name=args.environment, issue_number=issue_number)
    repository_refs: dict[str, str] = {}
    for repository_ref in args.ref:
        repository, separator, ref = repository_ref.partition("=")
        if not separator or not repository or not ref:
            args.parser.error("--ref must have the form REPO=REF")
        repository_refs[f"CCI-MOC/{repository}"] = ref
    client = _new_github_client(args, _resolve_github_token(args), repository_refs)
    include_prs = args.prs or (client.authenticated and not args.no_prs)
    candidate_urls = status_request_urls(client, issue_number)
    # Optional PR discovery must not prevent the configuration report merely
    # because its speculative request budget exceeds the remaining quota.
    estimated_calls = len(candidate_urls)
    try:
        client.reserve_quota(estimated_calls, candidate_urls)
        rows = list_environments(client, registry)
        known_names = sorted({row["environment"] for row in rows if row["type"] == "hub"})
        workload_clusters = list(discover_workload_clusters(client, environment))
    except (GitHubError, RateLimitError) as exc:
        print(f"moc-env: {exc}", file=sys.stderr)
        return 2
    if args.environment not in known_names:
        if args.issue is not None:
            print("moc-env: warning: environment is not in the oac-infra inventory; continuing with the supplied MOC issue", file=sys.stderr)
        else:
            print_unknown_environment(args.environment, known_names)
            return 2
    selected_workload = None
    if getattr(args, "workload", None) is not None:
        try:
            selected_workload = resolve_workload_argument(args.environment, args.workload, workload_clusters)
        except ValueError:
            return 2
    else:
        workload_clusters = [cluster for cluster in workload_clusters if cluster not in registry.test_clusters]
    environment = Environment(name=args.environment, issue_number=issue_number, workload_clusters=tuple(workload_clusters))
    checker = StatusChecker(
        client=client,
        include_prs=include_prs,
        progress=ProgressReporter(args.verbose),
        registry=registry,
        command=sanitize_command(arguments),
        clock=clock,
    )
    try:
        if args.command == "status":
            report = checker.run(environment)
        elif args.command == "status-hub":
            report = checker.run_hub(environment)
        else:
            report = checker.run_workload(environment, workload=selected_workload)
    except (CredentialError, GitHubError) as exc:
        ProgressReporter.clear_all()
        print(f"moc-env: {exc}", file=sys.stderr)
        return 2
    report = replace(
        report,
        pull_requests_skipped=not include_prs,
        pull_requests_skip_reason=(
            "skipped (--no-prs)"
            if args.no_prs
            else "skipped because this run is unauthenticated; use --prs to inspect them"
            if not include_prs
            else None
        ),
    )
    if report.rate_limited:
        print(
            "moc-env: GitHub API rate limit was hit; unread checks are unknown",
            file=sys.stderr,
        )
    report_dict = report.to_dict()
    if args.format == "json":
        rendered = render_json(report_dict)
    elif args.format == "markdown":
        rendered = render_markdown(
            report_dict, redact=bool(getattr(args, "redact", False))
        )
    else:
        rendered = render_text(
            report_dict,
            details=args.details,
            width=_text_output_width(args),
        )
    exit_code = write_output(args, rendered, f"{args.format} report", source=report_dict)
    if exit_code:
        return exit_code
    if report.rate_limited:
        return 2
    return _fail_on_exit(report, args.fail_on)


def _fail_on_exit(report: Any, fail_on: str) -> int:
    """Return the ``--fail-on`` exit code, ignoring deferred checks.

    Deferred checks are excluded from the report state and severity counts, so
    they must not turn a "no gaps" run into exit 1.
    """

    active = [check for check in report.checks if not check.deferred]
    if fail_on == "blocking" and any(
        check.severity == "blocking" for check in active
    ):
        return 1
    if fail_on == "advisory" and any(
        check.severity in {"blocking", "advisory"} for check in active
    ):
        return 1
    return 0


def _diff_handler(
    args: argparse.Namespace,
    registry: EnvironmentRegistry,
    clock: Clock | None,
    arguments: list[str],
) -> int:
    try:
        return diff_handler(args, registry, clock, arguments, client_factory=GitHubClient,
                            token_resolver=_resolve_github_token)
    except GitHubError as exc:
        print(f"moc-env: {exc}", file=sys.stderr)
        return 2


def _environment_completion_values(mode: str) -> list[str]:
    clusters = read_environment_cache()
    if not clusters:
        try:
            clusters = list_environments(GitHubClient(token=os.environ.get("GITHUB_TOKEN")))
            write_environment_cache(clusters)
        except (GitHubError, RateLimitError, OSError):
            clusters = []
    key = "environment" if mode == "environment" else "cluster"
    if mode == "environment":
        return sorted({cluster[key] for cluster in clusters if isinstance(cluster.get(key), str)})
    return sorted(cluster[key] for cluster in clusters if cluster.get("type") == "workload" and isinstance(cluster.get(key), str))


def _complete_environment(arguments: list[str]) -> int:
    prefix = arguments[1] if len(arguments) > 1 else ""
    mode = arguments[2] if len(arguments) > 2 else "environment"
    if mode not in {"environment", "workload"}:
        print("moc-env: unknown completion mode", file=sys.stderr)
        return 2
    values = _environment_completion_values(mode)
    for value in values:
        if value.startswith(prefix):
            print(value)
    return 0


def _completion_command_parser(arguments: list[str], mode: str) -> tuple[argparse.ArgumentParser | None, int]:
    command = arguments[1] if len(arguments) > 1 else ""
    parser = command_parser(_build_parser(), command)
    if parser is None:
        print(f"moc-env: unknown completion command for {mode}: {command}", file=sys.stderr)
        return None, 2
    return parser, 0


def _complete_options(arguments: list[str]) -> int:
    parser, exit_code = _completion_command_parser(arguments, "__complete-options")
    if parser is None:
        return exit_code
    prefix = arguments[2] if len(arguments) > 2 else ""
    for option in command_option_strings(parser):
        if option.startswith(prefix):
            print(option)
    return 0


def _complete_option(arguments: list[str]) -> int:
    parser, exit_code = _completion_command_parser(arguments, "__complete-option")
    if parser is None:
        return exit_code
    option = arguments[2] if len(arguments) > 2 else ""
    prefix = arguments[3] if len(arguments) > 3 else ""
    action = option_action(parser, option)
    completion = argument_completion(action) if action is not None else None
    if completion == FILE_COMPLETION:
        # The shell completes a filesystem path for this value.
        return 4
    if action is None or action.nargs == 0:
        # The shell treats a non-zero status as "not an option value" and keeps
        # completing positional arguments or files.
        return 3
    if completion == ENVIRONMENT_COMPLETION:
        values = _environment_completion_values("environment")
    elif completion == WORKLOAD_COMPLETION:
        values = _environment_completion_values("workload")
    else:
        values = [str(choice) for choice in action.choices or ()]
    for value in values:
        if value.startswith(prefix):
            print(value)
    return 0


def _complete_positional(arguments: list[str]) -> int:
    parser, exit_code = _completion_command_parser(arguments, "__complete-positional")
    if parser is None:
        return exit_code
    try:
        cword = int(arguments[2])
    except (IndexError, ValueError):
        print("moc-env: invalid completion position", file=sys.stderr)
        return 2
    words = arguments[3:]
    tokens = words[2:cword] if cword > 2 else []
    positionals = positional_actions(parser)
    index = positional_index(parser, tokens)
    if index >= len(positionals):
        return 3
    action = positionals[index]
    prefix = words[cword] if cword < len(words) else ""
    completion = argument_completion(action)
    if completion == FILE_COMPLETION:
        return 4
    if completion == ENVIRONMENT_COMPLETION:
        values = _environment_completion_values("environment")
    elif completion == WORKLOAD_COMPLETION:
        values = _environment_completion_values("workload")
    elif action.choices:
        values = [str(choice) for choice in action.choices]
    else:
        return 3
    for value in values:
        if value.startswith(prefix):
            print(value)
    return 0


def main(argv: list[str] | None = None, clock: Clock | None = None) -> int:
    from .github import run_clients

    clients: list[ApiGitHubClient] = []
    token = run_clients.set(clients)
    backend_token = selected_backend.set("tarball")
    try:
        return _main(argv, clock)
    except DownloadError as exc:
        print(f"moc-env: {exc}", file=sys.stderr)
        return 2
    finally:
        run_clients.reset(token)
        selected_backend.reset(backend_token)
        if clients:
            arguments = argv if argv is not None else sys.argv[1:]
            if "--verbose" in arguments:
                endpoints = [
                    endpoint
                    for client in clients
                    for endpoint in client.counted_endpoints
                ]
                if endpoints:
                    print(
                        "GitHub API quota-counted endpoints:",
                        file=sys.stderr,
                    )
                    for endpoint in endpoints:
                        print(f"  GET {endpoint}", file=sys.stderr)
            print(
                f"GitHub API: {sum(c.requests_made for c in clients)} requests, "
                f"{sum(c.api_calls_used for c in clients)} counted against quota, "
                f"{sum(c.cache_hits for c in clients)} from cache"
                + (
                    f"; backend {getattr(clients[0], 'backend_name')}: "
                    f"{sum(getattr(c, 'tarball_downloads', 0) for c in clients)} tarball downloads, "
                    f"{sum(getattr(c, 'cached_trees', 0) for c in clients)} cached trees"
                    if hasattr(clients[0], "backend_name") else ""
                ),
                file=sys.stderr,
            )
            fetched = sum(c.pr_files_fetched for c in clients)
            reused = sum(c.pr_files_reused for c in clients)
            if fetched or reused:
                print(f"PR file lists: {fetched} fetched, {reused} reused", file=sys.stderr)


def _main(argv: list[str] | None = None, clock: Clock | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    try:
        registry = EnvironmentRegistry.load(DEFAULT_REGISTRY_PATH)
    except RegistryError as exc:
        print(f"moc-env: {exc}", file=sys.stderr)
        return 2
    if not arguments:
        print(_build_parser().format_help(), end="")
        return 0
    if arguments[0] == "__complete-environment":
        return _complete_environment(arguments)
    if arguments[0] == "__complete-options":
        return _complete_options(arguments)
    if arguments[0] == "__complete-option":
        return _complete_option(arguments)
    if arguments[0] == "__complete-positional":
        return _complete_positional(arguments)
    if arguments[0] in {"-h", "--help"}:
        print(_build_parser().format_help(), end="")
        return 0
    if arguments[0] not in COMMANDS:
        print(f"moc-env: unknown command: {arguments[0]}", file=sys.stderr)
        print(command_help_epilog(), file=sys.stderr)
        return 2
    parser = _build_parser()
    args = parser.parse_args(arguments)
    selected_backend.set(getattr(args, "backend", "tarball"))
    args.parser = parser
    return args.handler(args, registry=registry, clock=clock, arguments=arguments)


if __name__ == "__main__":
    raise SystemExit(main())
