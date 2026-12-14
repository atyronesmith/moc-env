"""The DNS names an environment declares, built from repository inputs.

Everything except `read_dns_inputs` is pure, so `status` can later reuse the
builders with observations it already holds.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from ipaddress import ip_address
from typing import Any

import yaml

from .diff_observed import Delegation, hosted_domains, read_hosted_dns
from .dns_names import valid_dns_name
from .feature_charts import deep_merge
from .findings import Finding
from .github import GitHubClient, GitHubError, RateLimitError
from .observed import effective_hcp_external_domain
from .repositories import MOC_DNS_REPOSITORY, OAC_APPS_REPOSITORY, OAC_INFRA_REPOSITORY
from .zonefile import zone_records

CHECK = "DNS resolution"
ADDRESS_TYPES = ("A", "AAAA")
VIEW_STRICTNESS = {"internal": 0, "any": 1, "external": 2}


@dataclass(frozen=True)
class Expectation:
    """One name that must resolve, and the addresses its declaration gives it."""

    cluster: str
    scope: str                      # "hub" | "workload"
    name: str                       # FQDN; a wildcard keeps its leading "*."
    role: str
    expected: tuple[str, ...]       # empty: must resolve, address not declared
    view: str                       # "internal" | "external" | "any"
    wildcard: bool
    zone: str | None                # moc-dns zone that also declares this name
    source: dict[str, str]
    zone_path: str | None = None
    zone_expected: tuple[str, ...] = ()
    zone_origin: str = "zonefile"   # "zonefile": moc-dns declares it; "delegated": compare `expected` in a delegated zone

    @property
    def suffix(self) -> str:
        """The name a wildcard stands for, without its `*.`."""
        return self.name[2:] if self.wildcard else self.name


@dataclass(frozen=True)
class ZoneFile:
    path: str
    records: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class DnsInputs:
    """Repository content the builders need; None means unreadable."""

    hub: str
    hub_vars: dict[str, Any] | None
    hub_vars_path: str
    hub_defaults: dict[str, Any] | None
    hub_defaults_path: str
    workloads: dict[str, dict[str, Any] | None]
    zones: dict[str, ZoneFile] = field(default_factory=dict)
    zone_error: str | None = None
    read_errors: dict[str, str] = field(default_factory=dict)
    delegations: dict[str, tuple[Delegation, ...]] = field(default_factory=dict)
    delegation_error: str | None = None


@dataclass(frozen=True)
class DelegationExpectation:
    """A hosted domain whose NS set the repositories declare."""

    zone: str
    nameservers: tuple[str, ...]    # empty: delegated, servers not literal in the declaration
    source: dict[str, str]
    view: str = "any"               # "internal" for the hub's internal-only HCP domain


@dataclass(frozen=True)
class ExpectationSet:
    expectations: tuple[Expectation, ...]
    findings: tuple[Finding, ...]


def canonical_ips(value: Any) -> tuple[str, ...] | None:
    """One address or a list of addresses in canonical form; None when any is not an IP."""
    values = [value] if isinstance(value, str) else value
    if not isinstance(values, (list, tuple)) or not values:
        return None
    try:
        return tuple(sorted({str(ip_address(item.strip())) for item in values}))
    except (AttributeError, ValueError):
        return None


def dns_finding(cluster: str, scope: str, key: str, state: str, severity: str, reason: str,
                source: dict[str, str] | None, check: str = CHECK) -> Finding:
    return Finding(id=f"dns.{cluster}.{key}", check=check, scope=scope, cluster=cluster, state=state,
                   severity=severity, reason=reason, source=source)


def _name(value: Any) -> str | None:
    """A host name, or a `*.` wildcard of one, validated and lower-cased."""
    if isinstance(value, str) and value.startswith("*."):
        suffix = valid_dns_name(value[2:])
        return f"*.{suffix}" if suffix else None
    return valid_dns_name(value)


def hub_expectations(inputs: DnsInputs) -> ExpectationSet:
    cluster, path = inputs.hub, inputs.hub_vars_path
    found: list[Finding] = []
    result: list[Expectation] = []

    def source(name: str) -> dict[str, str]:
        return {"repository": OAC_INFRA_REPOSITORY, "path": path, "field": name}

    def unknown(key: str, reason: str, field_name: str) -> None:
        found.append(dns_finding(cluster, "hub", f"{key}.inputs", "unknown", "advisory", reason, source(field_name)))

    values = inputs.hub_vars
    if values is None:
        unknown("hub", inputs.read_errors.get(path, f"hub-image variables unavailable: {path}"), "cluster_domain_name")
        return ExpectationSet((), tuple(found))
    domain = valid_dns_name(f"{values.get('cluster_domain_name')}.{values.get('base_domain')}") \
        if values.get("cluster_domain_name") and values.get("base_domain") else None
    if domain is None:
        unknown("hub", f"cluster_domain_name and base_domain do not give a valid domain in {path}", "cluster_domain_name")
        return ExpectationSet((), tuple(found))
    api_ip, ingress_ip = canonical_ips(values.get("api_ip")), canonical_ips(values.get("ingress_ip"))
    for name, role, addresses, view, wildcard, variable in (
            (f"api.{domain}", "api", api_ip, "external", False, "api_ip"),
            (f"api-int.{domain}", "api-int", api_ip, "internal", False, "api_ip"),
            (f"*.apps.{domain}", "apps-wildcard", ingress_ip, "external", True, "ingress_ip")):
        if addresses is None:
            unknown(role, f"{variable} is missing or not an IP address in {path}", variable)
            continue
        result.append(Expectation(cluster=cluster, scope="hub", name=name, role=role, expected=addresses,
                                  view=view, wildcard=wildcard, zone=None, source=source(variable)))
    return ExpectationSet(tuple(result), tuple(found))


def hosted_expectations(inputs: DnsInputs) -> ExpectationSet:
    result: list[Expectation] = []
    found: list[Finding] = []
    for workload, values in sorted(inputs.workloads.items()):
        path = f"hosted-clusters/{inputs.hub}/{workload}/values.yaml"
        if values is None:
            found.append(dns_finding(workload, "workload", "inputs", "unknown", "advisory",
                                     inputs.read_errors.get(path, f"hosted-cluster values unavailable: {path}"),
                                     {"repository": OAC_APPS_REPOSITORY, "path": path, "field": "clusterName"}))
            continue
        expectations, findings = _workload_expectations(inputs, workload, path, values)
        result.extend(expectations)
        found.extend(findings)
    return ExpectationSet(tuple(result), tuple(found))


def _workload_expectations(inputs: DnsInputs, workload: str, path: str,
                           values: dict[str, Any]) -> tuple[list[Expectation], list[Finding]]:
    merged = deep_merge(inputs.hub_defaults or {}, values)
    result: list[Expectation] = []
    found: list[Finding] = []

    def source(*keys: str) -> dict[str, str]:
        # A value layered from the hub defaults is attributed to that file.
        node: Any = values
        for key in keys:
            node = node.get(key) if isinstance(node, dict) else None
        return {"repository": OAC_APPS_REPOSITORY,
                "path": path if node is not None else inputs.hub_defaults_path, "field": ".".join(keys)}

    def unknown(key: str, reason: str, *keys: str) -> None:
        found.append(dns_finding(workload, "workload", f"{key}.inputs", "unknown", "advisory", reason, source(*keys)))

    cluster_name = valid_dns_name(merged.get("clusterName"))
    dns = merged.get("dns") if isinstance(merged.get("dns"), dict) else {}
    if not dns.get("enabled"):
        found.append(dns_finding(workload, "workload", "not-published", "not_applicable", "info",
                                 "dns.enabled is not set; the hosted-cluster chart publishes no DNS records", source("dns", "enabled")))
        return result, found
    internal = valid_dns_name(merged.get("hcpInternalDomain"))
    external = valid_dns_name(effective_hcp_external_domain(merged))
    base = valid_dns_name(merged.get("baseDomain"))

    def add(name: Any, role: str, addresses: tuple[str, ...] | None, view: str, *keys: str) -> None:
        checked = _name(name)
        if checked is None:
            unknown(role, f"{role} hostname {name!r} is not a valid DNS name", *keys)
        elif addresses is None:
            unknown(role, f"{role} address is not an IP address", *keys)
        else:
            result.append(Expectation(cluster=workload, scope="workload", name=checked, role=role,
                                      expected=addresses, view=view, wildcard=checked.startswith("*."),
                                      zone=None, source=source(*keys)))

    if dns.get("autoGenerate"):
        api = merged.get("services", {}).get("APIServer") if isinstance(merged.get("services"), dict) else None
        api = api if isinstance(api, dict) else {}
        if cluster_name is None:
            unknown("cluster", "clusterName is missing or not a valid DNS label", "clusterName")
        else:
            if api.get("ipAddress"):
                host = api.get("hostname") or (f"api-internal-{cluster_name}.{internal}" if internal else None)
                if host is None:
                    unknown("api-internal", "hcpInternalDomain is missing", "hcpInternalDomain")
                else:
                    add(host, "api-internal", canonical_ips(api["ipAddress"]), "internal",
                        "services", "APIServer", "ipAddress")
            api_target = api.get("externalIpAddress") or api.get("ipAddress")
            if api_target:
                host = merged.get("kubeAPIServerDNSName") or (f"api-external-{cluster_name}.{external}" if external else None)
                if host is None:
                    unknown("api-external", "hcpExternalDomain and hcpInternalDomain are missing", "hcpInternalDomain")
                else:
                    field_name = "externalIpAddress" if api.get("externalIpAddress") else "ipAddress"
                    add(host, "api-external", canonical_ips(api_target),
                        "external" if api.get("externalIpAddress") else "internal", "services", "APIServer", field_name)
            ingress = merged.get("ingress") if isinstance(merged.get("ingress"), dict) else {}
            ingress_target = ingress.get("externalIpAddress") or ingress.get("ipAddress")
            if ingress_target:
                host = ingress.get("hostname") or (f"*.apps.{cluster_name}.{base}" if base else None)
                if host is None:
                    unknown("apps-wildcard", "baseDomain is missing", "baseDomain")
                else:
                    field_name = "externalIpAddress" if ingress.get("externalIpAddress") else "ipAddress"
                    add(host, "apps-wildcard", canonical_ips(ingress_target),
                        "external" if ingress.get("externalIpAddress") else "internal", "ingress", field_name)
    for index, record in enumerate(dns.get("records") or []):
        if not isinstance(record, dict) or not record.get("hostname"):
            unknown(f"record-{index}", f"dns.records[{index}] has no hostname", "dns", "records")
            continue
        label = record.get("name") or str(index)
        target = record.get("targets") or record.get("target")
        addresses = canonical_ips(target)
        # A non-IP target is a CNAME: the name must resolve, its address is not declared.
        hostname = _name(record["hostname"])
        if hostname is None:
            unknown(f"record-{label}", f"dns.records hostname {record['hostname']!r} is not a valid DNS name", "dns", "records")
            continue
        view = "external" if (external and external != internal
                              and (hostname == external or hostname.endswith("." + external))) else "internal"
        result.append(Expectation(cluster=workload, scope="workload", name=hostname, role=f"record:{label}",
                                  expected=addresses or (), view=view, wildcard=hostname.startswith("*."),
                                  zone=None, source=source("dns", "records")))
    if not result and not found:
        found.append(dns_finding(workload, "workload", "not-published", "not_applicable", "info",
                                 "the hosted-cluster chart publishes no DNS records for these values (no addresses or dns.records)",
                                 source("dns")))
    return result, found


def delegation_expectations(inputs: DnsInputs) -> tuple[DelegationExpectation, ...]:
    """One expectation per hosted domain that a repository delegates, sorted by zone."""
    result = []
    internal = valid_dns_name((inputs.hub_defaults or {}).get("hcpInternalDomain"))
    external = valid_dns_name(effective_hcp_external_domain(inputs.hub_defaults))
    for zone, found in sorted(inputs.delegations.items()):
        if not found:
            continue
        servers = sorted({server for item in found for server in item.nameservers})
        first = found[0]
        result.append(DelegationExpectation(zone, tuple(servers), {
            "repository": first.repository, "path": first.path, "field": f"NS {zone}"},
            "internal" if zone == internal and internal != external else "any"))
    return tuple(result)


def attach_zone(expectation: Expectation, zones: dict[str, ZoneFile]) -> Expectation:
    """Record the moc-dns zone and addresses that also declare this name, if any."""
    name = expectation.name
    candidates = [zone for zone in zones if name == zone or name.endswith("." + zone)]
    if not candidates:
        return expectation
    zone = max(candidates, key=len)
    declared: set[str] = set()
    for owner, kind, data in zones[zone].records:
        if kind in ADDRESS_TYPES and owner.lower() == name:
            addresses = canonical_ips(data)
            declared.update(addresses or ())
    if not declared:
        return expectation
    return replace(expectation, zone=zone, zone_path=zones[zone].path, zone_expected=tuple(sorted(declared)))


def attach_delegated_zone(expectation: Expectation, zones: Sequence[str]) -> Expectation:
    """For a name no zonefile declares, compare its declared addresses in the delegated zone that holds it."""
    if expectation.zone or not expectation.expected:
        return expectation
    name = expectation.suffix
    candidates = [zone for zone in zones if name == zone or name.endswith("." + zone)]
    if not candidates:
        return expectation
    return replace(expectation, zone=max(candidates, key=len), zone_expected=expectation.expected,
                   zone_origin="delegated")


def _merge_duplicates(expectations: Sequence[Expectation]) -> tuple[Expectation, ...]:
    """One expectation per cluster and name; repeated declarations union their addresses.

    A name can be declared more than once (two `dns.records` entries, or a record
    that repeats a generated name). Findings are keyed by cluster and name, so
    duplicates would otherwise give two findings the same id. The stricter view
    wins, so a repeated name is still judged where it is visible.
    """
    merged: dict[tuple[str, str], Expectation] = {}
    for item in expectations:
        key = (item.cluster, item.name)
        current = merged.get(key)
        if current is None:
            merged[key] = item
            continue
        view = current.view if VIEW_STRICTNESS[current.view] >= VIEW_STRICTNESS[item.view] else item.view
        merged[key] = replace(current, expected=tuple(sorted({*current.expected, *item.expected})), view=view)
    return tuple(merged.values())


def build_expectations(inputs: DnsInputs, scopes: tuple[str, ...] = ("hub", "workload")) -> ExpectationSet:
    """Expectations and `unknown` findings for the requested scopes, sorted by cluster and name."""
    parts = []
    if "hub" in scopes:
        parts.append(hub_expectations(inputs))
    if "workload" in scopes:
        parts.append(hosted_expectations(inputs))
    declared = _merge_duplicates([attach_zone(item, inputs.zones) for part in parts for item in part.expectations])
    expectations = sorted(declared, key=lambda item: (item.cluster, item.name, item.role))
    return ExpectationSet(tuple(expectations), tuple(finding for part in parts for finding in part.findings))


def _mapping(client: GitHubClient, repository: str, path: str, errors: dict[str, str]) -> dict[str, Any] | None:
    try:
        text = client.get_file(repository, path)
        value = yaml.safe_load(text) if text else None
    except RateLimitError:
        raise
    except GitHubError as exc:
        errors[path] = f"{path} unavailable: {exc}"
        return None
    except yaml.YAMLError:
        errors[path] = f"{path} is not valid YAML"
        return None
    if not isinstance(value, dict):
        errors[path] = f"{path} is not a mapping"
        return None
    return value


def read_dns_inputs(client: GitHubClient, hub: str, workloads: tuple[str, ...],
                    read_zonefiles: bool = True, read_delegations: bool = True) -> DnsInputs:
    """Read the declarations through the GitHub client; `--ref` and offline mode apply."""
    errors: dict[str, str] = {}
    vars_path = f"hub-images/group_vars/{hub}/vars.yml"
    defaults_path = f"hosted-clusters/{hub}/values.yaml"
    hub_vars = _mapping(client, OAC_INFRA_REPOSITORY, vars_path, errors)
    defaults = _mapping(client, OAC_APPS_REPOSITORY, defaults_path, errors)
    values = {workload: _mapping(client, OAC_APPS_REPOSITORY, f"hosted-clusters/{hub}/{workload}/values.yaml", errors)
              for workload in workloads}
    zones: dict[str, ZoneFile] = {}
    zone_error = None
    if read_zonefiles:
        try:
            for path in sorted(client.get_tree(MOC_DNS_REPOSITORY)):
                if path.startswith("zonefiles/") and path.endswith(".zone"):
                    zone = path.removeprefix("zonefiles/").removesuffix(".zone").lower()
                    zones[zone] = ZoneFile(path, tuple(zone_records(client.get_file(MOC_DNS_REPOSITORY, path))))
        except RateLimitError:
            raise
        except GitHubError as exc:
            zone_error = f"moc-dns zonefiles unavailable: {exc}"
    delegations: dict[str, tuple[Delegation, ...]] = {}
    delegation_error = None
    if read_delegations:
        declared = read_hosted_dns(client, hosted_domains(defaults))
        delegations = {domain: tuple(found) for domain, found in declared.delegations.items()}
        if declared.errors and not any(delegations.values()):
            delegation_error = "delegation declarations unavailable: " + "; ".join(declared.errors)
    return DnsInputs(hub=hub, hub_vars=hub_vars, hub_vars_path=vars_path, hub_defaults=defaults,
                     hub_defaults_path=defaults_path, workloads=values, zones=zones,
                     zone_error=zone_error, read_errors=errors, delegations=delegations,
                     delegation_error=delegation_error)
