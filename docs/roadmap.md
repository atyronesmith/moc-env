# `moc-env` roadmap

## Direction

`moc-env` is a read-only CLI for MOC hub and hosted (workload) clusters. It is
refocusing on day-2 operations: checking that running clusters match their
declarations and are healthy. The cut plan and preparation steps are in the
[ops refocus plan](design/2026-12-10-ops-refocus-plan.md).

No command pushes, creates PRs, approves, merges, comments, or mutates a
cluster.

## Dependency policy

The runtime is standard-library Python plus **PyYAML**. PyYAML is approved for
repository YAML parsing and is locked with `uv.lock`. Any additional runtime
dependency requires an explicit design decision; prefer extending the existing
model and renderers first.

## Completed

- **Repository status**: fleet, environment, hub, and workload status reports
  (`status`, `list`, `diff`) with issue, pull-request, and source provenance,
  response caching, `--offline`/`--refresh`, and rate-limit handling.
- **Chart inventory**: `charts` summary, cluster, and overrides views, with
  `--ref` and `--local` reads.
- **Live snapshots**: `capture-live` and offline `verify-live`; see
  [live-verification.md](design/live-verification.md).
- **DNS check**: `dns-check` compares declared DNS names with the system
  resolver and the authoritative servers (`dig`); see
  [the plan](design/2026-12-10-dns-check-plan.md).
- **KubeVirt checks**: KubeVirt-hosted workloads are checked against their
  infrastructure cluster, its component values, and its kubeconfig secret.

## Removed in the 2026-12-10 refocus

- Desired-state export, validation, comparison, and planning (`export-infra`,
  `export-workload`, `export-environment`, `validate`, `check-infra`,
  `check-workload`, `check-environment`, `plan-infra`): a separate YAML layer
  outside day-2 operations; `status` still reports repository gaps.
- Chart-values documentation (`document-values`, `discover-values`,
  `refresh-doc-catalog`, `charts --view reference`, `charts --view page`):
  documentation generation is not an operations task.
- Placeholders (`generate-infra`, `publish`) and the planned PR-generation and
  Slack publishing phases: mutating workflows are out of scope.
- Report redaction and public-report tooling: reports are not published
  outside the team.
- Bitwarden Secrets Manager, macOS Keychain, and `.env` token sources: tokens
  now come from `GITHUB_TOKEN` or `gh auth token` only.
- `status-hub` and `status-workload`: folded into `status --hub` and
  `status --workload`.

## Next

Steps 6–10 of the [ops refocus plan](design/2026-12-10-ops-refocus-plan.md):

1. Replace GitHub file reads with a git-clone backend.
2. Add a `LiveSource` abstraction so live checks read a cluster or a snapshot.
3. Add a fleet target map from cluster name to `oc` context.
4. Move every command onto one shared finding model.
5. Evaluate the `ClusterVersion`, `ClusterOperator`, Argo CD `Application`, and
   cert-manager `Certificate` data that capture already collects.
