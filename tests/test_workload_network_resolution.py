"""Workload subnet precedence, provenance, and honest UNKNOWN rendering."""

from __future__ import annotations

from collections import Counter
import json
import unittest

import yaml

from moc_env.check_descriptions import DescriptionContext, apply_descriptions
from moc_env.cross_repo import ANSIBLE_SWITCHES_VLANS, _workload_value_checks
from moc_env.github import GitHubError
from moc_env.model import Environment, StatusReport
from moc_env.observed import (
    AppsObservation, HARDWARE_NETWORK_DOC_PATH, SourceValue, read_infra_observation,
)
from moc_env.report import render_json, render_markdown, render_text
from moc_env.report_fields import field_rows
from moc_env.repositories import (
    ANSIBLE_SWITCHES_REPOSITORY, OAC_APPS_REPOSITORY, OAC_INFRA_REPOSITORY,
)
from moc_env.workload_networks import ESI_NETWORKS_PATH, parse_esi_networks


WORKLOAD = "aurora-dev-workload0"
POOL = "198.51.100.10/32"
SUBNET = "198.51.100.0/24"
MACHINE_NETWORK = "192.0.2.0/24"
ENVIRONMENT = Environment(name="aurora-dev", workload_clusters=(WORKLOAD,))


def documented_network(name="Aurora Dev Workload0", vlan_id=720, cidr=SUBNET):
    return (
        "| Network Name | VLAN ID | CIDR |\n| --- | --- | --- |\n"
        f"| {name} | {vlan_id} | {cidr} |\n"
    )


def esi_network(name=WORKLOAD, cidr=SUBNET, destination="203.0.113.0/24"):
    # Nested objects deliberately precede the network's own cidr.
    return f'''locals {{
    networks = {{
        "{name}" = {{
            allocation_pool = {{ start = "198.51.100.20" }}
            extra_routes = [{{ destination = "{destination}" }}]
            cidr = "{cidr}"
        }}
    }}
}}
'''


class NetworkInputs:
    """Small in-memory repository client, independent of shared test fakes."""

    def __init__(self, vlans=(), documentation=None, networks=None, unreadable=()):
        self.files = {
            (ANSIBLE_SWITCHES_REPOSITORY, ANSIBLE_SWITCHES_VLANS):
            yaml.safe_dump({"vlans": list(vlans)}),
        }
        for path, content in (
            (HARDWARE_NETWORK_DOC_PATH, documentation),
            (ESI_NETWORKS_PATH, networks),
        ):
            if content is not None:
                self.files[OAC_INFRA_REPOSITORY, path] = content
        self.unreadable = set(unreadable)
        self.reads = Counter()

    def resolve_commit(self, repository, ref="main"):
        return "a" * 40

    def get_tree(self, repository, ref="main"):
        return {
            path: {"path": path} for repo, path in self.files if repo == repository
        }

    def get_file(self, repository, path, ref="main"):
        self.reads[repository, path] += 1
        if path in self.unreadable:
            raise GitHubError("test source unavailable (403)")
        try:
            return self.files[repository, path]
        except KeyError as exc:
            raise GitHubError("test source absent (404)") from exc


def ingress_checks(client, pool=POOL, machine_network=MACHINE_NETWORK, workloads=(WORKLOAD,)):
    environment = Environment(name="aurora-dev", workload_clusters=workloads)
    infra = read_infra_observation(client, environment, apps_tree={})
    files = {
        f"hosted-clusters/{environment.infra_cluster}/{workload}/values.yaml":
        yaml.safe_dump({
            "services": {"APIServer": {"ipAddress": "192.0.2.10"}},
            "ingress": {"poolAddress": pool},
            "nodePools": [],
        })
        for workload in workloads
    }
    apps = AppsObservation(
        paths=SourceValue(tuple(files), OAC_APPS_REPOSITORY, "git/trees/main"),
        pull_requests=(), source_repository=OAC_APPS_REPOSITORY, files=files,
    )
    checks = [
        check for check in _workload_value_checks(
            client, environment, infra, apps,
            {"machine_network": machine_network}, {"baseDomain": "aurora.example.test"}, None,
        )
        if check.id == "workload.ingress_address_network"
    ]
    apply_descriptions(checks, DescriptionContext(hub=environment.infra_cluster))
    return checks


def ingress_check(client, **kwargs):
    return ingress_checks(client, **kwargs)[0]


def report_for(check):
    return StatusReport(
        environment=ENVIRONMENT, checks=[check], overall_state=check.state,
    ).to_dict()


class WorkloadNetworkResolutionTest(unittest.TestCase):
    def assert_source(self, check, source):
        self.assertIn(source, check.reason)
        self.assertEqual(check.expected["network_source"], source)
        self.assertEqual(check.evidence["network_source"], source)
        self.assertIn(source, check.verifies)
        self.assertIn(source, field_rows(check.to_dict())[0][1])
        payload = json.loads(render_json(report_for(check)))
        self.assertEqual(payload["checks"][0]["evidence"]["network_source"], source)
        self.assertEqual(payload["checks"][0]["expected"]["network_source"], source)

    def test_existing_name_match_wins_over_documented_id_and_esi(self):
        check = ingress_check(NetworkInputs(
            vlans=[
                {"name": "AURORA-DEV-WORKLOAD0", "id": 710, "subnet4": SUBNET},
                {"name": "AURORA-LEGACY", "id": 720, "subnet4": "203.0.113.0/24"},
            ],
            documentation=documented_network(cidr="203.0.113.0/24"),
            networks=esi_network(cidr="192.0.2.0/24"),
        ))
        self.assertEqual(check.state, "declared_in_main")
        self.assertEqual(check.expected["vlan_subnet"], SUBNET)
        self.assert_source(check, "VLAN AURORA-DEV-WORKLOAD0")
        self.assertNotIn("documented_cidr", check.expected)

    def test_documented_id_selects_differently_named_vlan_before_esi(self):
        check = ingress_check(NetworkInputs(
            vlans=[{"name": "AURORA-LEGACY", "id": 720, "subnet4": SUBNET}],
            documentation=documented_network(),
            networks=esi_network(cidr="203.0.113.0/24"),
        ))
        self.assertEqual(check.state, "declared_in_main")
        self.assertEqual(check.expected["vlan_subnet"], SUBNET)
        self.assert_source(check, "VLAN AURORA-LEGACY (VLAN 720 from "
            f"oac-infra {HARDWARE_NETWORK_DOC_PATH})")

    def test_documentation_cidr_disagreement_keeps_switch_subnet(self):
        client = NetworkInputs(
            vlans=[{"name": "AURORA-LEGACY", "id": "720", "subnet4": SUBNET}],
            documentation=documented_network(cidr="203.0.113.0/24"),
        )
        check = ingress_check(client)
        self.assertEqual(check.state, "declared_in_main")
        self.assertEqual(check.expected["network_subnet"], SUBNET)
        self.assertEqual(check.expected["documented_cidr"], "203.0.113.0/24")
        self.assertIn("Documentation lists CIDR 203.0.113.0/24", check.reason)
        self.assertIn(f"using vlans.yaml subnet4 {SUBNET}", check.reason)
        # An address in only the documentation CIDR must still fail.
        self.assertEqual(ingress_check(client, pool="203.0.113.10").state, "value_mismatch")

    def test_documented_id_absent_from_switches_falls_through(self):
        for networks, expected in ((esi_network(), "declared_in_main"), (None, "unknown")):
            with self.subTest(networks=networks):
                check = ingress_check(NetworkInputs(
                    vlans=[{"name": "AURORA-LEGACY", "id": 721, "subnet4": SUBNET}],
                    documentation=documented_network(), networks=networks,
                ))
                self.assertEqual(check.state, expected)
                if networks:
                    self.assert_source(check, f"network {WORKLOAD} from oac-infra {ESI_NETWORKS_PATH}")

    def test_documentation_requires_exact_normalized_name_without_aliases(self):
        for name in ("Aurora Dev Workload", "Aurora Dev Workload0 Extra", "Aurora Development Workload0"):
            with self.subTest(name=name):
                check = ingress_check(NetworkInputs(
                    vlans=[{"name": "AURORA-LEGACY", "id": 720, "subnet4": SUBNET}],
                    documentation=documented_network(name=name),
                ))
                self.assertEqual(check.state, "unknown")

    def test_network_without_any_vlan_uses_own_cidr(self):
        check = ingress_check(NetworkInputs(networks=esi_network()))
        self.assertEqual(check.state, "declared_in_main")
        self.assertEqual(check.expected["network_subnet"], SUBNET)
        self.assert_source(check, f"network {WORKLOAD} from oac-infra {ESI_NETWORKS_PATH}")

    def test_extra_route_containing_address_does_not_replace_network_cidr(self):
        check = ingress_check(NetworkInputs(networks=esi_network(
            cidr="203.0.113.0/24", destination=SUBNET,
        )))
        self.assertEqual((check.state, check.severity), ("value_mismatch", "blocking"))
        self.assertEqual(check.expected["network_subnet"], "203.0.113.0/24")

    def test_network_key_must_match_exactly_including_case(self):
        for name in (WORKLOAD + "-extra", WORKLOAD.upper()):
            with self.subTest(name=name):
                self.assertEqual(ingress_check(NetworkInputs(
                    networks=esi_network(name=name),
                )).state, "unknown")

    def test_missing_network_preserves_pool_in_rendered_details(self):
        check = ingress_check(NetworkInputs())
        self.assertEqual(check.state, "unknown")
        self.assertEqual(check.actual, POOL)
        row = field_rows(check.to_dict())[0]
        self.assertIn("no matching workload network found", row[1])
        self.assertEqual(row[2], POOL)
        for rendered in (
            render_text(report_for(check), details=True), render_markdown(report_for(check)),
        ):
            rendered_row = next(line for line in rendered.splitlines() if "ingress.poolAddress" in line
                and "no matching workload network found" in line)
            self.assertIn(POOL, rendered_row)
            self.assertNotIn("not found", rendered_row)

    def test_hub_network_overlap_remains_blocking_for_every_source(self):
        for client in (
            NetworkInputs(vlans=[{"name": "AURORA-DEV-WORKLOAD0", "subnet4": SUBNET}]),
            NetworkInputs(
                vlans=[{"name": "AURORA-LEGACY", "id": 720, "subnet4": SUBNET}],
                documentation=documented_network(),
            ),
            NetworkInputs(networks=esi_network()),
        ):
            with self.subTest(files=client.files):
                check = ingress_check(client, machine_network="198.51.100.0/25")
                self.assertEqual((check.state, check.severity), ("value_mismatch", "blocking"))

    def test_existing_name_hit_does_not_fall_through_when_address_is_wrong(self):
        check = ingress_check(NetworkInputs(
            vlans=[{"name": "AURORA-DEV-WORKLOAD0", "subnet4": "203.0.113.0/24"}],
            documentation=documented_network(), networks=esi_network(),
        ))
        self.assertEqual((check.state, check.severity), ("value_mismatch", "blocking"))
        self.assertEqual(check.expected["network_subnet"], "203.0.113.0/24")

    def test_missing_or_unreadable_optional_sources_are_not_errors(self):
        for path in (HARDWARE_NETWORK_DOC_PATH, ESI_NETWORKS_PATH):
            with self.subTest(path=path):
                client = NetworkInputs(
                    documentation=documented_network(), networks=esi_network(), unreadable=[path],
                )
                check = ingress_check(client)
                self.assertEqual(check.state, "declared_in_main" if path == HARDWARE_NETWORK_DOC_PATH
                    else "unknown")

    def test_unreadable_vlan_file_does_not_prevent_esi_fallback(self):
        check = ingress_check(NetworkInputs(
            networks=esi_network(), unreadable=[ANSIBLE_SWITCHES_VLANS],
        ))
        self.assertEqual(check.state, "declared_in_main")

    def test_unreadable_sources_unknown_still_observes_pool(self):
        check = ingress_check(NetworkInputs(unreadable=[ANSIBLE_SWITCHES_VLANS]))
        self.assertEqual(check.state, "unknown")
        self.assertEqual(check.actual, POOL)
        self.assertIn("no matching workload network found", field_rows(check.to_dict())[0][1])

    def test_files_are_read_once_across_multiple_workloads(self):
        workloads = (WORKLOAD, "aurora-dev-workload1", "aurora-dev-workload2")
        client = NetworkInputs(
            documentation=documented_network(),
            networks=esi_network(name=workloads[1]),
        )
        checks = ingress_checks(client, workloads=workloads)
        self.assertEqual(len(checks), 3)
        for repository, path in (
            (OAC_INFRA_REPOSITORY, HARDWARE_NETWORK_DOC_PATH),
            (OAC_INFRA_REPOSITORY, ESI_NETWORKS_PATH),
            (ANSIBLE_SWITCHES_REPOSITORY, ANSIBLE_SWITCHES_VLANS),
        ):
            self.assertEqual(client.reads[repository, path], 1, path)

    def test_multiple_documentation_tables_with_reordered_columns(self):
        check = ingress_check(NetworkInputs(
            vlans=[{"name": "AURORA-LEGACY", "id": 720, "subnet4": SUBNET}],
            documentation=(
                documented_network(name="Aurora Other Workload0", vlan_id=721)
                + "\n| CIDR | Network Name | VLAN ID |\n| --- | --- | --- |\n"
                + f"| {SUBNET} | Aurora Dev Workload0 | 720 |\n"
            ),
        ))
        self.assertEqual(check.state, "declared_in_main")

    def test_esi_parser_scopes_to_locals_networks_and_ignores_comments_and_nesting(self):
        text = '''# locals { networks = { aurora-fake = { cidr = "192.0.2.0/24" } } }
/* locals { networks = { aurora-fake = { cidr = "192.0.2.0/24" } } } */
module "aurora-module" { networks = { aurora-fake = { cidr = "192.0.2.0/24" } } }
locals {
    unrelated = { aurora-fake = { cidr = "192.0.2.0/24" } }
    networks = {
        aurora-dev-workload0 = {
            extra_routes = [{ destination = "192.0.2.0/24", cidr = "203.0.113.0/24" }]
            cidr = "198.51.100.0/24" // own cidr
        }
        aurora-no-cidr = { extra_routes = [{ destination = "192.0.2.0/24" }] }
    }
}
'''
        self.assertEqual(parse_esi_networks(text), {WORKLOAD: SUBNET})


if __name__ == "__main__":
    unittest.main()
