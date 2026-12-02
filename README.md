# moc-env

`moc-env` is a read-only Python CLI that reports the repository configuration
state of Mass Open Cloud environments by reading public CCI-MOC GitHub
repositories. It distinguishes what an issue requests, what is declared in
merged `main` branches, and what exists only in an open pull request. It does
not claim that a cluster is deployed, healthy, or compliant, and it does not
mutate GitHub. Existing reporting commands never connect to a live cluster;
the opt-in `capture-live` command uses an already logged-in `oc` session to
collect a read-only snapshot for offline `verify-live` comparisons.

Current capabilities include fleet and per-environment status, hub/workload
desired-state export, validation and comparison, read-only change planning,
chart inventory and chart-value reference generation, and a filterable Markdown
reference for every deployed `oac-apps` chart.

## Cluster terms

- **Hub**: runs ACM and the hosted control planes.
- **Workload cluster**: a hosted cluster of a hub.
- **Infrastructure cluster**: a workload cluster whose OpenShift Virtualization runs the worker VMs of KubeVirt hosted clusters on the same hub; this is a role, not a third kind of cluster.

See [hub-cluster terminology](docs/hub-cluster-terminology.md) for details and naming compatibility.

## Quickstart

Install the locked environment and verify the command:

```sh
uv sync
uv run moc-env --help
```

List every discovered hub and workload cluster:

```sh
uv run moc-env list
```

Print the fleet-wide repository status:

```sh
uv run moc-env status
```

Inspect one environment:

```sh
uv run moc-env status bu-ist-demo
```

Read the report from top to bottom: the `RESULT` line gives the number of
blocking and advisory gaps, the phase table shows where each scope stands, and
`NEXT` lists repository actions in dependency order. The
[Reading a status report](docs/user-guide.md#reading-a-status-report) section
explains each part with a complete example.

Print which charts each cluster receives from `oac-apps`:

```sh
uv run moc-env charts
```

Print one cluster's received charts, including the ApplicationSet, placement,
feature label, values files, and unmet required values:

```sh
uv run moc-env charts --view cluster bu-ist-demo
```

Generate the environment-independent chart reference, or limit its tables to
selected charts:

```sh
uv run moc-env charts --view reference --output reports/chart-reference.md
uv run moc-env charts --view reference \
  --chart hcp-config --chart metallb \
  --output reports/chart-reference-hcp-metallb.md
```

The reference lists hub and workload chart groups, optional features and their
labels, then one values table per deployed chart. It explains `(section)` and
`(commented out)` defaults, shows known conditional requirements, and warns on
stderr about required keys that upstream `values.yaml` files leave undescribed.
The filtered footer distinguishes omitted deployed charts from undeployed and
library charts.

Generate the broader, topic-first chart-values guide:

```sh
uv run moc-env document-values --output reports/chart-values.md
```

## Sample text report

```text
bu-ist-demo · hub + workload · repo config as of 2026-11-16 12:34:56 UTC
MOC-issues@1111111  ansible-switches@8888888  everpure-moc@5555555  moc-aws@6666666
moc-dns@7777777  moc-keycloak@4444444  oac-apps@3333333  oac-infra@2222222  issue #666 (open)

RESULT: 8 blocking gaps (workload 3) · 0 advisories · 16 of 29 checks pass
UNKNOWN: Workload API address network: hosted-clusters/bu-ist-demo-infra/bu-ist-demo-…

PHASE                        HUB bu-ist-demo-infra           WORKLOAD bu-ist-demo-workload0
1 Host inventory entry in…   OK      1 hosts                 OK      1 hosts
2 Hub-image inventory entry… OK      6/6 variables           WARNING partial
3 Cluster discovery image…   WARNING partial                 –
4 Keycloak OIDC client /…    OK      1/1 checks              –
5 GitOps values and…         FAIL    none                    OK      1/2 variables
6 oac-apps values            –                               UNKNOWN unknown
7 Shared-service…            –                               OK      3/3 checks

NEXT
  1. [oac-infra] Generate and publish the parent hub's agent discovery ISO, then replace the
  generic boot_image_url for every host in the workload cluster group. (after 2)
       guide: docs/workload-cluster-deployment.md → Infrastructure Configuration
  2. [oac-infra] Generate and publish a hub-specific discovery ISO, then replace the generic
  boot_image_url for every host in the hub cluster group.
       guide: docs/infra-cluster-deployment.md → Cluster Deployment

NOT CHECKED — verify by hand:
  Configure cluster and storage networks and firewalls for bu-ist-demo-infra; Store the
  bu-ist-demo-infra SSH key and kubeadmin credentials in AWS Secrets Manager; Place the pull
  secret and SSH key under hub-images/credentials/bu-ist-demo-infra

Details:  moc-env status bu-ist-demo --details
Markdown: moc-env status bu-ist-demo --format markdown --output report.md
```

## Live snapshots (opt-in)

```sh
uv run moc-env capture-live oac-prod --workload workload0 --out ~/moc-snapshots/oac-prod-workload0
uv run moc-env verify-live oac-prod --workload workload0 --snapshot ~/moc-snapshots/oac-prod-workload0
uv run moc-env capture-live oac-prod --hub --out ~/moc-snapshots/oac-prod-hub
uv run moc-env verify-live oac-prod --hub --snapshot ~/moc-snapshots/oac-prod-hub
```

Snapshots contain real cluster names and the capturing user's identity and must not be committed.
Without `--out`, `capture-live` writes under `./snapshots/` with a
scope-and-timestamped directory name.

Only capture accesses the cluster. Verification reads the snapshot and declared
repositories; use `--repository-root <dir>` with local `oac-apps/` and
`oac-infra/` directories to avoid network access entirely. Text is the default;
`--format json|markdown` and `--output` follow the existing report conventions.
Hub verification reports RBAC-forbidden chart evidence as `forbidden` without
failing the overall status; it never treats that evidence as a match.
See [Live snapshot verification](docs/design/live-verification.md) for
credential safety, coverage, verdicts, synthetic fixtures, and the exact
capture command forms.

## Authentication

- Public repositories can be read without a token, but GitHub allows only 60 unauthenticated REST requests per hour.
- A token is optional for occasional use; recommended for frequent runs or on a shared network address (VPN, office NAT). Set a read-only `GITHUB_TOKEN` or log in with GitHub CLI.
- Detailed Bitwarden Secrets Manager and macOS Keychain setup is in the [user guide](docs/user-guide.md#authentication).
- A token needs only public-repository read access to contents, issues, pull requests, and metadata.
- Never place a token in a command-line argument or commit it to the repository.

Repository reads default to `--backend tarball`: resolve each ref once, download
its commit archive, and reuse the local tree (keeping the three most recently
used commits per repository under the existing cache root). Use `--backend api`
for the original per-file reader. Pull requests and issues always use the API.
Transient archive download failures fall back to the API only with a token;
without one, set a token or retry later. Downloads are not automatically retried.

## Documentation

- [User guide](docs/user-guide.md) — setup, authentication, workflows, report interpretation, options, and troubleshooting.
- [Command reference](docs/commands.md) — every CLI command, its scope, outputs, exit codes, and audit status.
- [Chart inventory and reference](docs/user-guide.md#chart-inventory-and-reference) — summary, cluster, and per-chart reference views.
- [Roadmap](docs/roadmap.md) — milestone history, current status, and planned work.
- [Hub-cluster terminology](docs/hub-cluster-terminology.md) — hub, hosted, workload, and compatibility naming.
- [Slack app setup](docs/slack-app-setup.md) — creating the bot app for status report publishing.
- [Design notes](docs/design/README.md) — design rationale, verification records, and acceptance criteria.
- [Contributing](CONTRIBUTING.md) — local checks, pull-request expectations, and commit conventions.
- [Security policy](SECURITY.md) — private vulnerability reporting and credential-handling guidance.

Developers can run the full lint, type-check, coverage, test, and packaging gate with
`make check`, and regenerate the offline sample reports with
`make sample-reports`. Those fixture samples live under `docs/samples/`.
Run CLI commands through `make cli ARGS="charts --view page"` or invoke
`moc-env` directly.

`make sample-live` generates real chart and status output in `SAMPLE_DIR`
(default `reports/samples`). It is not kept current automatically.
`make update-samples` copies the four generated files to `EXAMPLE_DIR`
(default `docs/examples`) for manual diff review. See the
[live examples README](docs/examples/README.md) before publishing a refresh.
