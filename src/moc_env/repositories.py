"""Canonical repository inventory and status-read request shape."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from .registry import RegistryError, load_repositories

if TYPE_CHECKING:
    from .github import GitHubClient

# Repository names come from the ``repositories`` section of the configuration
# file (``$MOC_ENV_CONFIG`` or the packaged data/environments.yaml).
try:
    REPOSITORIES = load_repositories()
except RegistryError as exc:
    print(f"moc-env: {exc}", file=sys.stderr)
    raise SystemExit(2) from exc

OAC_INFRA_REPOSITORY = REPOSITORIES["infra"]
OAC_APPS_REPOSITORY = REPOSITORIES["apps"]
MOC_ISSUES_REPOSITORY = REPOSITORIES["issues"]
MOC_KEYCLOAK_REPOSITORY = REPOSITORIES["keycloak"]
EVERPURE_REPOSITORY = REPOSITORIES["storage"]
MOC_AWS_REPOSITORY = REPOSITORIES["aws"]
MOC_DNS_REPOSITORY = REPOSITORIES["dns"]
ANSIBLE_SWITCHES_REPOSITORY = REPOSITORIES["switches"]
ENVIRONMENTS_REPOSITORY: str | None = REPOSITORIES.get("environments")


def short_name(repository: str) -> str:
    """Display name without the owner, such as ``oac-apps``."""

    return repository.rpartition("/")[2]


def resolve_repository(name: str) -> str:
    """Map a ``--ref``/``--local`` name (role, short name, or owner/name) to owner/name."""

    if name in REPOSITORIES:
        return REPOSITORIES[name]
    for repository in REPOSITORIES.values():
        if name in (repository, short_name(repository)):
            return repository
    known = ", ".join(sorted(short_name(repository) for repository in REPOSITORIES.values()))
    raise ValueError(f"unknown repository {name!r}; expected one of: {known}")

# The status reader locates configuration through a recursive tree for these
# repositories, so each one costs a commit lookup and a tree request.
STATUS_TREE_REPOSITORIES = (
    OAC_INFRA_REPOSITORY,
    OAC_APPS_REPOSITORY,
    MOC_DNS_REPOSITORY,
)

# These readers use fixed paths. They resolve the commit and download files
# from raw.githubusercontent.com, which does not consume the GitHub API quota.
STATUS_FILE_REPOSITORIES = (
    MOC_KEYCLOAK_REPOSITORY,
    EVERPURE_REPOSITORY,
    MOC_AWS_REPOSITORY,
    ANSIBLE_SWITCHES_REPOSITORY,
)


def status_request_urls(
    client: GitHubClient, issue_number: int | None = None
) -> list[str]:
    """List the REST URLs a cold status run will count against quota."""

    urls = [
        url
        for repository in STATUS_TREE_REPOSITORIES
        for url in client.snapshot_request_urls(repository, include_tree=True)
    ]
    urls.extend(
        url
        for repository in STATUS_FILE_REPOSITORIES
        for url in client.snapshot_request_urls(repository, include_tree=False)
    )
    if issue_number is not None:
        urls.extend(
            client.snapshot_request_urls(
                MOC_ISSUES_REPOSITORY, include_tree=False
            )
        )
        urls.append(
            f"{client.base_url}/repos/{MOC_ISSUES_REPOSITORY}"
            f"/issues/{issue_number}"
        )
    return urls
