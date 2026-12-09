# `moc-env` command reference

This reference covers every command in the current CLI: 20 working commands and
two placeholders for planned operations. It records what each command reads,
what it writes, which output formats it supports, and whether it still fits the
current workflow.

The audit was performed on 2026-12-01 against the working tree. Every command
below responded to `--help`; the repository-reading paths were exercised with
the local response cache, the documentation generators with the local `../MOC`
clones, and the live pair against a real `bu-ist-demo` workload session.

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

| Command | Purpose | Reads | Writes or external calls | Status |
|---|---|---|---|---|
| `list` | List defined hub and workload clusters | `oac-infra` inventory, packaged registry | User cache | Working |
| `status` | Fleet table, or one environment's hub + workload checks | GitHub repositories, issue, optional PRs | User cache | Working |
| `status-hub` | Hub-scoped checks for one environment, or the fleet table | Same as `status` | User cache | Working |
| `status-workload` | Workload-scoped checks for one environment, or the fleet table | Same as `status` | User cache | Working |
| `diff` | Compare two environments' repository structure | GitHub repositories | User cache | Working |
| `charts` | Show chart composition, overrides, reference, or one combined page | `oac-apps`, optionally local/cached | User cache; optional `--output` | Working |
| `capture-live` | Capture a read-only cluster snapshot with `oc` | Live cluster, declarations | New snapshot directory; never the repository | Working, needs an `oc` session |
| `verify-live` | Compare declarations with an offline snapshot | Snapshot, declarations | Optional `--output` | Working |
| `document-values` | Generate the topic-first chart-values guide | `oac-apps`, `docs/variables/`, catalog cache | Optional `--output` | Working; keep, distinct from `charts --view reference` |
| `refresh-doc-catalog` | Refresh cached documentation sources from local clones | `../MOC` clones | `.cache/doc-catalog/` | Working, maintainer workflow |
| `discover-values` | Reconcile discovered values with manual definitions | Local `oac-apps`, catalog cache | Optional `--output` | Working, maintainer workflow |
| `export-infra` | Export a draft hub desired-state document | GitHub repositories | YAML to stdout or `--output` | Working |
| `export-workload` | Export a draft workload desired-state document | GitHub repositories | YAML to stdout or `--output` | Working |
| `export-environment` | Export a draft Environment bundle | GitHub repositories, issue | YAML to stdout or `--output` | Working; may need `--issue` |
| `generate-infra` | Planned hub-config generation from one file | Nothing | Nothing | Placeholder |
| `validate` | Validate a local desired-state YAML file | Local file only | Optional `--output` | Working |
| `check-infra` | Compare a hub desired-state document with merged `main` | Desired state, GitHub repositories | Optional `--output` | Working |
| `check-workload` | Compare a workload desired-state document with merged `main` | Desired state, GitHub repositories | Optional `--output` | Working |
| `check-environment` | Compare an Environment bundle with merged `main` | Desired state, GitHub repositories | Optional `--output` | Working |
| `plan-infra` | Produce a read-only repository change plan | Desired state, GitHub repositories | Optional `--output` | Working |
| `publish` | Planned external report publishing | Nothing | Nothing | Placeholder |
| `completion` | Print a Bash or Zsh completion script | None | stdout only | Working |

No working command was found to be obsolete. `generate-infra` and `publish` are
explicit placeholders. The overlap between `document-values` and `charts --view
reference` is intentional: `charts` documents what each cluster receives and
how values are set, while `document-values` assembles reviewed human
explanations, defaults, relationships, and source references.

## Common options

These options appear on most repository-reading commands.

| Option | Effect |
|---|---|
| `--format {text,json,markdown}` | Select report format. The accepted set depends on the command. |
| `--output FILE` | Write the report there instead of stdout. An omitted `--format` is inferred from `.md`, `.markdown`, `.json`, or `.txt`. |
| `--redact` | Replace IP and MAC addresses, hardware node names, and personal identifiers with stable keyed pseudonyms before writing the report. |
| `--redact-key-file PATH` | Read the redaction key from a file instead of `MOC_ENV_REDACTION_KEY`. |
| `--redact-term TERM` | Replace an additional literal value, such as a host name outside a `node_name` field. Repeatable. |
| `--offline` | Read only the local GitHub response cache; fail on a miss. Mutually exclusive with `--refresh`. |
| `--refresh` | Ignore cached responses and fetch current data. Mutually exclusive with `--offline`. |
| `--backend {tarball,api}` | Read repository files from commit tarballs (default) or the per-file API. |
| `--no-auth` | Force unauthenticated GitHub access. |
| `--bws-secret-id`, `--env-file`, timeout options | Credential selectors and request timeout; see the [user guide](user-guide.md#authentication). |
| `--no-prs` | Skip pull-request reads on status, comparison, and plan commands. |
| `--prs` | Inspect pull requests even when unauthenticated. |
| `--ref REPO=REF` | Read a repository at a branch or pull-request head. Repeatable. |
| `--local REPO=PATH` | Read `oac-apps` from a local checkout. Available on `charts` only. |
| `--repository-root PATH` | Read local `oac-apps/` and `oac-infra/` declarations. Available on live commands and documentation commands. |

Exit codes are consistent across the CLI:

| Result | Code |
|---|---:|
| Successful report, export, plan, validation, or comparison without hard differences | `0` |
| Hard comparison difference, status gap matching `--fail-on`, or live drift | `1` |
| Invalid input, failed repository read, offline cache miss, parse failure, or output failure | `2` |

### Report redaction

Reports are unredacted by default for local inspection. Pass `--redact` before
sharing or publishing a report:

```sh
export MOC_ENV_REDACTION_KEY="$(openssl rand -hex 32)"
moc-env status oac-prod --format markdown --redact --output site/status.md
```

The key must be at least 16 bytes. Hex strings of 32 characters or more are
decoded as bytes; other values are used as UTF-8. The same key and identifier
always produce the same token, so repeated publications remain diffable.
Rotating the key changes every token and should be followed by a full republish.

Redacted output replaces:

- IPv4 and IPv6 addresses, including address literals inside URLs;
- MAC addresses in colon, hyphen, and Cisco dotted forms;
- hardware node names and other values under keys such as `node_name`;
- email addresses, phone numbers, non-placeholder UUIDs, and macOS home paths.

It deliberately keeps repository names, paths, chart names, commit SHAs, issue
and pull-request numbers, environment and cluster names, and role-and-ordinal
host names such as `control-0`. Redacted Markdown and text carry a footer with
a short key fingerprint; redacted JSON objects gain a top-level `redaction`
object.

Set `MOC_ENV_REQUIRE_REDACTION=1` to make report output fail unless `--redact`
is present. Publishing jobs should set it so a renderer change cannot silently
emit raw identifiers. Before deploying, scan the rendered files with
`python tools/check_redaction.py SITE_DIR`.

### Public report policy

Published reports are repository-based only. Chart-value notes can embed
operator commands from `oac-apps`, such as `oc get pvc` or
`oc adm release info`. The `charts --view page` and `charts --view reference`
views include those notes; the summary, cluster, and status views do not.

Publishing jobs should run:

```sh
python tools/check_public_reports.py SITE_DIR
```

The gate fails on `oc`, `kubectl`, and `openshift-install` command lines. A
report tool never executes those commands; `moc-env` is read-only and reads
repository configuration from GitHub.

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

Options: `--issue`, `--details`, `--fail-on`, `--no-prs`/`--prs`, `--ref`,
formats, output, cache, backend, credentials, and `--verbose`. On an
interactive terminal, progress updates a single stderr line in place and is
cleared before the report; `--verbose` prints one line per step instead.
Redirected stderr stays quiet unless `--verbose` is given. Pull requests are
skipped when unauthenticated unless `--prs` is explicit.

Formats: text, JSON, Markdown. Exit `0` after a successful report by default;
`--fail-on blocking` or `--fail-on advisory` makes matching gaps exit `1`. Text
reports use the terminal width, up to 160 columns, for both table columns and
wrapped prose; redirected output and `--output` files use 100 columns so the
rendering stays stable.

### `moc-env status-hub [ENVIRONMENT]` and `moc-env status-workload [ENVIRONMENT]`

```sh
moc-env status-hub bu-ist-demo
moc-env status-workload bu-ist-demo
moc-env status-workload bu-ist-demo --workload workload1
```

Run only the hub or workload scope for one environment. Without an environment,
both print the defined-cluster table. `status-workload` accepts `--workload` to
limit the report to one workload; omitting it covers every workload in the
environment. Options and exit behavior match `status`.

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
moc-env charts --view reference --output reports/chart-reference.md
moc-env charts --view page --local oac-apps=../MOC/oac-apps --output page.md
```

Reads how `oac-apps` composes clusters:

| View | Content |
|---|---|
| `summary` | Workload and hub matrices, feature and group chart lists, undeployed and library charts, and infrastructure-cluster roles. Default. |
| `cluster` | One section per cluster with ApplicationSet, placement, feature label, values files, and unmet required values. |
| `reference` | Hub and workload chart groups, optional features, and per-chart values tables. Defaults to Markdown. |
| `overrides` | Deployment value files compared with chart defaults; reports changed and added keys. |
| `page` | One Markdown page combining summary, per-cluster values, and reference. Markdown only. |

Without an environment, the command covers deployment hubs and workloads;
`--all-clusters` adds test clusters. `--workload` requires an environment and
limits the view. `--chart` filters the reference and overrides views.
`--local REPO=PATH` reads a checkout with no network or credentials; the footer
records its `HEAD`, branch, and dirty state. `--ref REPO=REF` reads another
commit. A repository cannot be named in both `--local` and `--ref`.

Formats: text, JSON, Markdown, except `page` (Markdown only). Exit `0` on
success, `1` when the inventory records errors or an unrecognized
ApplicationSet, and `2` on invalid cluster selection, unreadable declarations,
or output failure.

## Live cluster verification

### `moc-env capture-live ENVIRONMENT (--workload WORKLOAD | --hub) [--out DIR]`

```sh
moc-env capture-live bu-ist-demo --workload workload0 \
  --out /private/tmp/bu-ist-demo-workload0-snapshot
moc-env capture-live bu-ist-demo --hub \
  --out /private/tmp/bu-ist-demo-hub-snapshot
moc-env capture-live bu-ist-demo --hub
```

The only command that reads a live cluster. It uses the existing `oc` session
and runs `oc get ... -o json` without changing kubeconfig or credentials. It
captures only the resource kinds referenced by selected charts plus required
kinds, reduces objects before writing, and refuses a non-empty output directory.
Without `--out`, writes under `./snapshots/` using
`<environment>-<hub|workload>-YYYY-MM-DD-<seconds-since-local-midnight>`.

Use `--repository-root ../MOC` to read declarations from local clones, or omit
it to use GitHub. `--skip-identity-check` records an explicit unverified
identity instead of failing the API-host comparison. `--as USER` adds an
impersonation flag only when requested. `--progress` and `--verbose` control
stderr progress.

Hub capture fails closed if the live API host cannot be compared with the
declared hub API name. Use `--skip-identity-check` only for a deliberate
exception.

Writes a new snapshot directory with mode `0700`; never writes the repository.
Exit `0` when the snapshot is written, `2` for missing `oc`, login failure,
unknown workload, identity failure, or unwritable output.

### `moc-env verify-live ENVIRONMENT (--workload WORKLOAD | --hub) --snapshot DIR`

```sh
moc-env verify-live bu-ist-demo --workload workload0 \
  --snapshot /private/tmp/bu-ist-demo-workload0-snapshot
moc-env verify-live bu-ist-demo --hub \
  --snapshot /private/tmp/bu-ist-demo-hub-snapshot
```

Compares an offline snapshot with declarations. It never invokes `oc` and never
contacts a cluster. Declarations come from GitHub by default, from the response
cache with `--offline`, or from local `oac-apps/` and `oac-infra/` directories
with `--repository-root`.

Reports chart, node, quota, OpenShift AI, and health verdicts. `match` and
`expected-absent` are clean; `drift` and `unverifiable` are not.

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

## Chart-values documentation

These commands support the generated chart-values guide. They are different from
the per-cluster `charts` views: they explain values across environments and are
maintained with reviewed manual definitions.

### `moc-env document-values`

```sh
moc-env document-values
moc-env document-values --output reports/chart-values.md
```

Generates the environment-independent Markdown guide from merged `main`.
Manual definitions in `docs/variables/` supply explanations, relationships, and
defaults; discovery fills in where each key appears. Source references use
compact IDs and one appendix. Output is always Markdown; use `--output` to write
a file.

Reads GitHub or the response cache. Exit `0` on success, `2` on repository,
catalog, or output failure.

### `moc-env refresh-doc-catalog`

```sh
moc-env refresh-doc-catalog
moc-env refresh-doc-catalog --format json
```

Refreshes cached documentation sources from local clones under `../MOC` by
default. It records each source's repository HEAD commit, content hash, and
cached text under `.cache/doc-catalog/`. It does not modify manual definitions.

Options: `--repository-root`, `--cache-root`, `--format {text,json}`,
`--output`. JSON reports cache entries under `entries`. Exit `0` on success,
`2` on a missing clone or catalog error.

### `moc-env discover-values`

```sh
moc-env discover-values
moc-env discover-values --format json
```

Compares values discovered in a local `oac-apps` clone with the manual
definitions. Reports new variables, definitions without current occurrences,
changed or missing evidence, default conflicts, and unsupported YAML files.
Manual definitions are never overwritten.

Options: `--repository-root`, `--cache-root`,
`--format {markdown,text,json}`, `--output`. Exit `0` on success, `2` on a
missing clone or read failure.

## Desired-state workflow

The intended sequence is: export a draft, review and edit it, validate it,
compare it with `main`, then produce a read-only plan. No command in this
section writes to GitHub or opens pull requests.

### `moc-env export-infra ENVIRONMENT`

```sh
moc-env export-infra bu-ist-demo
moc-env export-infra bu-ist-demo --output desired-state/infra-clusters/bu-ist-demo-infra.yaml
```

Exports a deterministic `moc-env/v1alpha1` `InfraCluster` snapshot from merged
`main`, with source provenance and extraction confidence. It is a draft
observation, not a deployment claim. Output is YAML. Exit `0` on success, `2` on
repository or output failure.

### `moc-env export-workload ENVIRONMENT WORKLOAD`

```sh
moc-env export-workload bu-ist-demo workload0
```

Exports a deterministic `WorkloadCluster` snapshot with parent hub, inventory,
boot image, hosted-cluster and component values, applications, and provenance.
Missing scopes remain explicit. Output is YAML. `WORKLOAD` accepts `workload0` or
the full cluster name. Exit `0` on success, `2` on an unknown workload,
repository failure, or output failure.

### `moc-env export-environment ENVIRONMENT`

```sh
moc-env export-environment bu-ist-demo
moc-env export-environment oac-prod --issue 123
```

Exports a draft `Environment` bundle referencing the hub and workload clusters,
domain, network, and MOC issue. Known environments use their registered issue;
otherwise pass `--issue` (a MOC-issues number). With `--offline`, the issue must
already be cached. Output is YAML. Exit `0` on success, `2` when no issue is
known or a repository read fails.

### `moc-env validate FILE`

```sh
moc-env validate desired-state/infra-clusters/bu-ist-demo-infra.yaml
```

Validates one local desired-state document: `InfraCluster`, `WorkloadCluster`,
or `Environment`. It is local and read-only and does not need GitHub
credentials. Checks include schema, required fields, duplicate keys, unknown
fields as warnings, secret-like fields as errors, CIDR and domain syntax, and
cross-reference consistency.

Formats: text, JSON, Markdown. Exit `0` for valid, `2` for invalid or unreadable
input. A malformed or non-mapping document is reported as invalid evidence
rather than a traceback.

### `moc-env check-infra FILE`, `check-workload FILE`, `check-environment FILE`

```sh
moc-env check-infra desired-state/infra-clusters/bu-ist-demo-infra.yaml
moc-env check-workload desired-state/workload-clusters/bu-ist-demo-workload0.yaml
moc-env check-environment desired-state/environments/bu-ist-demo.yaml
```

Validate the document, then compare it with merged `main`. Comparison states
include `matches_main`, `missing_from_main`, `value_mismatch`,
`unexpected_in_main`, `unsupported_check`, `ambiguous`, and `pr_open`.

Options: `--format`, `--output`, `--no-prs`, cache, backend, and credentials.
There is no `--fail-on`; a hard difference exits `1`. Use `--no-prs` to avoid
pull-request reads.

Formats: text, JSON, Markdown. Exit `0` with no hard differences, `1` with a hard
difference, `2` for an invalid document or repository failure.

### `moc-env plan-infra FILE`

```sh
moc-env plan-infra desired-state/infra-clusters/bu-ist-demo-infra.yaml
moc-env plan-infra desired-state/infra-clusters/bu-ist-demo-infra.yaml \
  --format markdown --output reports/bu-ist-demo-infra-plan.md
```

Produces a read-only change plan for a hub desired-state document. It maps
differences to `create`, `update`, `delete`, and `manual_review` operations and
records the target repository, branch, path, field, reason, and dependency.
Default branch naming is one deterministic branch per repository.

It does not create branches, commits, worktrees, pull requests, or comments.
Formats: text, JSON, Markdown. Exit `0` even when changes are planned; exit `2`
for invalid input or repository failure. Only hub desired-state documents are
supported; workload and Environment bundles use their checks.

### `moc-env generate-infra [FILE]`

```sh
moc-env generate-infra
moc-env generate-infra desired-state/infra-clusters/bu-ist-demo-infra.yaml
```

Placeholder for the planned local branch and commit generation. It accepts an
optional desired-state file and `--output-worktree` for the intended interface,
prints:

```text
Coming soon... Generate hub config from a single file.
```

It reads nothing, writes nothing, and exits `2` so automation does not treat the
planned operation as completed.

## Utility commands

### `moc-env publish [slack]`

```sh
moc-env publish slack
```

Placeholder for publishing reports to external services. The only target is
`slack` (the default), which would post the current status to the Slack canvas.
It prints:

```text
Coming soon... Post the current status to the Slack canvas.
```

It reads nothing, contacts no service, writes no files, and exits `2`.

### `moc-env completion BASH_OR_ZSH`

```sh
moc-env completion bash
moc-env completion zsh
```

Prints a completion script for the named shell. It reads no repositories and
writes only stdout. Install it with your shell's normal completion mechanism.

## Planned commands

These names appear in the roadmap or design notes but are not implemented in the
current CLI. `generate-infra` and `publish slack` exist only as placeholders;
the names below are not wired into argparse at all:

| Name | Planned purpose | Status |
|---|---|---|
| `validate-plan` | Validate generated changes and PR bodies | Planned |
| `publish-plan` | Push planned branches and create draft PRs | Planned |

See the [roadmap](roadmap.md) for sequencing and [slack-app-setup.md](slack-app-setup.md)
for the app setup that would support the Slack path. The mutating commands are
not part of the read-only workflow and must not be added to automation until
their phases are implemented.

## Audit findings

- All 20 working commands are reachable and current; none should be removed as
  dead code. `generate-infra` and `publish slack` are present as placeholders.
- The repository status, chart, documentation, export, validation, check, and
  plan paths were exercised from cached data and local clones.
- `capture-live` and `verify-live` completed against a real `bu-ist-demo`
  workload session and snapshot.
- The only defect found during the audit was `validate` crashing on an empty
  document; it now reports `document: expected a YAML mapping` and exits `2`.
- `export-environment` requires `--issue` for environments without a registered
  MOC issue, and offline use requires that issue to be cached.
- `verify-live --repository-root` reflects the supplied checkout exactly; a
  stale checkout can make a declared workload appear unknown.
