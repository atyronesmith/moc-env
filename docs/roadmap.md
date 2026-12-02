# `moc-env` roadmap

## Direction

`moc-env` remains one CLI with separate hub-cluster and hosted-workload-cluster
check suites. The implementation moves through three connected capabilities:

1. **Observe** current repository configuration.
2. **Declare** reviewed desired state in YAML.
3. **Converge** by planning and, only after explicit action, generating PRs.

Ordinary status, export, check, plan, and local-generation commands must not
push, create PRs, approve, merge, comment, or force-push anything.

## Status at a glance

| Capability | Status |
|---|---|
| Fleet, environment, hub, and workload status reports | Complete |
| Issue, repository, pull-request, and source-provenance observations | Complete |
| Hub, workload, and Environment export, validation, and comparison | Complete |
| Read-only infrastructure change planning | Complete |
| Live snapshot capture and offline verification | Complete |
| KubeVirt-hosted workload checks | Complete |
| Chart inventory, per-cluster detail, reference, overrides, and page | Complete |
| Chart-values discovery and generated documentation | Complete |
| Local branch and commit generation | Planned (placeholder) |
| Generated-change validation | Planned |
| Coordinated PR publication | Planned |
| Slack status publishing | Planned (placeholder) |
| Operational hardening | Partial |

Everything through Phase 8 is implemented, as are live snapshot capture and
verification. Phases 9–11 describe future mutating workflows and are not
available in the current CLI. `generate-infra` and `publish slack` exist only as
placeholders that print a coming-soon message and exit 2. Slack status
publishing has app-setup and scope documentation but no publishing code yet.

## Dependency policy

The runtime is standard-library Python plus **PyYAML**. PyYAML is approved for
repository YAML parsing and is locked with `uv.lock`. Any additional runtime
dependency requires an explicit design decision; prefer extending the existing
model and renderers first.

## Phase 0 — stabilize the current foundation

**Status:** complete

The first stabilization slice:

- introduced a normalized `InfraObservation` model;
- moved `oac-infra` repository reads and YAML normalization out of check
  generation;
- moved the offline GitHub fixture into a reusable test module;
- added CLI dispatch tests for `list`, text, JSON, Markdown, and output files;
- added an observation-reader test for inventory, hub inventory, and hub
  variables;
- verified that live `bu-ist-demo` stdout remains byte-for-byte unchanged.

The deferred Phase 0 hardening is also complete:

- move issue, Keycloak, `oac-apps`, and pull-request reads behind normalized
  observation models;
- add no-network tests for check branches covering declared, missing, and
  partial repository state;
- add parser tests for supported inventory roots and unsupported YAML shapes.

## Phase 1 — complete the observed-state model

**Status:** complete

Extend the normalized model before adding export commands:

```text
GitHub repositories
  → repository readers
  → ObservedInfraCluster
  → check suite
  → status report
```

Implemented:

- issue observation;
- Keycloak OIDC observation;
- `oac-apps` path and pull-request observations;
- `ObservedWorkloadCluster`;
- `ObservedEnvironment`;
- source provenance for every extracted value.

Every observation field should distinguish `exact`, `inferred`, and
`unsupported` extraction confidence.

The completed model uses `SourceValue` for repository-extracted structural
fields as well as scalar values. Requested cluster names are marked `inferred`;
values extracted from a supported YAML shape are marked `exact`; values that
cannot be extracted from an unsupported YAML shape are represented explicitly
and marked `unsupported`.

## Phase 2 — `export-infra`

**Status:** complete

Add a deterministic read-only exporter:

```sh
uv run moc-env export-infra bu-ist-demo
uv run moc-env export-infra bu-ist-demo \
  --output desired-state/infra-clusters/bu-ist-demo-infra.yaml
```

The generated `InfraCluster` YAML is a draft normalized snapshot of repository
state, not a claim that a cluster is deployed. It must:

- sort and render fields deterministically;
- preserve source provenance;
- mark inferred values;
- represent unsupported or ambiguous fields explicitly;
- omit timestamps unless explicitly requested.

The exporter emits a versioned `moc-env/v1alpha1` `InfraCluster` document.
Every repository-derived field retains its repository/path/ref provenance and
extraction confidence. Derived environment, cluster, path, and domain values
are marked `inferred`; ambiguous boot-image selections and values from
unsupported YAML shapes are represented with null values and `unsupported`
confidence. Output is sorted deterministically and contains no generation
timestamp.

## Phase 3 — desired-state validation

**Status:** complete

Add:

```sh
uv run moc-env validate desired-state/infra-clusters/bu-ist-demo-infra.yaml
```

Validate:

- required metadata;
- required network and domain fields;
- IP and CIDR syntax;
- environment and hub-cluster naming consistency;
- duplicate keys;
- unknown fields, warning rather than silently accepting them;
- secret-like fields, rejecting them.

Validation is local and read-only. It accepts the Phase 2 `InfraCluster` export
schema, rejects duplicate YAML keys and secret-like field names, checks naming
and domain consistency, validates IP and CIDR syntax, and rejects unsupported
required values. Unknown fields produce warnings without failing validation.
Validation results retain a detailed per-check ledger. Text, JSON, and
standalone Markdown output are available; invalid documents return exit code 2.

## Phase 4 — `check-infra`

**Status:** complete

Compare reviewed desired state to current merged repository state:

```sh
uv run moc-env check-infra \
  desired-state/infra-clusters/bu-ist-demo-infra.yaml
```

Comparison states:

- `matches_main`
- `missing_from_main`
- `value_mismatch`
- `unexpected_in_main`
- `unsupported_check`
- `ambiguous`
- `pr_open`

A YAML exported from current state should report supported fields as matching.
Changing one desired value should produce exactly one `value_mismatch`.

The comparison validates the desired-state document first, reads the current
`oac-infra` observation, and optionally reads relevant `oac-apps` pull
requests. It compares supported metadata, inventory, hub inventory, domain,
network, cluster, host, and boot-image fields. Text, JSON, and Markdown output
are available. Hard differences return exit code 1; an open relevant pull
request without a hard difference returns exit code 0.

## Phase 5 — workload export

**Status:** complete

Add:

```sh
uv run moc-env export-workload bu-ist-demo workload0
```

Extract:

- workload host group and host count;
- boot image;
- machine inventory;
- hosted-cluster values;
- workload component values;
- workload applications;
- references to the parent hub cluster.

Missing values must remain explicit; they must not disappear from the YAML.

The exporter emits a versioned `moc-env/v1alpha1` `WorkloadCluster` document.
It records the parent hub cluster, host group and count, machine inventory,
boot image, hosted-cluster values, component values, application paths, and
repository/path/ref provenance. Missing GitOps scopes remain explicit with
`present: false`; ambiguous boot-image selections are represented with an
unsupported selected value. Output is deterministic and contains no generation
timestamp.

## Phase 6 — `check-workload`

**Status:** complete

Add:

```sh
uv run moc-env check-workload \
  desired-state/workload-clusters/bu-ist-demo-workload0.yaml
```

Cross-check:

- referenced hub cluster exists;
- names are consistent;
- networks are compatible;
- boot image is cluster-specific;
- hosted-cluster and component values exist;
- applications reference the correct infra and workload clusters;
- identity and domain references are consistent.

The workload check validates the document structure, reads current `oac-infra`
and `oac-apps` observations, and compares the workload against its parent.
It checks parent existence, naming, parent domain and machine-network
references, inventory and host count, boot-image specificity, hosted-cluster
and component values, application path references, and relevant pull requests.
Application absence is valid when desired state records it as absent. Text,
JSON, and Markdown output are available; hard differences return exit code 1.

Workload checks follow the declared platform and inventory rather than assuming
every workload is bare metal:

- KubeVirt-hosted workloads are checked against their infrastructure cluster,
  its component values, and its KubeVirt kubeconfig secret; bare-metal-only
  ingress-pool and Pure realm checks are skipped for them;
- inventory variables are inherited from ancestor groups, and host details show
  the inherited management value;
- GPU support is evaluated from the `massopen.cloud/feature-gpu` cluster label
  and inventory evidence, with unclassified OpenStack hosts reported as
  unknown rather than unsupported;
- workload networks are resolved by documented VLAN ID and ESI network, so
  ingress checks use the workload's own subnet instead of a substring match on
  its name;
- `hcpExternalDomain` defaults to `hcpInternalDomain` when it is not set.

## Live snapshot verification

**Status:** complete

Repository-only commands remain the default. Two opt-in commands compare merged
declarations with a captured cluster:

```sh
uv run --locked moc-env capture-live bu-ist-demo --workload workload0 \
  --out /private/tmp/bu-ist-demo-snapshot
uv run --locked moc-env verify-live bu-ist-demo --workload workload0 \
  --snapshot /private/tmp/bu-ist-demo-snapshot
```

`capture-live` is the only cluster boundary: it runs `oc get ... -o json`, never
reads or writes kubeconfig or tokens, requests only the kinds deployed charts
reference, and verifies the API host against the declared cluster domains before
writing a snapshot. `verify-live` never invokes `oc` or contacts a cluster; it
compares the offline snapshot with declarations read from GitHub, a
`--repository-root`, or the response cache. Snapshots must stay outside this
repository. Progress, `--verbose`, and stage timings are available without
changing report bytes. The full design is captured in
[live-verification.md](design/live-verification.md).

## Chart inventory and reference

**Status:** complete

The `charts` command reports how `oac-apps` composes each cluster:

```sh
uv run moc-env charts
uv run moc-env charts --view cluster bu-ist-demo
uv run moc-env charts --view overrides bu-ist-demo
uv run moc-env charts --view reference --output reports/chart-reference.md
uv run moc-env charts --view page --local oac-apps=../oac-apps --output page.md
```

The summary view covers workload and hub matrices, feature and group chart
lists, undeployed charts, library charts, and KubeVirt infrastructure clusters
as a table of the guests they host. The cluster view shows one section per
cluster with its ApplicationSet, placement, feature label, values files, and
unmet required values. The reference view documents hub and workload chart
groups, optional feature labels, and one values table per deployed chart,
including conditional requirements, section defaults, commented-out key
examples, and links to each chart's values files. The overrides view compares
each chart's deployment value files with its chart defaults and reports changed
and added keys. The page view assembles the summary, per-cluster values, and
reference into one Markdown document for ops-docs. Managed charts are resolved
per ApplicationSet generator, and gated workload generators are documented as
their own set.

Every view supports repeatable `--chart` filtering, deterministic command
reproduction in the header, and repeatable `--local REPO=PATH` options. A local
checkout reads files with no network access or credential lookup, records its
`HEAD` commit and uncommitted changes in the footer, and is mutually exclusive
with `--ref` for the same repository; `--local` is not available on other
commands. Text and JSON remain available alongside Markdown, except the page
view, which is Markdown only.

## Chart-values documentation

**Status:** complete

The implemented design is captured in
[chart-values-documentation-plan.md](design/chart-values-documentation-plan.md). It
separates human-authored variable explanations from refreshable repository
discovery and assembles the final guide from both layers.

The read-only command explains how values are organized in `oac-apps`:

```sh
uv run moc-env document-values
```

The command reads all merged-`main` values files and generates an
environment-independent Markdown reference for five scopes:

- hub-wide values;
- hub local-cluster values;
- hosted-cluster-default values;
- hosted-cluster values;
- workload-component values.

Keys are aggregated across environments. Manual definitions provide the
reviewed narrative, defaults, relationships, and evidence; discovery adds the
scopes, charts, types, and file counts where each key currently appears.
Source references use compact in-document links and a single source appendix
rather than per-variable URLs. Variables without manual definitions remain in an
uncurated section. List-valued settings are expanded with `[]` keys, so fields
inside repeated objects such as node pools and DNS records are documented
individually. The guide does not print an environment's current values.
Unsupported YAML shapes remain explicit, and the guide does not replace
upstream Helm chart documentation.

The local documentation catalog can be refreshed from the clones under
`../MOC`:

```sh
uv run moc-env refresh-doc-catalog
```

The refresh records each source’s repository HEAD SHA, content hash, and cached
document text under `.cache/doc-catalog/`. Manual definitions are not modified.

Manual definitions can also be reconciled with the local `oac-apps` clone:

```sh
uv run moc-env discover-values
```

The discovery report identifies variables without manual definitions, manual
entries without current occurrences, changed or missing evidence, default
conflicts, and unsupported YAML files. Manual definitions are never overwritten.

## Phase 7 — environment bundles

**Status:** complete

Add one environment YAML that references one hub cluster and one or more
workload clusters:

```yaml
apiVersion: moc-env/v1alpha1
kind: Environment
metadata:
  name: bu-ist-demo
spec:
  issue: https://github.com/CCI-MOC/MOC-issues/issues/666
  hubCluster: bu-ist-demo-infra
  workloadClusters:
    - name: bu-ist-demo-workload0
      parentHubCluster: bu-ist-demo-infra
  domain: bu-ist-demo.int.massopen.cloud
  network:
    machineNetwork: 10.20.26.0/23
```

Export the draft bundle, validate it, and compare it with merged `main`:

```sh
uv run moc-env export-environment bu-ist-demo
uv run moc-env validate desired-state/environments/bu-ist-demo.yaml
uv run moc-env check-environment \
  desired-state/environments/bu-ist-demo.yaml
```

Validation checks the document schema, source provenance, issue URL, hub and
workload naming, parent-child references, duplicate workloads, domain syntax,
machine-network CIDR, unknown fields, and secret-like field names. Comparison
cross-checks those references against current issue, inventory, domain,
network, and GitOps observations. Text, JSON, and Markdown reports are
available.

## Phase 8 — change planning

**Status:** complete

Planning remains read-only:

```sh
uv run moc-env plan-infra \
  desired-state/infra-clusters/bu-ist-demo-infra.yaml
```

The plan identifies each repository, branch, changed path, operation, reason,
and dependency. It maps comparison differences to `create`, `update`, `delete`,
and `manual_review` operations, derives repository and path targets from
desired-state provenance, and uses one deterministic branch per repository by
default. Text, JSON, and Markdown output are available. Matches and open pull
requests do not become repository-change operations.

For same-repository review sequencing, a later enhancement can support optional
stacked branches:

```text
main
 └── add-bu-ist-demo-infra-inventory
      └── add-bu-ist-demo-infra-hub-values
           └── add-bu-ist-demo-infra-gitops
```

Stacking is optional; the default is one branch per repository.

## Phase 9 — local change generation

**Status:** not implemented

The CLI exposes `generate-infra` as a placeholder. It prints
`Coming soon... Generate hub config from a single file.` and exits 2 without
reading or writing anything.

Planned command to generate local branches without pushing:

```sh
uv run moc-env generate-infra \
  desired-state/infra-clusters/bu-ist-demo-infra.yaml \
  --output-worktree generated-changes
```

Output:

```text
generated-changes/
  oac-infra/
  moc-keycloak/
  oac-apps/
```

Each repository contains a deterministic local branch and commit. The command
must not push or create PRs.

## Phase 10 — local plan validation

**Status:** not implemented

Planned command:

```sh
uv run moc-env validate-plan generated-changes
```

Validate:

- YAML syntax;
- Terraform format where applicable;
- desired-state schemas;
- whitespace and Git diffs;
- repository tests where available;
- cross-repository consistency;
- generated PR bodies.

## Phase 11 — publish coordinated PR sets

**Status:** not implemented

Only this phase would mutate GitHub:

```sh
uv run moc-env publish-plan generated-changes \
  --draft \
  --create-prs
```

It pushes local branches and creates draft PRs. It must never approve, merge,
close, reopen, or force-push a PR. Each PR links the MOC issue, desired-state
source, changed files, validation results, and related PRs in dependency order.

## Slack status publishing

**Status:** planned

A future outbound-only integration would publish status digests without changing
the existing read-only commands. The planned path is:

`moc-env publish slack` is already a placeholder command. It prints
`Coming soon... Post the current status to the Slack canvas.` and exits 2
without contacting Slack.

1. `moc-env status <environment> --format json --output <file>` produces the
   machine-readable report that already exists.
2. A digest renderer turns that report into Block Kit: phase summary, gap count,
   top next actions, and a link to the full report.
3. A publisher posts the digest, optionally uploads the Markdown report, and
   optionally creates or updates a channel canvas.
4. A scheduled GitHub Actions workflow runs both steps with GitHub and Slack
   tokens supplied as secrets.

Publishing remains a separate, explicit step; ordinary status, export,
validate, and plan commands stay offline and read-only. App creation, scopes,
installation, verification, token storage, visibility, and fallbacks are
documented in [slack-app-setup.md](slack-app-setup.md). No publishing code
exists yet.

## Phase 12 — operational hardening

**Status:** partial

Implemented:

- repository response caching, commit-tarball reads by default, immutable-SHA
  cache hits, `--offline`, and `--refresh`;
- rate-limit preflight, retry, and backoff;
- deterministic report, export, comparison, plan, chart reference, and
  chart-values output, including report snapshots through `--output`;
- GitHub Actions CI that runs `uv sync --locked` and `make check` on Ubuntu;
- user documentation for credentials, schemas, status, export, validation,
  comparison, planning, live snapshot verification, chart
  inventory/reference/overrides/page, chart-values discovery, and Slack app
  setup, plus a command-by-command reference in
  [commands.md](commands.md);
- design rationale, verification records, and acceptance criteria under
  [design/](design/README.md).

Remaining:

- bounded concurrent repository reads;
- separate read and write credential scopes, after a mutating command exists;
- dry-run output for each future mutating command;
- documentation for local change generation, generated-change validation, and
  coordinated PR publication when those phases are implemented.
