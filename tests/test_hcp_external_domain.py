"""Offline hosted-cluster domain defaults using invented aurora-* clusters."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

import yaml

from moc_env.capture_live import CaptureError, _verify_identity
from moc_env.checks import StatusChecker
from moc_env.cross_repo import _moc_aws_checks
from moc_env.model import Environment
from moc_env.observed import effective_hcp_external_domain
from moc_env.repositories import MOC_AWS_REPOSITORY, MOC_KEYCLOAK_REPOSITORY, OAC_APPS_REPOSITORY

from test_inventory_inheritance import AuroraInventoryClient, inventory

ENVIRONMENT = "aurora-lab"
HUB = f"{ENVIRONMENT}-infra"
WORKLOAD = f"{ENVIRONMENT}-workload0"
INTERNAL = "internal.example.test"
EXTERNAL = "external.example.test"
HUB_PATH = f"hosted-clusters/{HUB}/values.yaml"
WORKLOAD_PATH = f"hosted-clusters/{HUB}/{WORKLOAD}/values.yaml"


def client_for(defaults, *, domain=INTERNAL, client_present=True):
    client = AuroraInventoryClient(inventory())
    client.files[OAC_APPS_REPOSITORY][HUB_PATH] = yaml.safe_dump(defaults)
    values = yaml.safe_load(client.files[OAC_APPS_REPOSITORY][WORKLOAD_PATH])
    values.update({
        "clusterName": WORKLOAD,
        "oauth": {"mocsso": {"enabled": True}},
        "dns": {"records": [{"hostname": f"api.{WORKLOAD}.{domain}"}]},
    })
    client.files[OAC_APPS_REPOSITORY][WORKLOAD_PATH] = yaml.safe_dump(values)
    cluster = WORKLOAD if client_present else HUB
    client.files[MOC_KEYCLOAK_REPOSITORY]["main.tf"] = (
        'locals {\n    aurora_client = {\n'
        f'        cluster_name = "{cluster}"\n'
        f'        openshift_redirect_uri = "https://oauth-{cluster}.{domain}:443/oauth2callback/mocsso"\n'
        f'        client_secret_name = "cluster/{HUB}/hostedcluster/{cluster}/keycloak-oidc"\n'
        '    }\n}\n'
    )
    client.files[MOC_AWS_REPOSITORY] = {
        "main.tf": (
            'locals {\n    aurora_hub = {\n'
            f'        cluster_name = "{HUB}"\n'
            '    }\n    aurora_workload = {\n'
            f'        cluster_name = "{WORKLOAD}"\n'
            '    }\n}\n'
        ),
        "cert-manager-policies.tf": (
            'locals {\n    aurora_policy = {\n'
            f'        policy_name = "cert-manager-{HUB}"\n'
            '    }\n}\n'
        ),
    }
    return client


class HcpExternalDomainTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        cache = patch.dict(os.environ, {"MOC_ENV_CACHE_DIR": directory.name})
        cache.start()
        self.addCleanup(cache.stop)
        self.environment = Environment(ENVIRONMENT, workload_clusters=(WORKLOAD,))

    def checks(self, client):
        report = StatusChecker(client, include_prs=False).run_workload(self.environment)
        return {check.id: check for check in report.checks}

    def test_internal_domain_supplies_matching_keycloak_and_identity_provider(self):
        checks = self.checks(client_for({"hcpInternalDomain": INTERNAL}))
        for check_id in ("workload.keycloak_oidc_client", "workload.identity_provider"):
            with self.subTest(check_id=check_id):
                self.assertEqual(checks[check_id].state, "declared_in_main")
                self.assertEqual(checks[check_id].severity, "info")
        self.assertEqual(
            checks["workload.keycloak_oidc_client"].expected["openshift_redirect_uri"],
            f"https://oauth-{WORKLOAD}.{INTERNAL}:443/oauth2callback/mocsso",
        )

    def test_missing_client_is_blocking_and_uses_internal_redirect_domain(self):
        checks = self.checks(client_for({"hcpInternalDomain": INTERNAL}, client_present=False))
        check = checks["workload.keycloak_oidc_client"]
        self.assertEqual((check.state, check.severity), ("missing", "blocking"))
        self.assertEqual(
            check.expected["openshift_redirect_uri"],
            f"https://oauth-{WORKLOAD}.{INTERNAL}:443/oauth2callback/mocsso",
        )

    def test_neither_domain_is_unknown_and_messages_name_both_keys(self):
        checks = self.checks(client_for({}))
        for check_id in (
            "workload.keycloak_oidc_client", "workload.identity_provider", "workload.dns_base_domain",
        ):
            with self.subTest(check_id=check_id):
                self.assertEqual(checks[check_id].state, "unknown")
                self.assertIn("hcpExternalDomain", checks[check_id].reason)
                self.assertIn("hcpInternalDomain", checks[check_id].reason)

    def test_explicit_external_domain_still_wins_over_internal_domain(self):
        defaults = {"hcpInternalDomain": INTERNAL, "hcpExternalDomain": EXTERNAL}
        checks = self.checks(client_for(defaults, domain=EXTERNAL))
        for check_id in (
            "workload.keycloak_oidc_client", "workload.identity_provider", "workload.dns_base_domain",
        ):
            with self.subTest(check_id=check_id):
                self.assertEqual(checks[check_id].state, "declared_in_main")
        self.assertEqual(
            checks["workload.keycloak_oidc_client"].expected["openshift_redirect_uri"],
            f"https://oauth-{WORKLOAD}.{EXTERNAL}:443/oauth2callback/mocsso",
        )
        description = checks["workload.dns_base_domain"].verifies
        self.assertIn(f"hcpExternalDomain `{EXTERNAL}` taken from", description)
        self.assertNotIn("defaulting", description)

    def test_empty_or_nonstring_external_domain_defaults_in_one_shared_helper(self):
        for external in (None, "", False, 7, [], {}):
            with self.subTest(external=external):
                defaults = {"hcpInternalDomain": INTERNAL, "hcpExternalDomain": external}
                self.assertEqual(effective_hcp_external_domain(defaults), INTERNAL)
        for defaults in (None, [], {}, {"hcpInternalDomain": ""}, {"hcpInternalDomain": 7}):
            with self.subTest(defaults=defaults):
                self.assertIsNone(effective_hcp_external_domain(defaults))
        self.assertEqual(effective_hcp_external_domain({"hcpExternalDomain": EXTERNAL}), EXTERNAL)

    def test_dns_description_explains_defaulted_domain(self):
        for external in (None, ""):
            with self.subTest(external=external):
                checks = self.checks(client_for({
                    "hcpInternalDomain": INTERNAL, "hcpExternalDomain": external,
                }))
                check = checks["workload.dns_base_domain"]
                self.assertEqual(check.state, "declared_in_main")
                self.assertEqual(check.expected["hcpExternalDomain"], INTERNAL)
                self.assertIn(
                    f"hcpExternalDomain defaulting to hcpInternalDomain `{INTERNAL}`", check.verifies
                )
                self.assertNotIn("an unknown hcpExternalDomain", check.verifies)

    def test_expected_cert_manager_policy_uses_effective_domain(self):
        for defaults, domain in (
            ({"hcpInternalDomain": INTERNAL}, INTERNAL),
            ({"hcpInternalDomain": INTERNAL, "hcpExternalDomain": EXTERNAL}, EXTERNAL),
        ):
            with self.subTest(defaults=defaults):
                checks = _moc_aws_checks(client_for(defaults), self.environment, None, defaults)
                check = next(item for item in checks if item.id == "workload.moc_aws_cert_manager_policy")
                self.assertEqual((check.state, check.severity), ("missing", "blocking"))
                self.assertEqual(check.expected["zone_name"], domain)
                self.assertEqual(check.expected["cluster_subdomain"], f"{WORKLOAD}.{domain}")

    def test_capture_identity_uses_the_same_domain_default_and_external_override(self):
        for external, domain in ((None, INTERNAL), ("", INTERNAL), (7, INTERNAL), (EXTERNAL, EXTERNAL)):
            with self.subTest(external=external):
                client = client_for({"hcpInternalDomain": INTERNAL, "hcpExternalDomain": external})
                manifest = {"api_url": f"https://api-external-{WORKLOAD}.{domain}:6443"}
                _verify_identity(manifest, client, ENVIRONMENT, WORKLOAD, None, False)
                self.assertTrue(manifest["identity_verified"])
                self.assertNotIn("identity_reason", manifest)

    def test_capture_hub_identity_uses_cluster_domain(self):
        client = AuroraInventoryClient(inventory())
        client.files[OAC_APPS_REPOSITORY][f"values/{HUB}/local-cluster/cluster-certificates.yaml"] = yaml.safe_dump(
            {"clusterDomain": "hub.example.test"})
        manifest = {"api_url": "https://api.hub.example.test:6443"}
        _verify_identity(manifest, client, ENVIRONMENT, None, HUB, False)
        self.assertTrue(manifest["identity_verified"])

    def test_capture_hub_identity_rejects_ip_live_host_against_dns_declaration(self):
        client = AuroraInventoryClient(inventory())
        path = f"values/{HUB}/local-cluster/cluster-certificates.yaml"
        client.files[OAC_APPS_REPOSITORY][path] = yaml.safe_dump(
            {"clusterDomain": "hub.example.test"})
        manifest = {"api_url": "https://203.0.113.10:6443"}
        with self.assertRaises(CaptureError) as raised:
            _verify_identity(manifest, client, ENVIRONMENT, None, HUB, False)
        message = str(raised.exception)
        self.assertIn("203.0.113.10", message)
        self.assertIn("DNS name", message)
        self.assertIn(path, message)

    def test_capture_hub_identity_fails_closed_when_declaration_is_missing(self):
        client = AuroraInventoryClient(inventory())
        manifest = {"api_url": "https://api.hub.example.test:6443"}
        with self.assertRaisesRegex(CaptureError, "declared API address unavailable"):
            _verify_identity(manifest, client, ENVIRONMENT, None, HUB, False)

    def test_capture_hub_identity_rejects_the_wrong_cluster(self):
        client = AuroraInventoryClient(inventory())
        client.files[OAC_APPS_REPOSITORY][f"values/{HUB}/local-cluster/cluster-certificates.yaml"] = yaml.safe_dump(
            {"clusterDomain": "hub.example.test"})
        manifest = {"api_url": "https://api.other.example.test:6443"}
        with self.assertRaisesRegex(CaptureError, "does not match declared API hosts"):
            _verify_identity(manifest, client, ENVIRONMENT, None, HUB, False)

    def test_capture_hub_identity_skip_is_the_explicit_override(self):
        client = AuroraInventoryClient(inventory())
        manifest = {"api_url": "https://api.anything.example.test:6443"}
        _verify_identity(manifest, client, ENVIRONMENT, None, HUB, True)
        self.assertIs(manifest["identity_verified"], False)
        self.assertEqual(manifest["identity_reason"], "skipped with --skip-identity-check")
