"""Read chart sources from a repository checkout already on disk."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .github import GitHubClient, GitHubError


@dataclass(frozen=True)
class CheckoutState:
    """The Git facts a local source contributes to the report footer."""

    commit: str | None
    dirty: bool
    branch: str | None

    @property
    def commit_unknown(self) -> bool:
        return self.commit is None


def _git(root: Path, *arguments: str) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["git", "-C", str(root), *arguments],
            capture_output=True,
            text=True,
            check=False,
        )
    except (OSError, ValueError):
        return None


def checkout_state(root: Path) -> CheckoutState:
    """Return HEAD and whether tracked or untracked files are uncommitted."""

    head = _git(root, "rev-parse", "--verify", "HEAD")
    commit = head.stdout.strip() if head is not None and head.returncode == 0 else None
    if commit is not None and not commit:
        commit = None
    if commit is None:
        return CheckoutState(None, False, None)
    symbolic = _git(root, "symbolic-ref", "--short", "-q", "HEAD")
    branch = (
        symbolic.stdout.strip()
        if symbolic is not None and symbolic.returncode == 0 and symbolic.stdout.strip()
        else None
    )
    status = _git(root, "status", "--porcelain")
    dirty = status is not None and status.returncode == 0 and bool(status.stdout.strip())
    return CheckoutState(commit, dirty, branch)


class LocalGitHubClient(GitHubClient):
    """Serve one or more repositories directly from local checkout directories."""

    backend_name = "local"

    def __init__(
        self,
        repositories: Mapping[str, str | Path],
        refs: dict[str, str] | None = None,
    ) -> None:
        # No token is accepted or looked up; a local read never needs one.
        super().__init__(token=None, refs=refs, offline=True)
        self.repositories = {
            repository: Path(path).expanduser().resolve()
            for repository, path in repositories.items()
        }
        self._checkouts: dict[str, CheckoutState] = {}

    def _root(self, repository: str) -> Path:
        try:
            return self.repositories[repository]
        except KeyError as exc:
            raise GitHubError(
                f"{repository} is not available from a local checkout"
            ) from exc

    def _checkout(self, repository: str) -> CheckoutState:
        if repository not in self._checkouts:
            self._checkouts[repository] = checkout_state(self._root(repository))
        return self._checkouts[repository]

    def commit_is_unknown(self, repository: str) -> bool:
        return self._checkout(repository).commit_unknown

    def checkout_is_dirty(self, repository: str) -> bool:
        return self._checkout(repository).dirty

    def source_label(self, repository: str) -> str:
        """Describe the local source in the same sentence as a remote ref."""

        state = self._checkout(repository)
        if state.commit is None:
            return "local directory"
        if state.branch is None:
            return "local checkout, detached"
        return f"local checkout, branch {state.branch}"

    def get_tree(self, repository: str, ref: str = "main") -> dict[str, dict[str, Any]]:
        root = self._root(repository)
        tree: dict[str, dict[str, Any]] = {}
        for directory, dirnames, filenames in os.walk(root, followlinks=False):
            # A checkout's Git metadata is never repository content.
            dirnames[:] = sorted(name for name in dirnames if name != ".git")
            for name in sorted(filenames):
                if name == ".git":
                    continue
                path = (Path(directory) / name).relative_to(root).as_posix()
                tree[path] = {"path": path, "type": "blob"}
        return tree

    def get_file(self, repository: str, path: str, ref: str = "main") -> str:
        root = self._root(repository)
        target = root / path
        if not target.resolve().is_relative_to(root):
            raise GitHubError(f"Invalid repository path: {path}")
        try:
            return target.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GitHubError(
                f"GitHub raw download failed (404) for {repository}/{path}"
            ) from exc
        except OSError as exc:
            raise GitHubError(
                f"GitHub raw download failed (404) for {repository}/{path}"
            ) from exc

    def resolve_commit(self, repository: str, ref: str = "main") -> str:
        commit = self._checkout(repository).commit
        if commit is None:
            # Keep link URLs usable even when HEAD cannot be read.
            commit = "main"
        self.record_source(repository, self.ref_for(repository), commit)
        return commit
