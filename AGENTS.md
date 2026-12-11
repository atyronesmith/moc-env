# AGENTS.md

Guidance for coding agents working in this repository.

## What this is

`moc-env` is a read-only Python CLI for MOC hub and hosted (workload) clusters.
It reports repository configuration state from public CCI-MOC GitHub
repositories (`status`, `charts`, `diff`, `list`) and compares declarations with
an opt-in live snapshot (`capture-live`, `verify-live`). Direction: day-2
operations; see `docs/design/2026-12-10-ops-refocus-plan.md`.

## Rules

- Read-only: never push, open PRs, comment, or mutate GitHub or clusters.
  `oc` runs only from `live_source.py` (via `targets`, `capture-live` and `verify-live --context`), and only `oc get`.
- DNS: read-only queries are allowed only from `dns_check.py` (the `dns-check`
  command), and only for names derived from repository declarations.
  Resolution uses the system resolver (`socket.getaddrinfo`). `dig` is required
  by `dns-check` for authoritative, delegation and response-code queries; run it
  as an argument list (never through a shell) with validated names and servers.
  Never send zone transfers (AXFR/IXFR) or dynamic updates.
- Runtime dependencies are the standard library plus PyYAML. Adding one needs
  an explicit decision.
- Never accept a credential on the command line. Tokens come from
  `GITHUB_TOKEN` or `gh auth token`.
- Snapshots and real reports contain cluster identities; never commit them.
  Fixtures and `docs/samples/` are synthetic only.
- 4-space indentation, no tabs. Verify after writing files.

## Layout

- `src/moc_env/cli.py`, `cli_support.py`, `live_cli.py`: argument parsing and handlers.
- `checks.py`, `cross_repo.py`, `phases.py`, `suggestions.py`, `check_descriptions.py`: the `status` check engine.
- `observed.py`, `model.py`: repository observations and the check/report model.
- `charts.py`, `feature_charts.py`, `chart_overrides.py`: `oac-apps` chart inventory.
- `live_source.py`: `LiveSource` with `OcLiveSource` (lazy `oc get`) and `SnapshotLiveSource`; `capture_live.py` (`open_live`, snapshot writer) and `verify_live.py` (checks over any source; each section declares its kinds).
- `live_checks.py`: cluster-health checks (ClusterVersion, ClusterOperators, Argo CD, Certificates) as pure functions from a `LiveSource` to `Finding`s; each declares its kinds.
- `findings.py`: the shared `Finding` model, `moc-env/v1` envelope (`docs/schema/moc-env-v1.json`), `--fail-on` exit rule, and generic findings renderer; new checks emit `Finding`s.
- `dns_expected.py`, `dns_resolver.py`, `dns_check.py`, `dns_cli.py`: the `dns-check` command. `dns_expected.py` builds the declared names from repository inputs (pure); `dns_resolver.py` has the system resolver and `dig` wrappers; `dns_check.py` is the only module that queries them and builds the `Finding`s; `dns_cli.py` is parsing and rendering. `dns_names.py` validates names; `zonefile.py` parses moc-dns zonefiles.
- `targets.py`, `targets_cli.py`: the cluster -> `oc` context map (`targets.yaml`, `context` only) and the `targets` reachability/identity probe.
- `github.py`, `github_tarball.py`, `github_cache.py`, `local_repository.py`: repository readers.
- `report.py`, `report_fields.py`, `text_table.py`: text, JSON, and Markdown rendering.
- `data/environments.yaml`: packaged configuration (repositories by role, environment registry); `MOC_ENV_CONFIG` overrides it.
- Never hard-code a repository name; import the constants from `repositories.py`.

## Checks

```sh
make check        # ruff, mypy, tests with coverage, PII scan, build
make test         # unit tests only
make sample-reports   # regenerate docs/samples after renderer changes
```

Rendered-output tests compare against fixtures; regenerate them with
`tools/generate_report_fixtures.py` only for intentional changes and review the
diff.
