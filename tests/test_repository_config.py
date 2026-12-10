"""The repositories section of the configuration file."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from moc_env.cli_support import parse_repository_refs
from moc_env.registry import (
    CONFIG_ENV,
    DEFAULT_REGISTRY_PATH,
    REPOSITORY_ROLES,
    EnvironmentRegistry,
    RegistryError,
    config_path,
    load_repositories,
    parse_repositories,
)
from moc_env.repositories import REPOSITORIES, resolve_repository, short_name

ROOT = Path(__file__).resolve().parents[1]


def packaged_document() -> dict:
    return yaml.safe_load(DEFAULT_REGISTRY_PATH.read_text(encoding="utf-8"))


class RepositoryConfigTest(unittest.TestCase):
    def test_packaged_config_names_every_role(self) -> None:
        repositories = load_repositories(DEFAULT_REGISTRY_PATH)
        self.assertEqual(tuple(repositories), REPOSITORY_ROLES)
        self.assertEqual(repositories["apps"], "CCI-MOC/oac-apps")
        self.assertEqual(repositories["infra"], "CCI-MOC/oac-infra")

    def test_invalid_sections_are_rejected(self) -> None:
        valid = packaged_document()["repositories"]
        for label, value in (
            ("not a mapping", ["CCI-MOC/oac-apps"]),
            ("unknown role", {**valid, "extra": "CCI-MOC/extra"}),
            ("missing role", {k: v for k, v in valid.items() if k != "dns"}),
            ("bad name", {**valid, "apps": "oac-apps"}),
            ("duplicate", {**valid, "apps": valid["infra"]}),
        ):
            with self.subTest(label), self.assertRaises(RegistryError):
                parse_repositories(value)

    def test_registry_validates_the_section_too(self) -> None:
        document = packaged_document()
        document["repositories"]["apps"] = "not a repository"
        with self.assertRaises(RegistryError):
            EnvironmentRegistry.from_document(document)

    def test_config_env_overrides_the_packaged_file(self) -> None:
        with patch.dict(os.environ, {CONFIG_ENV: "~/moc-env.yaml"}):
            self.assertEqual(config_path(), Path("~/moc-env.yaml").expanduser())
        with patch.dict(os.environ, {CONFIG_ENV: ""}):
            self.assertEqual(config_path(), DEFAULT_REGISTRY_PATH)

    def test_resolve_accepts_role_short_name_and_full_name(self) -> None:
        for name in ("apps", "oac-apps", "CCI-MOC/oac-apps"):
            with self.subTest(name=name):
                self.assertEqual(resolve_repository(name), REPOSITORIES["apps"])
        with self.assertRaises(ValueError):
            resolve_repository("not-a-repository")
        self.assertEqual(short_name("CCI-MOC/oac-apps"), "oac-apps")

    def test_ref_options_resolve_through_the_config(self) -> None:
        args = argparse.Namespace(ref=["oac-apps=pull/1/head", "infra=main"])
        self.assertEqual(
            parse_repository_refs(args),
            {"CCI-MOC/oac-apps": "pull/1/head", "CCI-MOC/oac-infra": "main"},
        )
        with self.assertRaises(ValueError):
            parse_repository_refs(argparse.Namespace(ref=["unknown=main"]))

    def test_override_file_changes_the_repositories_read(self) -> None:
        document = packaged_document()
        document["repositories"]["apps"] = "example-org/hub-config-example"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text(yaml.safe_dump(document), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-c",
                 "from moc_env import repositories as r; print(r.OAC_APPS_REPOSITORY)"],
                env={**os.environ, CONFIG_ENV: str(path)},
                capture_output=True, text=True, cwd=ROOT, check=True,
            )
        self.assertEqual(result.stdout.strip(), "example-org/hub-config-example")

    def test_broken_override_exits_with_a_message(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text("repositories: {}\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-m", "moc_env.cli", "--help"],
                env={**os.environ, CONFIG_ENV: str(path)},
                capture_output=True, text=True, cwd=ROOT,
            )
        self.assertEqual(result.returncode, 2)
        self.assertIn("moc-env: repositories.infra is required", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
