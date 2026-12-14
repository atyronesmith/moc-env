# `moc-env` user guide

`moc-env` is a read-only CLI for understanding the configuration state of MOC
environments from public CCI-MOC GitHub repositories. It answers three distinct
questions:

1. What does the MOC issue request?
2. What is declared in merged repository `main` branches?
3. What exists only in an open pull request?

The tool intentionally does not claim that a cluster is deployed, healthy, or
compliant. It reports repository configuration evidence.

## When to use each command

For the complete per-command reference, including audit status, scope, and exit
codes, see [commands.md](commands.md). The table below is the short workflow
view.

| Command | Use it to | Reads GitHub | Writes local files | Mutates MOC |
|---|---|---:|---:|---:|
| `moc-env list` | Discover hub and workload clusters | Yes | User cache | No |
| `moc-env status` | Show the fleet view of hub and workload clusters | Yes | User cache | No |
| `moc-env completion bash` | Print a Bash completion script | No | No | No |
| `moc-env completion zsh` | Print a Zsh completion script | No | No | No |
| `moc-env status ENV` | Inspect one environment's current configuration state | Yes | With `--output` | No |
| `moc-env status ENV --hub` | Inspect one environment's hub-cluster state | Yes | With `--output` | No |
| `moc-env status ENV --workload [NAME]` | Inspect one environment's workload-cluster state | Yes | With `--output` | No |
| `moc-env charts` | Show chart groups, feature labels, per-cluster received charts, or per-cluster value overrides | Yes | With `--output` | No |
| `moc-env diff ENV_A ENV_B` | Compare two environments' repository structure | Yes | With `--output` | No |
| `moc-env targets [ENV]` | Show which clusters the current `oc` login can reach (read-only identity reads) | Yes | No | No |
| `moc-env dns-check ENV` | Check that declared DNS names resolve to the declared addresses (system resolver and `dig`; needs `dig`) | Yes | With `--output` | No |
| `moc-env capture-live ENV` | Capture a read-only live snapshot with an existing `oc` session | Optional | New snapshot directory | No |
| `moc-env verify-live ENV` | Compare declarations with a live cluster (`--context NAME`) or a captured snapshot (`--snapshot DIR`) | Optional | With `--output` | No |

### Live snapshot progress

The opt-in `capture-live` and `verify-live` workflow is documented in
[Live snapshot verification](design/live-verification.md). Both commands show
concise progress on terminal stderr; `--progress` forces it on redirected
stderr too.
Verification reports elapsed time for reading declarations and checking charts.
During declaration reads, terminals rewrite one file-count line in place;
redirected stderr has no per-file updates.

Use `--verbose` to also show each file read and each chart checked. This flag
implies progress and leaves stdout reports and `--output` file bytes unchanged.
Per-chart lines show verdicts only; stage summaries carry the timings. Capture's
per-request oc progress is unchanged.

## Prerequisites and setup

Required:

- Python 3.11 or newer;
- [uv](https://docs.astral.sh/uv/) with the committed lockfile;
- Network access to `api.github.com` for environment listing, status,
  comparison, and chart inventory commands;
- Git for development.

Optional:

- `gh`, as a token source (`gh auth token`);
- `oc` with an existing login, for `capture-live` and `verify-live --context`.

Install and verify:

```sh
uv sync
uv run moc-env --help
```

Running `moc-env` with no arguments prints the same command catalog.

Or use Make:

```sh
make setup
make help
```

The test and packaging gate is:

```sh
make check
```

## Authentication

The CLI can read public GitHub repositories without a token, but GitHub's
unauthenticated REST quota is small. For repeated use, set a read-only
fine-grained personal access token in `GITHUB_TOKEN` or log in with GitHub CLI. When no token is
used, moc-env prints one warning with the remaining request quota after GitHub
supplies that header. Pass `--no-auth` to force unauthenticated access.
File contents are downloaded from `raw.githubusercontent.com` at the resolved
commit SHA, so they do not consume REST quota. The CLI reserves enough REST
quota for repository trees before starting, skips pull-request discovery when
unauthenticated, and stops without spending calls if the quota is too small.
If unauthenticated quota is already exhausted but the repository trees are
cached, the cached snapshots are used so a read-only report can still complete.

GitHub server errors (`5xx`) and connection failures are retried three times
with increasing delays. Pull-request lookup is optional: if it still fails,
the status report prints `Pull requests: unavailable (<reason>)` and continues
with the configuration checks. With the default `--fail-on never`, that report
exits `0`; a missing PR listing is not a configuration failure.

### GitHub response cache

GitHub-reading commands cache response bodies and ETags by URL under the
user-local cache directory, in `moc-env/github-responses.json`. Later requests
send `If-None-Match`; GitHub's uncounted `304 Not Modified` response serves the
cached body. Within one process, the same URL is never requested twice. The
cache never stores an Authorization header or token.

Raw file content pinned to a full 40-character commit SHA and a Git tree
pinned to a full commit SHA cannot change. When either has a cache entry, the
body is served from disk with no HTTP request at all. A branch name, tag,
short SHA, or pull-request ref in the SHA position is mutable and is
revalidated as usual, as is `/repos/<repo>/commits/<ref>`, so a new commit on
`main` is still seen.

Pass `--offline` to serve only cached responses; a miss fails clearly with exit
code `2`. Pass `--refresh` to ignore the disk cache and request current data;
per-process request deduplication still applies. These options are mutually
exclusive.

Pull-request file lists are cached only when the pull's head and base commit
identity is known (including base repository/ref when provided). Retargeting a
pull or changing either commit therefore invalidates the file-list entry.
Older head-only pull-request entries are ignored; an offline run must fetch a
fresh list first (in an online run) when the current pull identity is
incomplete or has no safe cache entry.

Identity changes also invalidate in-memory PR-file pages. If quota runs out
before all pages can be revalidated, PR discovery reports unavailable evidence
instead of treating stale URL-keyed pages as files for the new identity. An
already complete, identity-specific cached list remains usable offline.

When any response is served from disk cache without revalidation, the report
header identifies the repository with `from cache, fetched <time>`. The time
is the original fetch time, not the report-generation time; if several cached
responses from a repository are used, the oldest fetch time is shown. A
successfully revalidated `304` response does not trigger this stale-cache
notice. Older cache entries without a recorded fetch time say `unknown`.

Every command that creates a GitHub client ends on stderr with an accounting
line in this form:

```text
GitHub API: <n> requests, <m> counted against quota, <k> from cache
```

`requests` counts HTTP attempts to both `api.github.com` and
`raw.githubusercontent.com`, including raw-file downloads. `counted against
quota` counts only non-`304` GitHub REST API responses; the `/rate_limit`
preflight is free, and immutable-SHA raw downloads do not consume REST quota.
`from cache` counts response bodies served from the local cache, including
offline reads, SHA-pinned disk hits, and successful `304` revalidation.
Commands that do not create a GitHub client, such as completion when its
environment cache is already warm, do not print this line. With `--verbose`,
the command also lists each endpoint that was counted against quota.

For a reproducible measurement, on 2026-11-17 an authenticated run was made
with an isolated response cache. The counts below are observations for those
repository snapshots, not a fixed request budget:

| Command and mode | HTTP requests | Counted against quota | From cache |
|---|---:|---:|---:|
| `status oac-prod --no-prs` (cold) | 36 | 14 | 0 |
| `status oac-prod --no-prs` (warm) | 36 | 0 | 35 |
| `diff oac-prod bu-ist-demo` (cold) | 123 | 17 | 0 |
| `diff oac-prod bu-ist-demo` (warm) | 123 | 0 | 123 |
| `diff oac-prod bu-ist-demo --offline` | 0 | 0 | 123 |

The warm status run's one non-cached request was the free `/rate_limit`
preflight; `diff` does not make that preflight. Offline mode performs no
credential lookup or quota preflight and fails with code `2` on any cache miss.
Use the final accounting line, rather than an old rule-of-thumb quota estimate,
when planning a run.

The token needs access to public repositories and these read-only permissions:

- Contents
- Issues
- Pull requests
- Metadata

Do not grant administration, workflow, interaction-limit, or write permissions.

### Token resolution

`moc-env` resolves a GitHub token in this order:

1. `GITHUB_TOKEN`
2. `gh auth token` when GitHub CLI is installed and logged in
3. Unauthenticated access

```sh
export GITHUB_TOKEN="github-token"
uv run moc-env status bu-ist-demo
```

Never put the token in a command-line argument or commit it to the repository.

## Configuration file

All settings live in one YAML file: the packaged
`src/moc_env/data/environments.yaml`, or the file named by `MOC_ENV_CONFIG`.
Its `repositories` section maps each role to the GitHub repository read for it:

```yaml
repositories:
  infra: CCI-MOC/oac-infra
  apps: CCI-MOC/oac-apps
  issues: CCI-MOC/MOC-issues
  keycloak: CCI-MOC/moc-keycloak
  storage: CCI-MOC/everpure-moc
  aws: CCI-MOC/moc-aws
  dns: CCI-MOC/moc-dns
  switches: CCI-MOC/ansible-switches
```

An optional `environments` role (for example `CCI-MOC/environments`) names the
central hub-configuration repository planned by ops-docs PR #61. Each top-level
directory there is a hub and keeps the oac-apps layout for that hub
(`<hub>/values/<hub>/`, `<hub>/hosted-clusters/<hub>/`, `<hub>/apps/<hub>/`).
Those hubs are added to `list`, their hub-keyed files are read from that
directory, and their checks point at it. Hubs without a directory keep reading
oac-apps.

Every other role is required. To read a fork or a renamed repository, copy the file,
change the value, and point `MOC_ENV_CONFIG` at the copy:

```sh
cp src/moc_env/data/environments.yaml ~/moc-env.yaml
MOC_ENV_CONFIG=~/moc-env.yaml uv run moc-env status bu-ist-demo
```

`--ref REPO=REF` and `--local REPO=PATH` accept a role (`apps`), a short name
(`oac-apps`), or the full `owner/name`; unknown names are rejected.

### Set up targets

Hosted clusters are reached through per-cluster `oc` contexts. Map each cluster
to its context once, then check the logins:

```sh
oc config get-contexts -o name
moc-env targets --template > ~/.config/moc-env/targets.yaml   # edit: uncomment and fill in
moc-env targets
```

The file is `$MOC_ENV_TARGETS`, else `$XDG_CONFIG_HOME/moc-env/targets.yaml`,
else `~/.config/moc-env/targets.yaml`. It holds only `context` names, never
credentials. `moc-env targets` reports each cluster as `unmapped`,
`not-logged-in`, `unreachable` or `reachable`, and whether the live API host
matches the declaration (`mismatch` usually means the wrong context is mapped).
`capture-live` then uses the mapped context automatically. See
[commands](commands.md#moc-env-targets-environment---template---format-textjson).

### DNS check

`moc-env dns-check ENV` answers: do the names this environment declares
resolve, to the addresses the repositories declare, and does what the
authoritative servers publish equal what moc-dns declares? It queries DNS only,
and only for names derived from repository declarations. It needs `dig`
(macOS: built in; RHEL/Fedora: `dnf install bind-utils`; Debian/Ubuntu:
`apt install dnsutils`).

```sh
moc-env dns-check oac-prod                      # hub and every workload
moc-env dns-check oac-prod --hub
moc-env dns-check oac-prod --workload workload0 --view internal
moc-env dns-check oac-prod --ref moc-dns=pull/42/head   # before a DNS change merges
```

Four kinds of finding; each check finding points at the declaration it came from:

- **View** (`dns.view`, one per run): the view the results were classified
  under, the canary that decided it, and whether `--view` forced it.
- **Resolution** (`dns.<cluster>.<name>.resolve`): the name resolved through the
  system resolver (`getaddrinfo`, what `oc` and browsers see). `matches`; an
  extra address is `value_mismatch` advisory; a missing declared address is
  `value_mismatch` blocking; no answer is `missing` blocking; a timeout is
  `unreachable` advisory. A wildcard is checked with a random label under it.
  An address that resolves but is not declared is only advisory, so a correct
  dual-stack record (an AAAA next to the declared A, or an extra member of a
  round-robin) shows `value_mismatch` advisory and never fails the run.
- **Authoritative** (`.authoritative`): for names a moc-dns zonefile declares,
  every name server of the zone is asked directly (no recursion) and must answer
  authoritatively with the zonefile's addresses. A server that differs or
  returns NXDOMAIN is blocking ("zonefile change not published?" or a stale
  server), even when this machine cannot see the name. Hosted-cluster names,
  which no zonefile declares, are compared the same way in the delegated zone
  that holds them (for example `hcp.<domain>`), against the addresses in the
  hosted-cluster values. This catches a record that was never published or
  updated there. A name published as a CNAME does not carry an address, so it is
  `unknown` advisory rather than blocking: the resolution check already follows
  the alias and compares its address.
- **Delegation** (`dns.<zone>.delegation`): the live NS set of each delegated
  hosted-cluster domain equals the declared one.

A run also reports zone- and input-level findings when a zone has no usable name
server (`dns.<zone>.ns`), when moc-dns or the values cannot be read
(`dns.zonefiles`, `dns.delegations`, `dns.<cluster>.<field>.inputs`), and one
`not_applicable` info finding for a hosted cluster whose chart publishes nothing.

Text output shows one row per name and collapses passing findings. Add
`--details` to list each zone with its name servers, how many agree for each
name (and what any disagreeing server answered), and the declared vs live NS for
each delegation. `--format markdown` prints the same report as Markdown (`#`, one
table per cluster, `--details` sections and the findings list), which is what to
attach to an issue or a PR; JSON output always includes all of it.

**Views.** Some names (`api-int`, the internal hosted-cluster API) exist only
inside the VPN. With `--view auto`, a canary lookup (the hub's `api-int` name)
decides: if it resolves you have the internal view, if not the external one.
From the external view, an internal-only name that does not resolve is
`unknown` advisory ("rerun on the VPN or with `--view internal`"), not a
failure; with the internal view it is `missing` blocking. The hub `api` and
`*.apps` names are externally reachable, so a missing answer is blocking in
both views. Override the canary per environment with `dns_canary: NAME` in the
configuration file.

As of 2026-12, MOC publishes its internal names (`api-int`, `hcp-int`) in public
DNS with private addresses, so the canary resolves from anywhere and `--view
auto` always reports `internal`. That is the strict mode, so no failure is
hidden. It also means a passing `dns-check` shows the names resolve, not that
their addresses are reachable from where you run it: a private address off
the VPN still fails to connect. Because `auto` no longer separates the views on
MOC environments, the "not visible from this resolver" advisory above only
happens with `--view external`; run that way to check DNS as an off-VPN client
sees it.

**macOS note.** VPN split DNS on macOS uses scoped resolvers (`/etc/resolver/*`)
that `dig` ignores; `dig` reads only `/etc/resolv.conf`. So resolution is judged
by `getaddrinfo`, and `dig` is used only to explain a failure (the response code
is in the finding evidence) and to ask explicit servers. The NS lookups for
authoritative and delegation checks use `dig`'s default resolver, so on a VPN
that is split by scoped resolver an internal zone may need `--view internal` and
a working `/etc/resolv.conf` path to it.

Hosted-cluster names follow the `hosted-cluster` chart: the API names are
`api-internal-<clusterName>.<hcpInternalDomain>` and
`api-external-<clusterName>.<hcpExternalDomain>`, the apps wildcard is
`*.apps.<clusterName>.<baseDomain>`, and `dns.records[]` hostnames are checked
against their `target`/`targets`. They exist only when the merged values set
`dns.enabled` (and `dns.autoGenerate` for the generated ones); otherwise one
`not_applicable` info finding says the chart publishes nothing.

## Recommended end-to-end workflow

The normal workflow is: discover clusters, inspect current repository state,
and enable shell completion for repeated use.

### 1. Discover environment clusters

```sh
uv run moc-env list
uv run moc-env list --format json
```

The output includes one row for each hub and workload cluster. Each row records
the environment base name, full cluster name, `hub` or `workload` type, source
path, and environment-level status command.

Use the environment base name from the `environment` field, such as
`bu-ist-demo`. Each row's `status_command` selects the matching scoped command:
`moc-env status ENV --hub` for a hub row and
`moc-env status ENV --workload workloadN` for a workload row. Use `moc-env status ENV` for the environment-level report that
includes both scopes.

### 2. Inspect current repository state

List the fleet first:

```sh
uv run moc-env status
```

Then inspect one environment:

```sh
uv run moc-env status bu-ist-demo
```

Useful variants:

```sh
uv run moc-env status bu-ist-demo --format json
uv run moc-env status bu-ist-demo --format markdown \
  --output reports/bu-ist-demo.md
uv run moc-env status bu-ist-demo --issue 666
uv run moc-env status bu-ist-demo --no-prs
uv run moc-env status bu-ist-demo --prs
uv run moc-env status bu-ist-demo --details
uv run moc-env status bu-ist-demo --fail-on blocking
```

For the four supported Terraform gaps (hub hosted-secret prefixes, workload
moc-aws OIDC and cert-manager entries, and workload Keycloak clients), next
actions include suggested HCL copied from the observed upstream file. Text shows
the code with `--details`; Markdown always includes it; JSON exposes `suggestion`
or a null suggestion with `suggestion_skipped_reason`. Locations link to the
commit in Sources. Suggestions are replayed against the same check in memory
before display, but are not applied and no Terraform plan is run. An incomplete
open PR is identified when the suggestion corrects its block. moc-env never
writes to another repository or opens a PR.

Run a hub-scoped report:

```sh
uv run moc-env status bu-ist-demo --hub
```

Run a workload-scoped report for every workload, or for one:

```sh
uv run moc-env status bu-ist-demo --workload
uv run moc-env status bu-ist-demo --workload workload1
```

`--hub` and `--workload` are mutually exclusive. Put the environment before
`--workload`, because `--workload` takes an optional value.

Compare two environments:

```sh
uv run moc-env diff bu-ist-demo oac-prod
```

`--no-prs` avoids pull-request API calls. When unauthenticated, pull-request
discovery is also skipped by default to preserve REST quota; `--prs` forces it.
`--details` appends the full check ledger after the summary. `--fail-on` controls the status exit code: `never`
(the default) always returns `0` after a successful report, `blocking` returns
`1` when any blocking gap exists, and `advisory` returns `1` when any advisory
or blocking gap exists. Progress steps are printed to stderr; the report is
printed to stdout or written with `--output`.

When a command accepts both `--format` and `--output`, an omitted `--format`
is inferred from the output file extension: `.md` and `.markdown` mean
Markdown, `.json` means JSON, and `.txt` means text. Other extensions keep the
command's usual default. If the extension names a format the command does not
support, moc-env keeps the default and prints a warning naming the file. An
explicit `--format` always wins.

### Chart inventory

`moc-env charts` reads every chart placement, feature label, and values file it
can determine from `oac-apps`. It has three views:

| View | Command | Contents |
|---|---|---|
| `summary` (default) | `moc-env charts` | Workload and hub matrices, feature and group chart lists, and charts not deployed by GitOps |
| `cluster` | `moc-env charts --view cluster ENV` | One section per cluster with its ApplicationSet, placement, feature label, values files, and unmet required values |
| `overrides` | `moc-env charts --view overrides ENV` | One section per cluster with only the chart values that differ from the chart defaults, plus counts of restated values |

Limit the inventory to one environment or workload:

```sh
uv run moc-env charts bu-ist-demo
uv run moc-env charts bu-ist-demo --workload workload0 --view cluster
uv run moc-env charts bu-ist-demo --workload workload0 --view overrides
```

With no environment, `moc-env charts` covers deployment clusters only. The
deployment hubs are configured in `src/moc_env/data/environments.yaml`:

```yaml
cluster_scope:
  deployment_hub_patterns:
    - "compliant-*"
    - "oac-*"
  test_clusters:
    - andalusia
```

Hubs whose names match a pattern are deployment hubs, and a workload cluster
takes the class of its hub unless its exact name is listed in `test_clusters`.
That list excludes test clusters from default deployment scope even when their
hub matches a deployment pattern. It may be empty or omitted; names absent
from the repository tree are ignored. Listing a hub is an error: use
`deployment_hub_patterns` to scope hubs. The summary and cluster views name any
test clusters they left out. Pass `--all-clusters` to include every hub and
workload cluster, or name an environment to show that environment whatever its
class. `--all-clusters` ends the view with a line naming the test clusters it
showed.

The summary view prints `x` marks in the cluster matrices and lists the charts
each feature, hub group, or add-on installs. "Charts not deployed by GitOps"
lists whole-repository charts that no ApplicationSet or drop-in installs; the
library section lists dependency-only charts. These are repository facts, not
live cluster state.

In the overrides view, `--chart NAME` limits the charts compared for each
cluster; it is repeatable.

The overrides view takes each chart's value files from the manifest that
deploys it: the `valueFiles` entries in hub and managed ApplicationSet
templates, and the `spec.source.helm.valueFiles` entries in hub drop-ins under
`apps/<hub>/`. It compares those layers with the chart's own `values.yaml` and
reports only changed and added keys, plus a count of keys restated at their
defaults. A drop-in is identified by `spec.source.path` (`charts/<name>`), not
by its file name.

Charts are not compared when their value files resolve outside `values/`, when
an entry cannot be resolved from its template, when a template has no
`valueFiles` entries, or when a drop-in is not an Application with a `charts/`
source path. The text and Markdown reports give that reason beside each chart;
JSON reports it as `{"chart", "reason"}`. This view does not cover Helm
parameters set inside an ApplicationSet, defaults supplied by a chart
dependency, kustomize applications, or the hosted-cluster chart itself.

Use repeatable `--ref REPO=REF` options, for example
`--ref oac-apps=pull/246/head`, to read a non-default ref; the footer records
the resolved commit.

Use repeatable `--local REPO=PATH` options to read a checkout already on disk
with no network access and no credential lookup, for example
`--local oac-apps=../oac-apps`. The footer records the checkout's `HEAD`
commit and notes uncommitted changes, while links fall back to `main` when the
directory is not a Git checkout or `HEAD` cannot be read. Naming the same
repository in both `--local` and `--ref` is an error. Every charts view and
format supports `--local`; the option is not available on other commands.

All three views default to text and support `--format text`,
`--format markdown`, and `--format json`.

## Reading a status report

The example below is the current text renderer's output for the synthetic
`example-env` fixture. Run `make sample-reports` to regenerate it as
`docs/samples/example-env.txt`. Every generated sample starts with a banner
that identifies it as synthetic.

```text
example-env · hub + workload · repo config as of 2026-11-16 12:34 UTC

RESULT: 8 blocking gaps (workload 3) · 0 advisories · 15 of 28 checks pass
5 checks blocked by action 7
Pull requests: skipped (--no-prs)


HUB PHASES
PHASE                        HUB example-env-infra
1 Host inventory entry       OK      1/1 checks
2 Hub image inventory and…   OK      3/3 checks
3 Discovery image reference  WARNING 0/1 checks
4 Keycloak OIDC client       OK      1/1 checks
5 GitOps values and apps     FAIL    4/8 checks

WORKLOAD PHASES
PHASE                        WORKLOAD example-env-workload0
1 Host inventory entry       OK      1/1 checks
2 Hub agent discovery ISO    WARNING 0/1 checks
3 Agent ISO boot             verify by hand
4 Agent visibility           verify by hand
5 Agent labels and approval  OK      1/1 checks
6 oac-apps values            FAIL    0/7 checks, 5 blocked
7 Shared-service…            OK      3/3 checks

NEXT
  1. [oac-infra] Generate and publish a hub-specific discovery ISO, then replace the generic
  boot_image_url for every host in the hub cluster group. boot_image_url is
  http://10.2.0.82/boot/discovery.iso; expected cluster_specific_image
  example-env-infra-agent-discovery.iso.
       guide: docs/infra-cluster-deployment.md → Cluster Deployment
  2. [oac-apps] Create or complete the hub hosted-cluster defaults file at
  hosted-clusters/example-env-infra/values.yaml in CCI-MOC/oac-infra.
  hosted-clusters/example-env-infra/values.yaml is missing; expected present. (after 1)
       guide: docs/infra-cluster-deployment.md → Cluster Configuration
  3. [oac-apps] Copy the required local-cluster component files from an existing hub environment
  and adjust cluster-specific names and addresses.
  values/example-env-infra/local-cluster/acm.yaml is missing; expected present.
  values/example-env-infra/local-cluster/acm-placements.yaml is missing; expected present.
  values/example-env-infra/local-cluster/cert-manager.yaml is missing; expected present.
  values/example-env-infra/local-cluster/cluster-certificates.yaml is missing; expected present.
  values/example-env-infra/local-cluster/cluster-version.yaml is missing; expected present.
  values/example-env-infra/local-cluster/external-dns-operator.yaml is missing; expected
  present. values/example-env-infra/local-cluster/external-secrets.yaml is missing; expected
  present. values/example-env-infra/local-cluster/hcp-config.yaml is missing; expected present.
  values/example-env-infra/local-cluster/keycloak-oauth.yaml is missing; expected present.
  values/example-env-infra/local-cluster/metallb.yaml is missing; expected present.
  values/example-env-infra/local-cluster/openshift-gitops.yaml is missing; expected present.
  values/example-env-infra/local-cluster/portworx.yaml is missing; expected present.
  values/example-env-infra/local-cluster/user-workload-monitoring.yaml is missing; expected
  present. (after 2)
       guide: docs/infra-cluster-deployment.md → Cluster Configuration
  4. [oac-apps] Create or complete values/example-env-infra/hcp-config.yaml in CCI-MOC/oac-infra
  for hub-wide HCP and secret-selector values. values/example-env-infra/hcp-config.yaml is
  missing; expected present. (after 2)
       guide: docs/infra-cluster-deployment.md → Cluster Configuration
  5. [oac-apps] Add Argo CD application manifests for the hub after its hosted-cluster, hub-wide
  component, and local-cluster values are present, and reference the correct clusters.
  apps/example-env-infra/keycloak-oauth.yaml is missing; expected present. (after 2, 4, 3)
       guide: docs/infra-cluster-deployment.md → Cluster Configuration
  6. [oac-infra] Generate and publish the parent hub's agent discovery ISO, then replace the
  generic boot_image_url for every host in the workload cluster group. boot_image_url is
  http://10.2.0.82/boot/discovery.iso; expected cluster_specific_image
  example-env-infra-agent-discovery.iso. (after 1)
       guide: docs/workload-cluster-deployment.md → Infrastructure Configuration
  7. [oac-apps] Create the missing hosted-cluster values file from the closest existing
  environment; set the cluster name, parent hub, networking, and node pools before adding
  components. hosted-clusters/example-env-infra/example-env-workload0/values.yaml is missing;
  expected present. (after 2)
       guide: docs/workload-cluster-deployment.md → Cluster Deployment and Configuration
  8. [oac-apps] Create the workload component-values directory, starting with hcp-config.yaml
  and only the shared components this workload needs. matched_file_count is 0; expected At least
  one matching path. (after 7)
       guide: docs/workload-cluster-deployment.md → Cluster Deployment and Configuration

NOT CHECKED — verify by hand:
  Configure cluster and storage networks and firewalls for example-env-infra; Store the
  example-env-infra SSH key and kubeadmin credentials in AWS Secrets Manager; Place the pull
  secret and SSH key under hub-images/credentials/example-env-infra; Run
  create_agent_install_media and copy the example-env-infra ISO to the bastion host; Bootstrap
  Argo CD for example-env-infra; Agents visible in hardware-inventory; Agents labelled and
  approved

Sources
Repository                 Ref      Commit
CCI-MOC/ansible-switches    main     8888888
CCI-MOC/everpure-moc        main     5555555
CCI-MOC/moc-aws             main     6666666
CCI-MOC/moc-dns             main     7777777
CCI-MOC/moc-keycloak        main     4444444
CCI-MOC/oac-apps            main     3333333
CCI-MOC/oac-infra           main     2222222

Details:  moc-env status example-env --details
Markdown: moc-env status example-env --format markdown --output report.md
```

The first line identifies the environment, report scope, and the UTC minute at
which repository state was read. The `Sources` table at the end records each
repository ref and SHA. Treat the report as evidence at those snapshots, not as
continuously monitored state.

`RESULT` is the first answer: how many blocking gaps exist, how many are
advisory, and how many checks pass. For an environment report, the parenthetical
workload count shows how many blocking gaps belong to workload scopes. An
`UNKNOWN` line names at most two checks whose evidence was absent or could not
be normalized, then reports how many more exist. `N checks blocked by action K`
points to the numbered action that must be completed before dependent checks
can run; blocked checks are not unknown and are not counted as gaps.

Pull requests are context, not a check. They do not affect pass/gap counts,
severity, or next actions; the pull-request section states how many open pull
requests change configuration relevant to the environment and lists them
separately. The Open and merged/closed tables both show the repository, linked
PR number, title, head branch, and changed files. Shared files remain visible
even when their paths do not contain the environment name. If lookup is skipped
or unavailable, only the corresponding `Pull requests: ...` line is printed,
not an unverified zero-open-PR count.

When PR inspection is enabled, changed-file overlap only selects a PR as a
candidate. For each candidate, `moc-env` replays the relevant check at
`pull/<number>/head` and compares its normalized expected/observed fields:

- `fixed by open PR oac-apps#246` means the replay changed the check to a
  passing state;
- `open PR oac-apps#246 touches this but the check still fails there: ...`
  means the replay still has the listed failing fields.

An overlapping file alone never produces a “fixed” annotation. A PR whose head
is already the selected source through `--ref REPO=REF` is excluded from
self-annotation. These annotations are review evidence only: they do not alter
the report's pass/gap counts and do not claim that a PR was merged or that a
live cluster changed. PR heads are mutable, so record the resolved SHA when a
review result matters.

For example, on 2026-11-17 `oac-apps` `pull/246/head` had advanced to
`071b4677139a893845ffa2ee70e81aad561db32b`, a child of
`625765a730e30a689f3e7e78886b7877f05bc9c8`, and the newer head fixed four
address/DNS issues present in the earlier snapshot. An authenticated live-head
`status bu-ist-demo --ref oac-apps=pull/246/head --prs --details` run reported 5
blocking and 2 advisory gaps; the explicitly pinned
`--ref oac-apps=625765a730e30a689f3e7e78886b7877f05bc9c8` run reported 9
blocking and 2 advisory gaps. Treat these as snapshot-specific observations;
do not present the pinned 9/2 result as the current live result.

Hub and workload phases are rendered as separate tables so each scope keeps its
own numbering and titles. Each cell counts every check in that phase as
`passing/total checks`; unknown and blocked counts are shown separately. The
worst known severity sets the word (`OK`, `FAIL`, `WARNING`, or `UNKNOWN`),
but unknown checks never hide the passes.
`verify by hand` identifies a phase whose steps cannot be verified from the
repositories.

`NEXT` is the work list. Actions are sorted topologically so no action appears
before one it depends on; within that order, hub actions precede workload
actions and blocking actions precede advisories. `(after N)` records an
explicit dependency, and Markdown guide links point to the upstream
documentation section. Each action includes the check's observed and expected
values; advisory actions are marked `(advisory)`. For example, a copied API
address names both the observed address and the hub machine network it must
be inside. Duplicate-address actions list the conflicting addresses and the
other clusters using them. The list contains repository actions only.

`NOT CHECKED` names required deployment steps that cannot be proven from the
public repositories, such as live cluster state and credentials stored outside
Git. The final lines give the commands for full details and a Markdown file.
Use `--details` when you need one row per field with separate expected and
observed columns, source paths, and reasons. Source lines include the commit
SHA and actual ref read; URLs use that ref, including `--ref` overrides.

Inventory host details show each host's observed `bm_management` value and
identify BMC-managed or OpenStack-managed hosts. Group-inherited values are
included; a value that was not recorded is shown as such, not guessed from
the presence of a BMC address. JSON inventory-host evidence includes the same
management value.

For update-agents inputs, descriptions are tailored to the management modes
present. BMC-only groups show only BMC input requirements. OpenStack-only groups
explain that the playbook obtains the values from OpenStack; mixed groups show
the applicable requirement per host. The required-input table checks that
non-OpenStack hosts have `mac_addr` and `resource_class` values. Missing inputs
cause a blocking failure. A separate advisory table compares resource classes with
the hardware documentation; a documented class such as `fc430` is reference
information, not an automatic default or a required value. The effective agent
label must match the NodePool selector.

### Workload value checks

Feature chart values use `Chart / item`, `Requirement`, and `Finding` columns.
`Missing: image.repository, image.digest` lists missing setting names, not their
configured values. Required overlays are reported explicitly as `Missing
overlays: <path>` or `No missing overlays`; an unevaluated check says
`Not evaluated` rather than claiming that nothing is missing.

`workload.dns_base_domain` checks every explicit `dns.records` hostname against
`baseDomain` or `hcpExternalDomain` from
`hosted-clusters/<hub>/values.yaml`. It does not use the hub-image
`base_domain`. For `bu-ist-demo`, the hosted domain is
`hcp.bu-ist-demo.int.massopen.cloud`; a copied hostname such as
`s3.bu-ist-demo-workload0.hcp.oac.int.massopen.cloud` is a blocking gap.

`workload.gpu_without_hosts` reads
`clusterLabels["massopen.cloud/feature-gpu"]`. A value of `"true"` with no GPU
hosts in that workload's inventory produces an advisory gap, not a blocking
gap. A top-level `feature-gpu` value is not the cluster label.
GPU inventory evidence includes an explicit `gpu: true` flag or GPU/A100/H100
resource-class or flavor descriptors, including node resource classes recorded
in the upstream hardware documentation. Hosts from another cluster do not
satisfy the check.

`workload.ingress_address_network` selects the workload VLAN by its full
environment/workload name, not a generic `WORKLOAD` or `PRODUCTION` substring.
The `BU-IST-DEMO-WORKLOAD` VLAN supplies `10.20.28.0/23`; documented naming
variants such as `OAC-PRODUCTION-WORKLOAD0` are also recognized. If no VLAN
matches, the report says so and checks only that the ingress address is
outside the hub machine network.

### 3. Enable shell completion

`moc-env list` writes its cluster results to a user-local cache outside the
repository. The default location follows XDG:

```text
${XDG_CACHE_HOME:-$HOME/.cache}/moc-env/environment-clusters.json
```

Shell completion reads that cache. If the cache is empty, the first
environment-name completion refreshes it from GitHub; later Tab presses use the
local cache and do not call GitHub. Run `moc-env list` again when you want to
refresh it explicitly.

Set `MOC_ENV_CACHE_DIR` to use a different cache directory.

Bash:

```sh
make completion-init
```

Zsh:

```sh
make completion-init
```

`completion-init` detects the shell from `SHELL`, appends an idempotent
completion block to `~/.bashrc` or `~/.zshrc`, adds this checkout's `.venv/bin`
to `PATH`, and registers completion for `moc-env`. Run `source ~/.bashrc` or
`source ~/.zshrc` (or start a new shell) after initialization.

For a non-default startup file, run
`make completion-init COMPLETION_RC=/path/to/rc-file`. The managed block sets
`MOC_ENV_COMPLETION_COMMAND` and `PATH` to this checkout's virtual environment,
so both the command and completion work outside the repository directory. If
completion returns nothing, check network access or run `moc-env list` to see
the GitHub error directly.

Use `moc-env` rather than `uv run moc-env` after initialization. Shell
completion is attached to the command name `moc-env`; with
`uv run moc-env`, the shell asks `uv` for completion instead.

Completion supplies top-level command names and follows each command's parser
definition. Tab offers environment names wherever a command accepts one,
including both arguments of `diff`, the optional environment of `status`, and
the environment arguments of `charts` and the live commands. It also supplies
workload-cluster names for the `--workload` option of `status`, `charts`, and
the live commands. After a command name, Tab also offers that
command's options, taken from the same parser that renders `--help`; options
with a fixed choice list, such as `--format`, complete their values as well.
File-valued arguments such as `--output`, `--snapshot`, and
`--repository-root` use normal filesystem completion.

## Make targets

Common targets:

```sh
make setup
make test
make check
make cli ARGS="list"
make cli ARGS="status oac-prod"
make cli ARGS="status oac-prod --format json"
make cli ARGS="status oac-prod --no-prs"
make cli ARGS="status oac-prod --format markdown --output reports/oac-prod.md"
make sample-reports
```

`cli` forwards `ARGS` to `moc-env` without choosing an environment, format,
or file path. Use `make cli ARGS="--help"` for the CLI's command help.
`UV` selects the uv executable (default `uv`); `COMPLETION_SHELL` and
`COMPLETION_RC` configure `completion-init` as described above.

To skip pull-request discovery, include `--no-prs` in the CLI arguments, for
example `make cli ARGS="status oac-prod --format markdown --no-prs"`.

`make sample-reports` regenerates the offline `example-env` status samples
under `docs/samples/`
with synthetic fixtures and a fixed clock. It does not call GitHub.

`make sample-live` instead reads real repository configuration and produces
four files: `charts-summary.md`, `charts-cluster.md`, `status-oac-prod.md`, and
`status-compliant-dev.md`. `SAMPLE_DIR` defaults to `reports/samples`, which
is ignored by Git. Real output is refreshed by hand and is not kept current.
It must never replace the fixture samples under `docs/samples/`.
Override the directory when needed:

```sh
make sample-live SAMPLE_DIR=reports/review-samples
```

## Output and exit codes

Most commands support `--format` and `--output`:

- fleet status and environment lists: text, JSON;
- environment status reports: text, JSON, Markdown;
- environment comparisons: text, JSON, Markdown;
- chart inventory: text, JSON, Markdown;
- live verification reports: text, JSON, Markdown.

Status-specific options:

| Option | Effect |
|---|---|
| `--details` | Appends the full per-check ledger to the text report |
| `--fail-on never` | Returns `0` after a successful report, even with gaps (default) |
| `--fail-on blocking` | Returns `1` when any check has `blocking` severity |
| `--fail-on advisory` | Returns `1` when any check has `advisory` or `blocking` severity |

`moc-env diff ENV_A ENV_B` always exits `0` after successfully rendering a
comparison. It reports checks, files, components, and structural facts; it does
not compare addresses, cluster-specific names, or MAC addresses.

To compare a reference environment on `main` with proposed changes for the
second environment, pass repeatable `--ref REPO=REF` overrides:

```sh
moc-env diff oac-prod bu-ist-demo --ref oac-apps=pull/246/head \
  --format markdown --output reports/oac-prod-vs-bu-ist-demo-pr246.md
```

These overrides apply only to `ENV_B`; `ENV_A` remains on `main`. The Markdown
report records the refs and commit snapshots for each environment separately.
It compares repository configuration, not live cluster health; differences
can reflect legitimate environment-specific choices rather than defects.

File paths are normalized before comparison: hub names become `<hub>` and
workload names become `<workload>`. Equivalent environment-specific layouts
therefore do not appear as differences. Remaining file differences are printed
one path per line. Structural values use plain text, for example
`bmc 3, openstack 7`, rather than Python dictionary or tuple representations.

The `hosted_cluster_zone_delegation` fact names where hosted-zone delegation
records are declared, such as `moc-dns zonefile` or
`moc-aws hosted-zones.tf`. `hosted_cluster_wildcard_records` separately locates
the `*.hcp` / `*.hcp-int` wildcard declarations. A zone name or zone creation
alone is not evidence of delegation or wildcard records. If no declaration is
found, the fact says `not found in any repository`; unreadable evidence is
reported as unavailable.

GitHub-reading commands also accept the mutually exclusive `--offline` and
`--refresh` cache options described in [Authentication](#authentication).
`--no-prs` is available on `status`.

Exit codes:

| Result | Code |
|---|---:|
| Successful report or diff | `0` |
| Finding at or above `--fail-on`, or chart inventory errors | `1` |
| Invalid input, GitHub failure, offline cache miss, parse failure, or output-file failure | `2` |

`verify-live` defaults to `--fail-on advisory` (exit `1` on drift, unverifiable rows, or
cluster-health findings such as a degraded operator, failed Argo CD sync or a certificate
expiring within 30 days) and
`targets` and `dns-check` to `--fail-on blocking`. JSON output of these commands follows the
`moc-env/v1` finding schema; see [commands](commands.md#json-output-moc-envv1).

With the default `--fail-on never`, missing configuration in a status report
does not cause a non-zero exit. This remains a reporting tool, not a deployment
gate; `--fail-on` is an explicit opt-in for automation.

## Files and directories

| Path | Purpose |
|---|---|
| `reports/` | Generated Markdown, JSON, and comparison artifacts |
| `snapshots/` | Default `capture-live` output; contains cluster identities and must not be committed |

Generated files under `reports/` are artifacts for review. They are not proof
of deployment or health.

## State meanings

| State | Meaning |
|---|---|
| `requested` | The MOC issue exists and records the request |
| `missing` | No relevant configuration was found |
| `partial` | Some information exists, but required details are absent or generic |
| `unknown` | Evidence was absent or could not be normalized into an expected value |
| `pr_open` | Relevant configuration exists only in an open pull request |
| `pr_merged` | A relevant pull request has been merged |
| `declared_in_main` | Relevant configuration is present in a merged `main` branch |

Open pull requests are not treated as merged configuration.

## Severity and phases

Every status check has one severity:

| Severity | Meaning |
|---|---|
| `blocking` | The gap prevents the environment from progressing to the next repository-configuration phase |
| `advisory` | The gap is worth reviewing, but it does not block the overall configuration state |
| `info` | The check passed or records supporting information without a gap |

The report's phase numbers follow the upstream deployment guides. Phase `0` is
the environment request. Hub phases `1–5` cover inventory, hub-image variables,
discovery images, OIDC, and GitOps values. Workload phases `1–7` cover
inventory, discovery ISO, booting, agent visibility, agent labelling, `oac-apps`
values, and shared-service prerequisites. A phase can contain checks that pass,
are partial, are missing, or are unknown.

The JSON `current_phase` value is the lowest phase with a blocking gap. For an
environment report it is a hub/workload mapping; scoped reports return one
value. The text and Markdown `NEXT` lists respect dependencies first, then
prefer hub before workload actions, blocking before advisory actions, and
earlier phases within those groups.

Overall status states are:

| Report | Overall state | Meaning |
|---|---|---|
| Status | `CONFIGURATION IN PROGRESS` | At least one blocking gap exists |
| Status | `DECLARED IN MAIN` | Checks exist and none are blocking |
| Status | `NOT CONFIGURED` | No checks were produced |

## Troubleshooting

### GitHub rate limits

Set `GITHUB_TOKEN` or run `gh auth login`; these are the quickest fixes. The CLI
reports the reset time and exits with code `2`.

### No known issue number

Issue numbers come from the packaged `moc_env/data/environments.yaml` registry.
If the environment has no registry entry, pass the issue explicitly:

```sh
uv run moc-env status example-env --issue 123
```

The same registry defines default and per-environment required and optional
local-cluster components, plus an optional Keycloak client-name override. An
environment may also list `deferred` checks with a reason, optional cluster,
and optional `until` date. A workload check in a multi-workload environment
must name its cluster. Active deferrals are reported under a Deferred heading
and excluded from blocking and advisory counts; once `until` passes, the gap
counts again and the report says the deferral expired. A deferred entry whose
check now passes is reported as resolved so it can be removed from the
registry. The
overall status is driven only by `blocking` gaps; `advisory` gaps are counted
separately and do not make an environment partially configured.

The registry also lists `boot_image_exempt_groups`: Ansible host groups that
intentionally have no `boot_image_url`, for example nodes whose ISO is
mounted by hand through the BMC console. A cluster whose hosts all sit in a
listed group reports its boot-image check as not applicable instead of
missing; any unlisted group in the same cluster still fails as before.

Report metadata records when the report was generated, the tool version, the
sanitized command, the repository refs and SHAs read, whether GitHub requests
were authenticated, and the remaining GitHub rate limit when GitHub supplies
it. In JSON, each check has normalized `expected`, `observed`, and `gaps`
arrays; the older `expected`, `present`, `missing`, and `actual` fields are
retained temporarily for compatibility.

Pull-request discovery covers `oac-apps`, `oac-infra`, and `moc-keycloak`.
Reports record the repository for each PR and group rendered PR tables by
repository.

### Pull-request calls are too expensive

Use `--no-prs` on `status` when PR state is not required.

## Safety boundaries

Current commands do not:

- mutate MOC repositories;
- create branches, commits, worktrees, or pull requests;
- approve, merge, close, comment on, or force-push a PR;
- connect to a live OpenShift or Argo CD cluster, except `capture-live` and
  `verify-live --context` and `targets`, which run read-only `oc get` with an
  existing session;
- send DNS queries other than `dns-check`'s read-only lookups (system resolver
  and `dig`, never zone transfers or updates), and only for names declared in
  the repositories;
- claim deployment, health, or compliance.

Reports remain local unless you deliberately publish them with an external
tool. No Make target publishes reports. Reports and snapshots contain real
cluster names and addresses; review them before sharing.
