"""GitHub token resolution from the environment or GitHub CLI."""

from __future__ import annotations

import subprocess
import unittest
from unittest.mock import patch

from moc_env.credentials import CredentialError, resolve_token


def completed(stdout: bytes, returncode: int = 0) -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess(["gh"], returncode, stdout=stdout, stderr=b"")


class ResolveTokenTest(unittest.TestCase):
    def test_environment_token_wins_without_running_gh(self) -> None:
        def run(*_args, **_kwargs):
            raise AssertionError("gh must not run")

        self.assertEqual(resolve_token({"GITHUB_TOKEN": "env-token"}, run), "env-token")

    def test_invalid_environment_token_is_an_error(self) -> None:
        with self.assertRaises(CredentialError):
            resolve_token({"GITHUB_TOKEN": "bad token"})

    def test_gh_token_is_used_when_environment_is_empty(self) -> None:
        with patch("moc_env.credentials.shutil.which", return_value="/usr/bin/gh"):
            token = resolve_token({"PATH": "/usr/bin"}, lambda *_a, **_k: completed(b"gh-token\n"))
        self.assertEqual(token, "gh-token")

    def test_failed_or_missing_gh_resolves_unauthenticated(self) -> None:
        with patch("moc_env.credentials.shutil.which", return_value="/usr/bin/gh"):
            self.assertIsNone(
                resolve_token({"PATH": "/usr/bin"}, lambda *_a, **_k: completed(b"", 1))
            )
        with patch("moc_env.credentials.shutil.which", return_value=None):
            self.assertIsNone(resolve_token({"PATH": "/usr/bin"}))
        self.assertIsNone(resolve_token({}))


if __name__ == "__main__":
    unittest.main()
