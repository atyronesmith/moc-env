"""Read repository declarations used only by structural environment diffs."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .github import GitHubClient, GitHubError
from .repositories import MOC_AWS_REPOSITORY, MOC_DNS_REPOSITORY
from .zonefile import zone_records


@dataclass(frozen=True)
class Delegation:
    """One declared NS record for a hosted domain.

    `nameservers` is empty when the declaration exists but does not list
    literal servers (for example Terraform that references a zone resource).
    """

    domain: str
    location: str
    path: str
    repository: str
    nameservers: tuple[str, ...] = ()


@dataclass(frozen=True)
class HostedDnsDeclarations:
    domains: frozenset[str]
    delegations: dict[str, list[Delegation]]
    wildcards: dict[str, list[tuple[str, str]]]
    errors: tuple[str, ...]

    def facts(self) -> dict[str, str]:
        """The summaries `diff` prints."""
        if not self.domains:
            return {}

        def summarize(records: dict[str, list[Any]]) -> str:
            locations = sorted({item.location if isinstance(item, Delegation) else item[0]
                                for found in records.values() for item in found})
            if not locations:
                return "unavailable (" + "; ".join(self.errors) + ")" if self.errors else "not found in any repository"
            missing = sorted(domain for domain, found in records.items() if not found)
            result = ", ".join(locations)
            if missing:
                result += "; " + ", ".join(missing) + (": unavailable" if self.errors else ": not found in any repository")
            return result

        return {
            "hosted_cluster_zone_delegation": summarize(self.delegations),
            "hosted_cluster_wildcard_records": summarize(self.wildcards),
        }


def hosted_domains(defaults: Any) -> frozenset[str]:
    """The hosted-cluster domains a hub's defaults declare."""
    if not isinstance(defaults, dict):
        return frozenset()
    return frozenset(
        value.rstrip(".").lower()
        for key in ("hcpInternalDomain", "hcpExternalDomain", "baseDomain")
        if isinstance(value := defaults.get(key), str) and value
    )


def hosted_dns_facts(client: GitHubClient, report: dict[str, Any]) -> dict[str, str]:
    """Locate hosted-zone delegations and wildcards, never infer from a name."""

    defaults = next(
        (
            (check.get("evidence") or {}).get("values") or {}
            for check in report.get("checks", [])
            if check.get("id") == "hub.hosted_cluster_defaults"
        ),
        {},
    )
    return read_hosted_dns(client, hosted_domains(defaults)).facts()


def read_hosted_dns(client: GitHubClient, domains: frozenset[str]) -> HostedDnsDeclarations:
    """Locate hosted-zone delegations (with their name servers) and wildcards, never infer from a name."""

    declarations: dict[str, list[Delegation]] = {domain: [] for domain in domains}
    wildcards: dict[str, list[tuple[str, str]]] = {domain: [] for domain in domains}
    errors: list[str] = []
    try:
        repository = MOC_DNS_REPOSITORY
        for path in sorted(client.get_tree(repository)):
            if not path.startswith("zonefiles/") or not path.endswith(".zone"):
                continue
            zone = path.removeprefix("zonefiles/").removesuffix(".zone")
            if not any(domain == zone or domain.endswith("." + zone) for domain in domains):
                continue
            for owner, rtype, data in zone_records(client.get_file(repository, path)):
                if rtype not in ("NS", "A", "AAAA", "CNAME"):
                    continue
                owner_name = owner.lower()
                for domain in domains:
                    if rtype == "NS" and owner_name == domain and domain != zone:
                        declarations[domain].append(Delegation(domain, "moc-dns zonefile", path, repository, (data.lower(),)))
                    elif rtype != "NS" and owner_name == "*." + domain:
                        wildcards[domain].append(("moc-dns zonefile", path))
    except GitHubError as exc:
        errors.append(str(exc))
    try:
        repository = MOC_AWS_REPOSITORY
        tree = client.get_tree(repository)
        for path in sorted(tree):
            if not path.endswith(".tf"):
                continue
            text = client.get_file(repository, path)
            # Current declarations are flat aws_route53_record resources. Match
            # records, not comments or the hosted_zones map (zone creation alone
            # does not prove delegation).
            for match in re.finditer(r'^resource\s+"aws_route53_record"\s+"[^"\n]+"\s*\{(.*?)^\}', text, re.MULTILINE | re.DOTALL):
                body = match.group(1)
                kind = re.search(r'^\s*type\s*=\s*"([A-Z]+)"', body, re.MULTILINE)
                name = re.search(r'^\s*name\s*=\s*"([^"\n]+)"', body, re.MULTILINE)
                each = re.search(r'^\s*for_each\s*=\s*toset\(\[(.*?)\]\)', body, re.MULTILINE | re.DOTALL)
                names = [name.group(1)] if name else []
                if each and re.search(r'^\s*name\s*=\s*each\.value\s*$', body, re.MULTILINE):
                    names.extend(re.findall(r'"([^"\n]+)"', each.group(1)))
                names = [name.rstrip(".").lower() for name in names]
                for domain in domains:
                    location = (f"moc-aws {path}", path)
                    if kind and kind.group(1) == "NS" and domain in names:
                        servers = re.search(r'^\s*records\s*=\s*\[(.*?)\]', body, re.MULTILINE | re.DOTALL)
                        literal = tuple(item.rstrip(".").lower() for item in re.findall(r'"([^"\n]+)"', servers.group(1))) if servers else ()
                        declarations[domain].append(Delegation(domain, location[0], path, repository, literal))
                    elif kind and kind.group(1) != "NS" and "*." + domain in names:
                        wildcards[domain].append(location)
    except GitHubError as exc:
        errors.append(str(exc))

    return HostedDnsDeclarations(domains, declarations, wildcards, tuple(errors))
