# Ops refocus: cut plan and preparation for day-2 features

Status: Steps 0–5 done on branch `ops-refocus` (2026-12-10); steps 6–10 open.

## Progress

| Step | State | Notes |
|---|---|---|
| 0 Housekeeping | Done | `AGENTS.md` added; `update-samples`/`EXAMPLE_DIR` removed |
| 1 Placeholders | Done | |
| 2 Desired-state layer | Done | |
| 3 Docs generators | Done | Kept `charts --view overrides` (useful for "what is customized on this cluster"); cut `reference` and `page` |
| 4 Redaction/publishing | Done | Decision 1 taken as "cut" |
| 5 CLI surface | Done | `status --hub` / `status --workload [NAME]`, no aliases; credentials are `GITHUB_TOKEN` then `gh` |
| Dead code | Done | vulture pass over `charts.py`, `report.py`, `cli.py`, `registry.py` |
| 6a Repositories in config | Done | `repositories` section in the config file, `MOC_ENV_CONFIG` override; no hard-coded repository names in code |
| 6b Git-clone backend | Open | Schedule around PR #61 |
| 6c Per-environment repositories | Open | PR #61 gives each hub its own `hub-config-<name>` repo; needs an `environments.<name>.repositories` override threaded through the readers |
| 7–10 Live layer prep | Open | |

Result so far: 27k → 17.7k source lines, 25.7k → 18.9k test lines,
22 → 7 commands, 1000 → 751 tests, all green.

## Goal

Refocus `moc-env` on what an operator managing MOC hubs and hosted clusters
needs. Keep the bring-up checker and the cross-repository consistency checks.
Remove the desired-state, documentation-generation, and publishing layers.
Then reshape the live boundary so day-2 commands (`health`, Argo CD sync,
expiry, inventory reconciliation, capacity) can be added without another
rewrite.

Target: roughly 27k → 12–14k lines of source before new features, with tests
shrinking proportionally.

## What stays

| Command / module | Reason |
|---|---|
| `status` (phases, NEXT, NOT CHECKED) | Unique bring-up value; nothing else does it |
| `checks.py`, `cross_repo.py`, `phases.py`, `suggestions.py`, `workload_networks.py`, `boot_image.py`, `registry.py` | The check engine behind `status` |
| Cross-environment address-uniqueness checks | Real collision prevention |
| `list` with console/API URLs | Fleet entry point; becomes the cluster iterator for new commands |
| `charts` `summary` and `cluster` views | "What does cluster X receive?" |
| `diff` | "Why does prod differ from dev?" |
| `capture-live` / `verify-live` | Become the base of the live layer (reshaped in step 7) |
| `model.py`, `observed.py`, `report.py`, `report_fields.py`, `text_table.py` | Shared observation and finding model; trimmed, not removed |
| `completion`, `environment_cache.py` | Cheap and used |

## Decisions needed before starting

1. **Redaction.** Is any status report published outside the team today? If
   not, cut it (step 4). If yes, keep `redaction.py` only and drop the rest.
2. **`charts --view page` for ops-docs.** The roadmap says ops-docs consumes
   the page view. If someone still regenerates it, keep `page` until helm-docs
   (or similar) runs in `oac-apps` CI, then cut it.
3. **PR #61 (hub-config repo split).** If it is landing soon, do step 6
   (git-clone backend) after the split so path logic is rewritten once.
4. **Hosted-cluster access model** for the live layer: ACM search API on the
   hub versus per-cluster kubeconfig contexts. Affects step 7.

## Removal steps

Each step is one PR, ends with `make check` green, and updates
`docs/commands.md`, `docs/user-guide.md`, `docs/roadmap.md`, `README.md`, and
`completion.py` `COMMANDS`. Order is chosen so each step only touches
modules that nothing kept depends on.

### Step 0 — housekeeping

- Add `AGENTS.md` (required by repo conventions).
- Fix the README link to the nonexistent `docs/examples/README.md`; drop the
  `update-samples` / `EXAMPLE_DIR` Makefile target if it has no destination.

### Step 1 — remove placeholders

- `cli.py`: `generate-infra`, `publish` entries and handlers.
- `docs/slack-app-setup.md`, Slack section of the roadmap, phases 9–11.
- Risk: none.

### Step 2 — remove the desired-state layer (~3.4k src, ~2.1k tests)

Only `cli.py` imports these, so the cut is clean.

- Source: `export.py`, `validate.py`, `compare.py`, `plan.py`.
- Commands: `export-infra`, `export-workload`, `export-environment`,
  `validate`, `check-infra`, `check-workload`, `check-environment`,
  `plan-infra`.
- Tests: `test_export.py`, `test_validate.py`, `test_compare.py`,
  `test_comparison_acceptance.py`, `test_environment.py`, `test_plan.py`,
  `test_desired_state_review_fixes.py`.
- Samples: `docs/samples/*-infra.yaml`, `*-workload0.yaml`,
  `*-environment.yaml`, and the `*-comparison.md`, `*-validation.md`,
  `*-infra-plan.md` outputs; update `tools/generate_sample_reports.py`.
- Docs: `docs/design/2026-12-07-environment-profile.md` (mark rejected or
  delete), `review-fix-acceptance.md` sections about these commands.
- Check: `model.py` may hold `InfraCluster`/`WorkloadCluster` document types
  used only by export; remove what becomes unreferenced (`ruff` + `vulture`
  or a grep pass).

### Step 3 — remove the documentation generators (~3k src, ~3k tests)

- Source: `chart_values.py`, `chart_value_discovery.py`, `doc_catalog.py`,
  `docs/variables/`, `docs/sources.yaml`, `.cache/doc-catalog` handling.
- Commands: `document-values`, `discover-values`, `refresh-doc-catalog`.
- `charts` views: drop `reference` and `overrides` (and `page` per decision 2).
  This is the one entangled cut: `charts.py` imports `chart_reference` and
  `chart_overrides`; remove `include_reference`/`include_overrides` paths and
  the `--chart` filter if only those views used it. Delete
  `chart_reference.py`, `chart_page.py`, `chart_overrides.py`,
  `chart_value_compare.py` once unreferenced. Keep `feature_charts.py` — it is
  used by `cross_repo.py` and `verify_live.py`.
- Tests: `test_chart_values*.py`, `test_chart_value_discovery.py`,
  `test_doc_catalog.py`, `test_chart_reference*.py`, `test_chart_page*.py`,
  `test_chart_markdown_navigation.py`, `test_chart_summary_extras.py`,
  `test_chart_overrides.py`, and the reference/page cases in `test_charts.py`
  and `test_local_charts.py`.
- Docs: `chart-values-documentation-plan.md`, `docs/samples/chart-values.md`.

### Step 4 — remove publishing and redaction (per decision 1)

- Source: `public_reports.py`, `redaction.py`, redaction options and
  `redact_output` in `cli_support.py`, `MOC_ENV_REQUIRE_REDACTION`.
- Tools: `check_public_reports.py`, `check_redaction.py`,
  `render_public_reports.py`, `create-gist.sh`, `md2html.sh`,
  `github-markdown-page.css`, `pandoc-no-table-widths.lua`.
  Keep `check_pii.py` (protects the repo itself).
- Tests: `test_redaction.py`, `test_public_reports.py`,
  `test_public_report_policy.py`.
- Docs: `2026-12-04-public-report-redaction.md`, redaction sections of
  `commands.md`.

### Step 5 — simplify the CLI surface

- Fold `status-hub` / `status-workload` into `status --hub` /
  `status --workload [NAME]`. Keep the old names as hidden aliases for one
  release, then remove.
- Reduce `credentials.py` to: `GITHUB_TOKEN`, then `gh auth token`, then
  unauthenticated. Drop Bitwarden, Keychain, and `--env-file`. Shrink
  `test_credentials.py` accordingly.
- Report formats: keep `text` and `json`; keep `markdown` only for `status`.
  Trim `report.py` renderers that only served removed commands.

### Step 6 — replace GitHub file reading with git clones

Today there are three readers: per-file REST (`github.py` + `github_cache.py`),
tarballs (`github_tarball.py`), and two local readers
(`local_repository.py`, `verify_live.LocalRepositories`).

- Clone each repository with `git clone --filter=blob:none` into the
  existing cache root; `git fetch` on each run; `--offline` means skip fetch.
- Read files through one local reader (merge the two existing ones).
- Keep the REST client only for issues and pull requests.
- Remove `--backend`, `github_tarball.py`, the file-response half of
  `github_cache.py`, and `test_github_tarball.py`; rewrite file-cache cases in
  `test_github.py`, `test_pr_file_cache.py`.
- Docs: `2026-11-19-github-immutable-cache-hits.md`,
  `2026-11-17-github-accounting-...md` (archive).
- `--ref REPO=REF` becomes `git checkout` of a fetched ref; `--local` and
  `--repository-root` become "use this clone instead of the cache".

## Preparation for the new features

### Step 7 — a live source abstraction

`capture_live.py` runs `oc get` and writes files; `verify_live.Snapshot`
reads them. Split that into one interface:

```text
LiveSource
  get(kind, namespace=None) -> list[object]
  identity() -> api host, user
  ├── OcLiveSource        # runs oc get -o json against a context
  └── SnapshotLiveSource  # reads a capture-live directory
```

- `verify-live` takes `--context NAME` (live) or `--snapshot DIR` (offline).
  Capture stays for offline and air-gapped review.
- Keep the existing API-host identity check before any read.
- Move resource kind lists out of `capture_live.REQUIRED` into the checks
  that need them, so each new check declares its own kinds.

### Step 8 — a fleet target map

New commands iterate over every cluster. `list` already knows hubs, hosted
clusters, and estimated API URLs. Add:

- `~/.config/moc-env/targets.yaml` mapping cluster name → `oc` context (or
  hub context + ACM search, per decision 4); never stores credentials.
- `moc-env targets` to show which clusters are reachable with the current
  login, so failures are "not logged in" rather than "drift".

### Step 9 — one finding model for every command

New commands should emit the same finding shape `status` already uses
(`model.py` check results: id, scope, cluster, state, evidence, next action),
so text/JSON rendering, `--fail-on`, and exit codes are shared.

- Make `report.py` render a generic list of findings grouped by cluster, with
  the bring-up phase table as a `status`-specific section on top.
- Freeze a JSON schema version (`moc-env/v1`) for findings so cron jobs and
  alerting can depend on it.
- Exit codes stay: 0 clean, 1 findings at or above `--fail-on`, 2 tool error.

### Step 10 — use data already captured

Before writing new commands, wire `verify-live` to evaluate what capture
already collects but ignores. This proves the abstractions from steps 7–9:

- `ClusterVersion`: version, available updates, `Failing`/`Progressing`.
- `ClusterOperator`: `Degraded`/`Available=False`.
- Argo CD `Application`: sync and health status, last operation error.
- cert-manager `Certificate`: `notAfter`, `Ready`.

After this, the planned additions (`health`, `argo`, `expiry`,
`inventory`, `capacity`, `changes`, network probes) become new check modules
over `LiveSource` + the finding model rather than new subsystems.

## Expected result

| Area | Before | After step 6 |
|---|---|---|
| Commands | 22 | 7 (`list`, `status`, `charts`, `diff`, `capture-live`, `verify-live`, `completion`) |
| Repository readers | 4 | 1 local + REST for issues/PRs |
| Credential sources | 5 | 2 |
| Report formats | 3 everywhere | text + JSON (+ Markdown for `status`) |

## Risks

- `charts.py` (2.2k lines) is the most entangled cut; do step 3 in two PRs if
  the diff is large (views first, module deletion second).
- Many tests assert full rendered output; expect fixture regeneration in steps
  3–5. Regenerate with `tools/generate_report_fixtures.py`, then review the
  diff rather than trusting it.
- PR #61 changes repository paths; schedule step 6 around it (decision 3).
