# `moc-env` command reference

This reference covers every command in the current CLI: seven commands. It
records what each command reads, what it writes, and which output formats it
supports.

The original audit was performed on 2026-12-01 against the working tree. The
2026-12-10 refocus on day-2 operations removed 15 commands; see the
[ops refocus plan](design/2026-12-10-ops-refocus-plan.md).

## Running commands

```sh
uv run --locked moc-env COMMAND
.venv/bin/moc-env COMMAND
make cli ARGS="COMMAND --option"
moc-env COMMAND --help
```

`--help` is authoritative for the exact option set of the installed version.
Use `uv run --locked` or the project virtual environment so the locked
dependencies match CI.

## Command map

| Command | Purpose | Reads | Writes or external calls |
|---|---|---|---|
| `list` | List defined hub and workload clusters | `oac-infra` inventory, packaged registry | User cache |
| `status` | Fleet table, or one environment's hub and/or workload checks | GitHub repositories, issue, optional PRs | User cache; optional `--output` |
| `diff` | Compare two environments' repository structure | GitHub repositories | User cache; optional `--output` |
| `charts` | Show chart composition or per-cluster value overrides | `oac-apps`, optionally local/cached | User cache; optional `--output` |
| `targets` | Show which clusters the current `oc` login can reach, per the targets file | Targets file, declarations, live clusters (`oc get` identity reads) | Optional `--output`; never the targets file |
| `dns-check` | Check that declared DNS names resolve to the declared addresses and match the authoritative servers | Declarations (GitHub), DNS (system resolver, `dig`) | Optional `--output`; DNS queries only |
| `capture-live` | Capture a read-only cluster snapshot with `oc` | Live cluster, declarations | New snapshot directory; never the repository |
| `verify-live` | Compare declarations with a live cluster (`--context`) or an offline snapshot (`--snapshot`) | Live cluster or snapshot, declarations | Optional `--output` |
| `completion` | Print a Bash or Zsh completion script | None | stdout only |

## Common options

These options appear on most repository-reading commands.

| Option | Effect |
|---|---|
| `--format {text,json,markdown}` | Select report format. The accepted set depends on the command. |
| `--output FILE` | Write the report there instead of stdout. An omitted `--format` is inferred from `.md`, `.markdown`, `.json`, or `.txt`. |
| `--offline` | Read only the local GitHub response cache; fail on a miss. Mutually exclusive with `--refresh`. |
| `--refresh` | Ignore cached responses and fetch current data. Mutually exclusive with `--offline`. |
| `--backend {tarball,api}` | Read repository files from commit tarballs (default) or the per-file API. |
| `--no-auth` | Force unauthenticated GitHub access. |
| `--timeout SECONDS` | GitHub request timeout. |
| `--no-prs` | Skip pull-request reads on `status`. |
| `--prs` | Inspect pull requests even when unauthenticated. |
| `--fail-on {blocking,advisory,never}` | Exit `1` when a finding has this severity or higher. Default `never` for `status`, `advisory` for `verify-live`, `blocking` for `targets` and `dns-check`. |
| `--ref REPO=REF` | Read a repository at a branch or pull-request head. Repeatable. |
| `--local REPO=PATH` | Read `oac-apps` from a local checkout. Available on `charts` only. |
| `--repository-root PATH` | Read local `oac-apps/` and `oac-infra/` declarations. Available on live commands. |

The GitHub token comes from `GITHUB_TOKEN`, then `gh auth token`; without
either, access is unauthenticated. See the
[user guide](user-guide.md#authentication).

Exit codes are consistent across the CLI:

| Result | Code |
|---|---:|
| Successful report | `0` |
| Finding at or above `--fail-on`, or chart inventory errors | `1` |
| Invalid input, failed repository read, offline cache miss, parse failure, or output failure | `2` |

## Discovery and repository status

### `moc-env list`

```sh
moc-env list
moc-env list --format json
```

Discovers hub and workload clusters from `oac-infra` inventory and the packaged
environment registry. The output is one row per cluster with the environment
base name, full cluster name, `hub` or `workload` type, source path, and the
scoped status command to run next. It also refreshes the user-local environment
cache used by shell completion. A second section estimates each cluster's console,
external API, and internal API URLs from hub-image variables and `oac-apps`
hosted-cluster defaults. URLs use OpenShift's default route/API names and the
standard `:6443` API port, and should be verified against the live cluster. The
JSON form includes `console_url`, `api_url`, and `api_internal_url` fields.

Formats: text, JSON. Reads GitHub. Exit `0` on success, `2` on repository or
credential failure.

### `moc-env status [ENVIRONMENT]`

```sh
moc-env status
moc-env status bu-ist-demo
moc-env status bu-ist-demo --details --fail-on blocking
moc-env status bu-ist-demo --format markdown --output reports/bu-ist-demo.md
```

With no environment, prints the same defined-cluster table as `list`. With an
environment, runs the combined hub and workload check suite and reports phase
summaries, blocking and advisory gaps, next actions, and checks that cannot be
proven from repositories.

Options: `--issue`, `--hub`, `--workload`, `--details`, `--fail-on`, `--no-prs`/`--prs`, `--ref`,
formats, output, cache, backend, `--no-auth`, and `--verbose`. On an
interactive terminal, progress updates a single stderr line in place and is
cleared before the report; `--verbose` prints one line per step instead.
Redirected stderr stays quiet unless `--verbose` is given. Pull requests are
skipped when unauthenticated unless `--prs` is explicit.

Formats: text, JSON, Markdown. Exit `0` after a successful report by default;
`--fail-on blocking` or `--fail-on advisory` makes matching gaps exit `1`. Text
reports use the terminal width, up to 160 columns, for both table columns and
wrapped prose; redirected output and `--output` files use 100 columns so the
rendering stays stable.

### `moc-env status ENVIRONMENT --hub` and `moc-env status ENVIRONMENT --workload [NAME]`

```sh
moc-env status bu-ist-demo --hub
moc-env status bu-ist-demo --workload
moc-env status bu-ist-demo --workload workload1
```

Run only the hub or workload scope for one environment. `--workload` without a
name covers every workload in the environment; with a name it limits the report
to one workload. `--hub` and `--workload` are mutually exclusive. Put the
environment before `--workload`, because `--workload` takes an optional value.
Other options and exit behavior match `status`.

### `moc-env diff ENV_A ENV_B`

```sh
moc-env diff bu-ist-demo oac-dev
moc-env diff oac-prod bu-ist-demo --ref oac-apps=pull/246/head
```

Compares repository structure, checks, components, and structural facts between
two environments. `ENV_A` always reads `main`; repeatable `--ref` overrides apply
only to `ENV_B`. Environment-specific names and paths are normalized before
comparison. This is a configuration comparison, not a live-health comparison.

Formats: text, JSON, Markdown. Always exits `0` after a successful comparison;
`2` on repository or input failure.

## Chart inventory

### `moc-env charts [ENVIRONMENT]`

```sh
moc-env charts
moc-env charts --view cluster bu-ist-demo
moc-env charts --view overrides bu-ist-demo
moc-env charts --view overrides --chart metallb --local oac-apps=../MOC/oac-apps bu-ist-demo
```

Reads how `oac-apps` composes clusters:

| View | Content |
|---|---|
| `summary` | Workload and hub matrices, feature and group chart lists, undeployed and library charts, and infrastructure-cluster roles. Default. |
| `cluster` | One section per cluster with ApplicationSet, placement, feature label, values files, and unmet required values. |
| `overrides` | Deployment value files compared with chart defaults; reports changed and added keys. |

Without an environment, the command covers deployment hubs and workloads;
`--all-clusters` adds test clusters. `--workload` requires an environment and
limits the view. `--chart` filters the overrides view.
`--local REPO=PATH` reads a checkout with no network or credentials; the footer
records its `HEAD`, branch, and dirty state. `--ref REPO=REF` reads another
commit. A repository cannot be named in both `--local` and `--ref`.

Formats: text, JSON, Markdown. Exit `0` on success, `1` when the inventory records errors or an unrecognized
ApplicationSet, and `2` on invalid cluster selection, unreadable declarations,
or output failure.

With `--view cluster --format json`, every chart row also carries the inputs
Argo CD would render it with: `chart_path` (the chart directory), `manifest`
(the ApplicationSet template or `apps/<hub>/` drop-in that deploys the chart,
or `null`), `value_files` (paths in the order the manifest lists them, each
with an `exists` flag), `value_files_resolved`, `application_name` (the name
of the Application the manifest generates), `release_name` (the manifest's
`helm.releaseName`, or `null` when it sets none), `namespace` (the manifest's
`destination.namespace`, or `null` when it sets none), and
`render_inputs_unresolved` (the name keys that could not be resolved — an
unfillable placeholder, or a template that declares no `metadata.name`;
empty when all resolved). The three name keys are the manifest's
template scalars with their placeholders filled in: the ApplicationSet
cluster `name`, the `component`, the `hubName` Helm value, and any other key
of the same list element as the component. When resolution fails,
`value_files` is empty, `value_files_reason` says why, the three names are
`null`, and all three are listed in `render_inputs_unresolved`. One row:

```json
{"chart": "metallb", "chart_path": "charts/metallb", "manifest": "applicationsets/templates/managed/all-managed-clusters.yaml", "value_files": [{"path": "values/example-infra/metallb.yaml", "exists": true}], "value_files_resolved": true, "helm_parameters": [], "application_name": "example-workload0-metallb", "release_name": "metallb", "namespace": null, "render_inputs_unresolved": []}
```

Every chart row also carries `helm_parameters`, the manifest's
`helm.parameters` list in manifest order as `{"name", "value"}` objects with
the same placeholders filled in. It is `[]` when the manifest sets none; an
entry whose value cannot be resolved is `null` and `helm_parameters` is
listed in `render_inputs_unresolved`. One row with parameters:

```json
{"chart": "example-keeper", "helm_parameters": [{"name": "clusterName", "value": "example-workload0"}]}
```

Outside the chart rows, each cluster entry lists the rest of what reaches it.
Hub entries carry `hosted_cluster_applications`: one entry per directory under
`hosted-clusters/<hub>/` for each hub template whose git `directories`
generator lists those directories, with the cluster-creating template first
and any marker-gated template after it. The goTemplate placeholders
`.path.basename` and `.path.path` (written under the generator's
`pathParamPrefix`) resolve to the cluster directory name and its path, along
with the same names, value files, parameters and unresolved list as chart
rows. One entry:

```json
{"cluster": "example-workload0", "chart": "example-keeper", "chart_path": "charts/example-keeper", "manifest": "applicationsets/templates/hub/example-clusters.yaml", "application_name": "cluster-example-workload0", "release_name": null, "namespace": "example-ns", "value_files": [{"path": "hosted-clusters/example-infra/values.yaml", "exists": true}, {"path": "hosted-clusters/example-infra/example-workload0/values.yaml", "exists": true}], "value_files_resolved": true, "helm_parameters": [], "render_inputs_unresolved": []}
```

Every cluster entry, hub and workload, carries `kustomize_applications`: the
kustomize deliveries that are not Helm charts — a hub `kind: Application`
template whose source path is under `kustomize/`, or a managed ApplicationSet
with a kustomize source path, for the clusters its placement selects. `path`
is the resolved overlay directory and `exists` says whether its
`kustomization.yaml` is in the tree. One entry:

```json
{"application_name": "example-workload0-example-veil", "manifest": "applicationsets/templates/managed/example-veil.yaml", "path": "kustomize/example-veil/overlays/example-workload0", "exists": true, "namespace": "example-ns"}
```

`--details` adds delivery and values-layering sections to the cluster view. It is
valid only with `--view cluster` and `--format markdown` or `--format json`; any
other view or text output exits `2`.

```sh
moc-env charts --view cluster --format markdown --details bu-ist-demo
```

For a workload cluster the first section names the ApplicationSets that deliver
charts and the ordering declaration, if any:

```markdown
#### How charts reach this cluster

1. The hub's `hosted-clusters` ApplicationSet creates the cluster from `hosted-clusters/example-infra/example-workload0/`.
2. Placements match the cluster by its labels.
3. ApplicationSet `managed-gpu` (placement `gpu-clusters`, feature label `massopen.cloud/feature-gpu`) delivers 2 charts.

No ordering between charts is declared. Each chart is its own Application; they are applied in parallel and retried until their dependencies exist.
```

The second section applies each values file in order and counts how it differs
from the defaults and earlier files:

```markdown
#### Values layering

Files apply in the order shown; a later file overrides an earlier one.

| Chart | Order | Values file | Sets | Changes | Adds | Restates |
|---|---|---|---|---|---|---|
| [metallb](https://github.com/CCI-MOC/oac-apps/tree/<sha>/charts/metallb) | 1 | [charts/metallb/values.yaml](https://github.com/CCI-MOC/oac-apps/blob/<sha>/charts/metallb/values.yaml) (chart defaults) | 8 | - | - | - |
|  | 2 | [values/example-infra/metallb.yaml](https://github.com/CCI-MOC/oac-apps/blob/<sha>/values/example-infra/metallb.yaml) | 2 | 1 | 1 | 0 |
```

With JSON, each chart row gains `default_values` and every readable value file
gains `sets`, `changed`, `added`, and `restated`.

## Live cluster verification

### `moc-env targets [ENVIRONMENT] [--template] [--format text|json]`

```sh
moc-env targets
moc-env targets oac-prod --format json
moc-env targets --template > ~/.config/moc-env/targets.yaml
```

Shows every hub and hosted cluster from `list` (optionally one environment) with
its mapped `oc` context, state, user, API host and identity result. Hosted
clusters are reached through their own `oc` contexts, so this is the first thing
to run to see whether a later live command fails for "not logged in" rather than
real drift. It runs only `oc --context NAME get` for the current user and
Infrastructure, with a 10 second request timeout, and probes clusters
concurrently (output order is stable).

States: `unmapped` (no context in the targets file), `not-logged-in` (login
required, or the context does not exist), `unreachable` (timeout or `oc get`
failed), `reachable`. Reachable clusters get an identity result: `verified`
(live API host matches the declaration), `mismatch` (it differs; the wrong
context is probably mapped) or `unverified` (the declaration cannot be compared;
the reason is printed).

The targets file is `$MOC_ENV_TARGETS`, else `$XDG_CONFIG_HOME/moc-env/targets.yaml`,
else `~/.config/moc-env/targets.yaml`. A missing file means no targets.

```yaml
clusters:
  oac-example-infra:
    context: example-hub
  oac-example-gpu:
    context: example-gpu
```

Only `context` (a non-empty string not starting with `-`) is allowed per
cluster; any other key is an error, so tokens and credentials cannot be stored
there. `--template` prints a skeleton with every listed cluster commented out
(valid but empty as printed; uncomment and fill in) and runs no `oc`.
`capture-live` uses the mapped context when `--context` is omitted;
`verify-live` always needs an explicit `--context` or `--snapshot`.

Exit `0` when every mapped cluster is reachable with identity other than
`mismatch` (unmapped clusters alone do not fail), `1` otherwise, `2` for an
invalid targets file, unknown environment or repository failure.

### `moc-env dns-check ENVIRONMENT [--hub | --workload [NAME]] [--view auto|internal|external] [--ref REPO=REF] [--dns-timeout SECONDS] [--details] [--format text|markdown|json]`

```sh
moc-env dns-check oac-prod
moc-env dns-check oac-prod --details
moc-env dns-check oac-prod --workload workload0 --view internal
moc-env dns-check oac-prod --ref moc-dns=pull/42/head --format json
```

Checks, from this machine, that the DNS names an environment declares resolve
to the declared addresses, and that the authoritative servers publish what the
moc-dns zonefiles say (or, for hosted-cluster names, what the hosted-cluster
values declare, in the delegated zone). It needs `dig` on `PATH` (exit `2` with an install hint
otherwise, before any query). Names come from the hub-image variables
(`api`, `api-int`, `*.apps`), the hosted-cluster values (API internal/external,
the apps wildcard, `dns.records`) and the declared hosted-zone delegations.
See the [user guide](user-guide.md#dns-check) for views, result states and the
macOS note.

- `--view auto` (default) detects the internal view with a canary lookup (the
  hub's `api-int` name, or `dns_canary` for the environment in the
  configuration file); `internal` and `external` force it.
- `--ref REPO=REF` reads declarations from a branch or pull-request head; the
  output then says the declarations are not from `main`.
- `--dns-timeout` (default 3 seconds) applies per DNS query; `--timeout` is the
  GitHub request timeout.
- `--details` adds a "Zones" section (each zone's name servers, how many agree
  per name, what a disagreeing server answered) and a "Delegations" section
  (declared vs live NS) to text output. JSON always includes them.
- Formats: text, Markdown and JSON. `--details` works in text and Markdown; JSON
  always carries the zone and delegation detail. JSON is the `moc-env/v1` envelope
  plus a `dns` object (`view`, `canary`, `refs`, `dig`, `results`).

Exit `0` unless a finding is at or above `--fail-on` (default `blocking`); `2`
for a missing `dig`, unknown environment or workload, bad `--ref`, or GitHub
failure. Results depend on where and when the command runs, so there is no
snapshot form and `verify-live` does not run it.

### `moc-env capture-live ENVIRONMENT (--workload WORKLOAD | --hub) [--out DIR] [--context NAME]`

```sh
moc-env capture-live bu-ist-demo --workload workload0 \
  --out /private/tmp/bu-ist-demo-workload0-snapshot
moc-env capture-live bu-ist-demo --hub \
  --out /private/tmp/bu-ist-demo-hub-snapshot
moc-env capture-live bu-ist-demo --hub
moc-env capture-live bu-ist-demo --hub --context synthetic-hub
```

Reads a live cluster (as does `verify-live --context`). It uses the existing `oc` session
and runs `oc get ... -o json` without changing kubeconfig or credentials. It
captures only the resource kinds referenced by selected charts plus required
kinds, reduces objects before writing, and refuses a non-empty output directory.
Without `--out`, writes under `./snapshots/` using
`<environment>-<hub|workload>-YYYY-MM-DD-<seconds-since-local-midnight>`.

Use `--repository-root ../MOC` to read declarations from local clones, or omit
it to use GitHub. `--context NAME` passes `--context NAME` to `oc` (default: the
cluster's entry in the targets file, else `oc`'s current context); it never accepts tokens. `--skip-identity-check` records an explicit unverified
identity instead of failing the API-host comparison. `--as USER` adds an
impersonation flag only when requested. `--progress` and `--verbose` control
stderr progress.

Hub capture fails closed if the live API host cannot be compared with the
declared hub API name. Use `--skip-identity-check` only for a deliberate
exception.

Writes a new snapshot directory with mode `0700`; never writes the repository.
Exit `0` when the snapshot is written, `2` for missing `oc`, login failure,
unknown workload, identity failure, or unwritable output.

### `moc-env verify-live ENVIRONMENT (--workload WORKLOAD | --hub) (--context NAME | --snapshot DIR)`

```sh
moc-env verify-live bu-ist-demo --workload workload0 \
  --snapshot /private/tmp/bu-ist-demo-workload0-snapshot
moc-env verify-live bu-ist-demo --hub \
  --snapshot /private/tmp/bu-ist-demo-hub-snapshot
moc-env verify-live bu-ist-demo --hub --context synthetic-hub
```

Compares declarations with exactly one evidence source:

- `--snapshot DIR` reads a captured snapshot offline; it never invokes `oc` and
  never contacts a cluster. Snapshots written before `--context` existed load
  unchanged.
- `--context NAME` reads the cluster live with read-only `oc --context NAME get`.
  It requires `oc` on `PATH` and a login (otherwise exit `2` with the login
  message), checks the API host against the declaration before any other read,
  and supports `--skip-identity-check`. Each kind is fetched once, lazily; nothing
  is written.

The report prints `live <context> · <timestamp>` or `snapshot <timestamp>` in its
title, and ends with `Live evidence only;` or `Snapshot evidence only;`. The JSON
`snapshot` key carries the manifest for both (`source` is `live` or `snapshot`).
Declarations come from GitHub by default, from the response
cache with `--offline`, or from local `oac-apps/` and `oac-infra/` directories
with `--repository-root`.

Reports chart, node, quota, OpenShift AI, and health verdicts. `match` and
`expected-absent` are clean; `drift` and `unverifiable` are not.

A final **Cluster health** section lists findings from four checks over the same
source (rendered by the shared findings renderer, and included in the JSON
`findings` and `cluster_health`):

| Check | Blocking | Advisory | Info |
|---|---|---|---|
| ClusterVersion | `Failing=True`, `Available=False` | | `Progressing=True` (upgrade target), available updates (newest five) |
| ClusterOperators | `Degraded=True` or `Available=False`, per operator | | summary count |
| Argo CD Applications | last operation `Failed`/`Error`; health `Degraded`/`Missing` | `OutOfSync` | health `Progressing`/`Suspended`; summary |
| cert-manager Certificates | expired, `Ready=False`, or expiring within 7 days | expiring within 30 days | summary |

Certificate expiry is measured against the evidence timestamp (the snapshot's
capture time, or the moment a live run opened), so a snapshot gives the same
answer every time. An unreadable kind (Forbidden, failed read) is one `unknown`
advisory finding; a kind the cluster does not serve (no Argo CD or cert-manager)
produces nothing. Snapshots captured before these fields were kept, or without
the kind, give an `unknown` **info** finding ("recapture") so they do not change
the exit code.

`--fail-on` covers these findings, so with the default `advisory` a degraded
operator, failed Argo CD sync or expiring certificate now exits `1`, on hubs and
workloads alike.

Formats: text, JSON, Markdown. Exit `0` for match/expected-absent only, `1` for
drift or unverifiable evidence, `2` for an unknown scope, wrong snapshot, or
repository failure. Hub verification also reports a `forbidden` verdict for
charts blocked only by RBAC; it is visible in the report but does not change the
exit code. A hub cannot use `forbidden` as evidence of a match; missing or
invalid evidence remains `unverifiable`.

Version skew matters: `--repository-root` uses that checkout as-is. If it
predates a workload's current layout, `verify-live` reports an unknown workload
even though `capture-live` could resolve it from the inventory. Use the cached
current declarations, a fresh checkout, or omit `--repository-root`.

## JSON output (moc-env/v1)

`status`, `verify-live`, `targets` and `dns-check` with `--format json` share one finding
model, described by [`docs/schema/moc-env-v1.json`](schema/moc-env-v1.json)
(JSON Schema draft 2020-12). Each document has `schema` (`"moc-env/v1"`),
`command`, `generated_at`, `finding_counts` (`total`, `severity`, `state`) and
`findings`. Every finding has `id`, `check`, `scope` (`hub`, `workload`,
`environment`), `cluster`, `state`, `severity` (`blocking`, `advisory`,
`info`), `reason`, `evidence` (object), `next_action` and `source` (the
repository and path, or `{"live": kind}`).

States are the ones `status` uses (`requested`, `missing`, `partial`, `unknown`,
`pr_open`, `pr_merged`, `declared_in_main`, `blocked`, `value_mismatch`,
`not_applicable`) plus `matches` and `unreachable` for live reads.
`verify-live` rows map `match` to `matches`/info, `expected-absent` to
`not_applicable`/info, `drift` to `value_mismatch`/blocking, `unverifiable` to
`unknown`/advisory, and RBAC-`forbidden` to `unknown`/info (it never changed the
exit code); the original verdict is in `evidence.verdict`. `targets` maps
`not-logged-in`, `unreachable` and `mismatch` to blocking, `unverified` to
advisory, and `verified` and `unmapped` to info.

Stability: the envelope keys above and the Finding fields are stable within v1;
new fields are added only with a new schema version. Every other key (the
`status` checks and phases, the `verify-live` sections, the `targets` rows) keeps
its existing shape but may change. `targets --format json` is now an object with
the per-cluster rows under `targets` (it was a bare list).

## Utility commands

### `moc-env completion BASH_OR_ZSH`

```sh
moc-env completion bash
moc-env completion zsh
```

Prints a completion script for the named shell. It reads no repositories and
writes only stdout. Install it with your shell's normal completion mechanism.

## Audit findings

- The 2026-12-01 audit found every command reachable; the 2026-12-10 refocus
  then removed 15 commands (desired-state export, validation, checks and
  planning, chart-values documentation, placeholders, and the
  `status-hub`/`status-workload` aliases) and folded the scoped status reports
  into `status --hub` and `status --workload`.
- `capture-live` and `verify-live` completed against a real `bu-ist-demo`
  workload session and snapshot.
- `verify-live --repository-root` reflects the supplied checkout exactly; a
  stale checkout can make a declared workload appear unknown.
