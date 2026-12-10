"""Read-only GitHub token resolution.

Resolution order:

1. ``GITHUB_TOKEN`` in the process environment.
2. ``gh auth token`` when GitHub CLI is installed and logged in.
3. Unauthenticated use.

No credential value is accepted as a command-line argument.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import unicodedata
from typing import Callable, Mapping

GITHUB_CLI_TIMEOUT_SECONDS = 10.0
MAX_OUTPUT_BYTES = 1024 * 1024


class CredentialError(RuntimeError):
    """A configured credential value is unusable."""


def _valid_token(value: str, label: str) -> str:
    if not value:
        raise CredentialError(f"{label} is empty")
    for character in value:
        if character.isspace() or unicodedata.category(character).startswith("C"):
            raise CredentialError(f"{label} is invalid")
    return value


def _gh_token(
    environment: Mapping[str, str],
    run: Callable[..., subprocess.CompletedProcess[bytes]],
) -> str | None:
    path = environment.get("PATH", "")
    gh = shutil.which("gh", path=path) if path else None
    if not gh:
        return None
    try:
        completed = run(
            [gh, "auth", "token"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=GITHUB_CLI_TIMEOUT_SECONDS,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if completed.returncode != 0 or len(completed.stdout) > MAX_OUTPUT_BYTES:
        return None
    try:
        return _valid_token(completed.stdout.decode("utf-8").strip(), "GitHub CLI token")
    except (UnicodeDecodeError, CredentialError):
        return None


def resolve_token(
    environment: Mapping[str, str] | None = None,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> str | None:
    """Return a GitHub token from the environment or GitHub CLI, or None."""

    environment = os.environ if environment is None else environment
    direct = environment.get("GITHUB_TOKEN")
    if direct:
        return _valid_token(direct, "GITHUB_TOKEN")
    return _gh_token(environment, run)
