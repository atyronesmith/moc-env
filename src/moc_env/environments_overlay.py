"""Read hub configuration from a central environments repository.

After the oac-apps split (ops-docs PR #61), a hub's configuration moves out of
oac-apps into ``<environments repository>/<hub>/``. Each hub directory keeps
the oac-apps layout for that hub: ``values/<hub>/``, ``hosted-clusters/<hub>/``,
``apps/<hub>/`` and ``kustomize/pure-cosi/overlays/<hub>/``. Charts and
ApplicationSets stay in oac-apps.

``EnvironmentsOverlay`` wraps a repository client so the checks keep reading
oac-apps paths: for a hub that has a directory in the environments repository,
its hub-keyed oac-apps paths are served from that directory instead. Hubs
without a directory keep reading oac-apps unchanged.
"""

from __future__ import annotations

from typing import Any

from .github import GitHubClient
from .repositories import ENVIRONMENTS_REPOSITORY, OAC_APPS_REPOSITORY

_HUB_KEYED_PREFIXES = (
    "values/{hub}/",
    "hosted-clusters/{hub}/",
    "apps/{hub}/",
    "kustomize/pure-cosi/overlays/{hub}/",
)


def hub_directories(tree: dict[str, Any]) -> tuple[str, ...]:
    """Top-level directory names in the environments repository."""

    return tuple(sorted({path.split("/", 1)[0] for path in tree if "/" in path}))


def _hub_keyed(path: str, hub: str) -> bool:
    return any(path.startswith(prefix.format(hub=hub)) for prefix in _HUB_KEYED_PREFIXES)


class EnvironmentsOverlay:
    """Delegate to a client, serving migrated hubs' oac-apps paths from the environments repository."""

    def __init__(self, client: GitHubClient, repository: str) -> None:
        object.__setattr__(self, "_client", client)
        object.__setattr__(self, "_repository", repository)
        object.__setattr__(self, "_hubs", None)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._client, name, value)

    @property
    def environments_repository(self) -> str:
        return self._repository

    def environment_hubs(self) -> tuple[str, ...]:
        """Hubs whose configuration lives in the environments repository."""

        if self._hubs is None:
            object.__setattr__(
                self, "_hubs", hub_directories(self._client.get_tree(self._repository))
            )
        return self._hubs

    def locate(self, repository: str, path: str) -> tuple[str, str]:
        """Where an oac-apps path is actually read from."""

        if repository == OAC_APPS_REPOSITORY:
            for hub in self.environment_hubs():
                if _hub_keyed(path, hub):
                    return self._repository, f"{hub}/{path}"
        return repository, path

    def get_tree(self, repository: str, ref: str = "main") -> dict[str, dict[str, Any]]:
        tree = self._client.get_tree(repository, ref)
        if repository != OAC_APPS_REPOSITORY:
            return tree
        hubs = self.environment_hubs()
        if not hubs:
            return tree
        merged = {
            path: entry
            for path, entry in tree.items()
            if not any(_hub_keyed(path, hub) for hub in hubs)
        }
        for path, entry in self._client.get_tree(self._repository).items():
            hub, _, relative = path.partition("/")
            if relative and _hub_keyed(relative, hub):
                merged[relative] = entry
        return merged

    def get_file(self, repository: str, path: str, ref: str = "main") -> str:
        located, located_path = self.locate(repository, path)
        if located != repository:
            return self._client.get_file(located, located_path)
        return self._client.get_file(repository, path, ref)


def with_environments(client: GitHubClient) -> GitHubClient:
    """Wrap the client when an environments repository is configured."""

    if ENVIRONMENTS_REPOSITORY is None:
        return client
    return EnvironmentsOverlay(client, ENVIRONMENTS_REPOSITORY)  # type: ignore[return-value]
