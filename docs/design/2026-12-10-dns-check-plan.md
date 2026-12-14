# `dns-check` plan

Status: Implemented (2026-12-10).

## Goal

Answer one question from the operator's machine: **do the DNS names an
environment declares actually resolve, to the addresses the repositories
declare, and is what the authoritative servers publish the same as what the
repositories say?**

Today moc-env only compares declarations with each other (`hub.moc_dns_records`,
`workload.dns_base_domain`, the `diff` delegation facts). Nothing queries DNS,
so an unpublished zonefile change, a stale record after an IP change, or a
broken hosted-zone delegation is invisible.

## Decisions (already made)

| Topic | Decision |
|---|---|
| Command shape | New focused command `moc-env dns-check`. Do not split `status`. Later, `status --include dns` can aggregate it (middle ground, see "Aggregation"). |
| Resolution | `socket.getaddrinfo` (system resolver: what `oc` and browsers see, including macOS VPN split DNS via scoped resolvers). |
| Authoritative / delegation / rcodes | `dig`, from the start. Required for `dns-check`; missing `dig` is exit 2 with an install hint. |
| Python dependencies | None added. |
| Permission | `AGENTS.md` rule added (DNS only from `dns_check.py`, argument-list subprocess, no AXFR/IXFR or updates). |
| Network-view handling | Detect the internal view with a canary lookup, not by detecting the VPN. `--view` overrides. |

Why both resolvers: on macOS, VPN split DNS uses scoped resolvers
(`/etc/resolver/*`, `scutil --dns`) that `dig` ignores (it reads only
`/etc/resolv.conf`). So `dig` must never be the judge of "does this name
resolve here"; `getaddrinfo` is. `dig` is used only where an explicit server or
record type is needed.

## Command

```text
moc-env dns-check ENVIRONMENT [--hub | --workload NAME]
                  [--view auto|internal|external] [--ref REPO=REF ...]
                  [--format text|json] [--output FILE] [--fail-on blocking|advisory|never]
                  [--dns-timeout SECONDS] [credential/offline/refresh/timeout args]
```

- `ENVIRONMENT` required (completion via `mark_environment_argument`).
- No `--hub`/`--workload`: hub plus every workload of the environment.
  `--workload` uses `mark_workload_argument` and accepts the same forms as
  `status --workload`.
- `--view auto` (default) runs the canary. `internal`/`external` skip it.
- `--ref REPO=REF` (repeatable, same syntax and `parse_repository_refs` as
  `diff`/`status`): read declarations from a branch or PR head, for example
  `--ref moc-dns=pull/42/head`, to see before merge what would break or change
  against live DNS. Classification is unchanged; the header and JSON
  `sources` record the refs used, and the text header says
  "declarations from REPO@REF (not main)" so a mismatch is read as a pending
  change, not drift.
- `--dns-timeout` (default 3 s) per query; separate from `--timeout`, which is
  the GitHub HTTP timeout.
- `--fail-on` default `blocking` (same as `targets`/`verify-live`).
- Formats: `text`, `markdown` and `json` (Markdown added 2026-12-14 for reports
  attached to issues and PRs, as `verify-live` already does).
- Registered in `cli.py` `commands`, `completion.py` (command list and
  description), and `docs/schema/moc-env-v1.json` (`command` enum gains
  `dns-check`).

## Architecture

New modules, each small and testable without network:

| Module | Responsibility |
|---|---|
| `dns_expected.py` | Pure: build the list of `Expectation`s from repository inputs (hub-image vars, hub hosted-cluster defaults, workload values, moc-dns zonefile records, declared delegations). No I/O. Plus one adapter that reads those inputs through `GitHubClient`. |
| `dns_resolver.py` | `Resolver` protocol and the two real implementations: `SystemResolver` (`getaddrinfo`, run in a thread with a timeout) and `DigResolver` (subprocess, parses output). Also `dig` discovery (`shutil.which`). |
| `dns_check.py` | Pure: view detection, comparison of expectations with resolver results, `Finding` construction. Takes resolvers by injection. The only module allowed to call the resolvers (per `AGENTS.md`). |
| `dns_cli.py` | `configure_dns_check` / `dns_check_handler`, text renderer, JSON envelope. Pattern: `targets_cli.py`. |

Keep `dns_expected.py` pure so that `status --include dns` can later feed it the
observations `status` already has, without a second set of GitHub reads.

### Expectation model

```python
@dataclass(frozen=True)
class Expectation:
    cluster: str                 # hub name or workload name
    scope: str                   # "hub" | "workload"
    name: str                    # FQDN, validated with capture_live._dns_name rules
    role: str                    # "api", "api-int", "apps-wildcard", "api-internal", "api-external", "record", ...
    expected: tuple[str, ...]    # declared IPs; empty means "must resolve, address not declared"
    view: str                    # "internal" | "external" | "any"
    wildcard: bool               # query a random label under it instead of the literal name
    zone: str | None             # moc-dns zone that declares it, if any
    source: dict[str, str]       # repository, path, field
```

Wildcards: query `moc-env-probe-<8 hex>.<suffix>` (random per run, injected RNG
in tests) so caches and real names cannot mask a missing wildcard.

### Names to check

Hub (inputs: hub-image vars in oac-infra, the same values `hub.moc_dns_records`
uses):

| Name | Expected | View |
|---|---|---|
| `api.<cluster_domain_name>.<base_domain>` | `api_ip` | external (reachable from outside the VPN) |
| `api-int.<domain>` | `api_ip` | internal (also the canary) |
| `*.apps.<domain>` (probe label) | `ingress_ip` | external (reachable from outside the VPN) |

Hosted clusters. Inputs are `hosted-clusters/<hub>/values.yaml` (hub defaults)
deep-merged under `hosted-clusters/<hub>/<workload>/values.yaml` (the same layering
Argo CD gives the chart: `applicationsets/templates/hub/hosted-clusters.yaml`
`valueFiles`; `feature_charts.deep_merge` already implements it). Confirmed
against the oac-apps `hosted-cluster` chart (step 0, 2026-12-10):

| Name | Expected | View | Chart source |
|---|---|---|---|
| `api-internal-<clusterName>.<hcpInternalDomain>`, or `services.APIServer.hostname` | `services.APIServer.ipAddress` (record only exists when it is set) | internal | `templates/_helpers.tpl` (`serviceDefaults` APIServer prefix `api-internal`, `serviceHostname`), `templates/dns-records.yaml` |
| `api-external-<clusterName>.<hcpExternalDomain>`, or `kubeAPIServerDNSName` | `services.APIServer.externalIpAddress`, else `ipAddress` | external if `externalIpAddress` is set, else internal | `_helpers.tpl` (`kubeAPIServerDNSName`), `dns-records.yaml` (`$apiTarget`) |
| `*.apps.<clusterName>.<baseDomain>`, or `ingress.hostname` (apps wildcard; probe label) | `ingress.externalIpAddress`, else `ingress.ipAddress` | external if `externalIpAddress` is set, else internal | `dns-records.yaml` (`$ingressHost`, `$ingressTarget`) |
| each `dns.records[].hostname` | `target` (string) or `targets` (list), exactly one required | under an `hcpExternalDomain` that differs from `hcpInternalDomain`: external, otherwise internal | `dns-records.yaml` (`range .Values.dns.records`) |

Notes from the chart that differ from the first draft of this plan:

- The apps wildcard is under `baseDomain`, not an HCP domain, and its address
  comes from `ingress.externalIpAddress`/`ingress.ipAddress`. `ingress.poolAddress`
  is a CIDR the DNS template never reads; do not use it.
- Every generated record (API internal/external, ingress wildcard) exists only
  when `dns.enabled` and `dns.autoGenerate` are true after merging. `dns.records`
  entries need only `dns.enabled`. When the chart publishes nothing, `dns-check`
  emits one `not_applicable` info finding for the cluster instead of expectations.
- A `dns.records` target may be a non-IP (external-dns turns it into a CNAME).
  Non-IP targets become "must resolve, address not declared".
- `OAuthServer`/`Ignition`/`Konnectivity` hostnames are Routes under the HCP
  domains; the chart publishes no DNS record for them, so they are out of scope
  for v1.
- Records published by the chart live in external-dns managed (Route 53) zones,
  not in moc-dns zonefiles, so the authoritative comparison applies to a hosted
  name only when a moc-dns zonefile also declares it.

Delegations (inputs: refactor `diff_observed.hosted_dns_facts` so it returns the
declared NS records and their targets, not just a summary string; `diff` keeps
using the summary):

| Zone | Expected |
|---|---|
| `hcpInternalDomain`, `hcpExternalDomain`, `baseDomain` when delegated | NS set declared in moc-dns or moc-aws |

### Resolver layer

```python
class Resolver(Protocol):
    def addresses(self, name: str) -> Lookup: ...                         # getaddrinfo
class Dig(Protocol):
    def query(self, name: str, rtype: str, server: str | None,
              recurse: bool = True) -> DigAnswer: ...

@dataclass(frozen=True)
class Lookup:
    status: str                  # "ok" | "nxdomain" | "no_data" | "timeout" | "error"
    addresses: tuple[str, ...]
    detail: str | None

@dataclass(frozen=True)
class DigAnswer:
    rcode: str                   # NOERROR, NXDOMAIN, SERVFAIL, REFUSED, or "TIMEOUT"
    records: tuple[tuple[str, str, str], ...]   # (owner, type, data)
    authoritative: bool          # "aa" flag
    server: str
```

`SystemResolver`:
- `socket.getaddrinfo(name, None, type=socket.SOCK_STREAM)`, IPv4 and IPv6,
  de-duplicated and sorted.
- `getaddrinfo` has no timeout: run it in the shared `ThreadPoolExecutor` and
  use `future.result(timeout=dns_timeout)`; on timeout return
  `status="timeout"`. Shut down with `cancel_futures=True, wait=False`.
- Map `socket.gaierror` codes: `EAI_NONAME` (and macOS `EAI_NODATA`) to
  `nxdomain`/`no_data`; `EAI_AGAIN` to `timeout`; others to `error` with the
  message.

`DigResolver`:
- Command: `["dig", "+time=<t>", "+tries=1", "+noall", "+answer", "+comments",
  ("+norecurse" if not recurse), ("@" + server if server), name, rtype]`.
  `subprocess.run(..., capture_output=True, text=True, timeout=t + 2,
  check=False)`, no shell, `env` passed through unchanged.
- Validate before running: `name` passes the `_dns_name` rules (move
  `_dns_name` from `capture_live.py` to a small shared helper and import it in
  both places), `rtype` in `{"A", "AAAA", "NS", "SOA", "CNAME"}`, `server` is
  an IP address or a valid DNS name. Nothing starting with `-` can reach argv.
- Parse `;; ->>HEADER<<- opcode: QUERY, status: NXDOMAIN, ...` and the
  `;; flags: qr aa rd ...` line for rcode and `aa`; parse answer lines
  `owner TTL IN TYPE data`. Exit code 9 or "connection timed out" -> `TIMEOUT`.
- `dig` discovery: `shutil.which("dig")`; if absent the handler exits 2 with
  `moc-env: dns-check requires dig (macOS: built in; RHEL/Fedora: dnf install
  bind-utils; Debian/Ubuntu: apt install dnsutils)`.

Concurrency: one `ThreadPoolExecutor(max_workers=8)` (same constant style as
`targets.PROBE_WORKERS`). Expectations are independent; results are re-sorted
by (cluster, name) so output is deterministic.

### Check flow

1. **Load expectations** from the repositories (GitHub client, honours
   `--offline`, `--refresh` and `--ref`).
2. **Find `dig`**; exit 2 if missing.
3. **Detect the view** (`--view auto`):
   - Canary: the hub's `api-int.<domain>` through `SystemResolver`. Optional
     per-environment override `dns_canary: <name>` in `environments.yaml`
     (validated, packaged default empty).
   - Resolves (to anything) -> `internal`. `nxdomain`/`no_data` -> `external`.
     `timeout`/`error` -> `unknown` (treat as external for classification, and
     say so).
   - Emit finding `dns.view` (info) with the canary name, result, and whether it
     was forced.
4. **Resolve** every expectation through `SystemResolver`.
5. **Explain failures** with `dig` (default server, recursive) for each name
   that did not resolve: records the rcode (NXDOMAIN vs SERVFAIL vs timeout) as
   evidence. Evidence only; never changes the classification, because of the
   macOS scoped-resolver problem.
6. **Authoritative comparison** for names declared in a moc-dns zonefile:
   - `dig NS <zone>` (recursive, default server) to find the zone's servers;
     if none, one `unknown` finding per zone.
   - For each name, query **every** NS: `dig @<ns> +norecurse <name> A`
     (wildcards use the probe label). Compare each answer with the zonefile
     value. This catches "zonefile merged but not published" independently of
     the local view, and a secondary that missed a zone transfer.
   - One finding per name, with per-server answers in evidence; the reason
     names the servers that disagree.
7. **Delegation** for declared hosted zones: `dig NS <zone>` and compare the
   returned NS set with the declared one.
8. Build findings, render, apply `--fail-on`.

### Classification

`resolve` findings (`dns.<cluster>.<name>.resolve`):

| Result | View vs expectation | State | Severity |
|---|---|---|---|
| Resolves, expected IPs all present, no extras | any | `matches` | info |
| Resolves, expected IPs present, extra IPs | any | `value_mismatch` | advisory |
| Resolves, an expected IP missing | any | `value_mismatch` | blocking |
| Resolves, no IP declared | any | `matches` | info (reason says address not declared) |
| `nxdomain`/`no_data` | expectation visible from this view | `missing` | blocking |
| `nxdomain`/`no_data` | internal name, external view | `unknown` | advisory ("not visible from this resolver; rerun on VPN or with --view internal") |
| `timeout`/`error` | any | `unreachable` | advisory |

"Visible from this view": `internal` view sees `internal`, `external` and `any`;
`external` view sees `external` and `any`.

`authoritative` findings (`dns.<cluster>.<name>.authoritative`):

| Result | State | Severity |
|---|---|---|
| Every NS answers authoritatively and equals the zonefile | `matches` | info |
| Any NS differs from the zonefile, or returns NXDOMAIN while the zonefile declares it | `value_mismatch` / `missing` | blocking ("zonefile change not published?" or "NS x.y is stale") |
| No NS found, or every NS is `REFUSED`, timed out, or answered without `aa` | `unknown` / `unreachable` | advisory |
| Some NS agree, others unreachable/`REFUSED` (none differ) | `partial` | advisory |

`delegation` findings (`dns.<zone>.delegation`, scope `environment`):

| Result | State | Severity |
|---|---|---|
| Live NS set equals the declared set | `matches` | info |
| Live NS set differs | `value_mismatch` | blocking |
| No NS returned | `missing` | blocking |
| Nothing declared to compare with | `unknown` | advisory |

Every finding: `check` is a human label ("DNS resolution", "DNS authoritative
answer", "DNS delegation"), `source` points to the repository declaration
(repository, path, field), `evidence` holds expected, resolved, the dig rcode,
the server queried, and the view. `next_action` is set for blocking states.

### Output

Text (header, table, then the generic `render_findings` for non-info lines):

```text
DNS check: example-env (view: internal, canary api-int.hub.example.test resolved)
Results reflect this machine's resolver at 2026-12-10T15:04:05Z.

Cluster   Name                                   Expected      Resolved      Authoritative  Result
hub       api.hub.example.test                   192.0.2.10    192.0.2.10    192.0.2.10     matches
hub       *.apps.hub.example.test                192.0.2.11    192.0.2.12    192.0.2.11     value_mismatch
wl0       api-external-wl0.hcp.example.test      203.0.113.5   -             -              missing
```

JSON: `envelope("dns-check", findings, generated_at=..., dns={"view": ...,
"canary": ..., "dig": {"path": ..., "version": ...}, "results": [...]})`.
`results` is one row per expectation with the same columns as the table.

Not snapshot-able and not part of `verify-live`: results depend on where and
when the command runs.

### Aggregation (later, not v1)

`status --include dns` calls `dns_expected` with the observations `status`
already loaded and appends the `dns-check` findings to the status envelope (a
"DNS" section rendered with the generic renderer, like "Cluster health" in
`verify-live`). Out of scope for this change; v1 keeps `dns_expected` pure so
this is a wiring change only.

## Implementation steps (for Sonnet)

Each step ends with `make check` green. Follow `AGENTS.md`: 4-space indent,
verify indentation after writing, no real hostnames or IPs in tests, fixtures
or docs (use `example.test`, `192.0.2.0/24`, `198.51.100.0/24`,
`203.0.113.0/24`, `2001:db8::/32`).

0. **Confirm names (done 2026-12-10).** Read the oac-apps `hosted-cluster` chart helpers and
   values schema. Write the confirmed hosted-cluster name table (API, ingress,
   `dns.records` fields) into this document, replacing the "Step 0 must
   confirm" note. Stop and ask if the chart contradicts the table.
1. **Shared name validation.** Move `_dns_name` out of `capture_live.py` into a
   helper module (for example `dns_names.py`, with `valid_dns_name`), update
   `capture_live.py`, no behaviour change.
2. **`dns_expected.py`.** `Expectation` dataclass, pure builders for hub,
   hosted clusters and dns.records, plus the GitHub adapter. Reuse
   `nested_value`, `effective_hcp_external_domain`, and the zonefile parser
   from `cross_repo._dns_records_check` (extract it into a shared function
   rather than copying the regex). Unit tests with synthetic values.
3. **Delegation refactor.** Make `diff_observed` expose the declared NS
   records; keep `hosted_dns_facts` output identical (existing `diff` tests
   must pass unchanged).
4. **`dns_resolver.py`.** `SystemResolver`, `DigResolver`, parser, argv
   validation, `find_dig`. Tests: parser over synthetic dig outputs (NOERROR,
   NXDOMAIN, SERVFAIL, timeout, `aa` set/unset, CNAME chain); argv builder
   rejects bad names/servers/types; `SystemResolver` with a patched
   `getaddrinfo` (success, each gaierror code, hang -> timeout).
5. **`dns_check.py`.** View detection and classification as pure functions over
   injected fakes; one test per row of every classification table.
6. **`dns_cli.py` and wiring.** Parser, handler, text and JSON output, exit
   codes (0, 1 via `--fail-on`, 2 for missing dig / unknown environment /
   GitHub errors / bad `--ref`). `--ref` reuses `parse_repository_refs` and
   sets `client.refs` as `diff_handler` does; test that refs reach the reader
   and appear in the header and JSON. Register in `cli.py`, `completion.py`, schema enum. CLI
   tests with fake resolvers; a rendered-output fixture via
   `tools/generate_report_fixtures.py` if the repo pattern requires it.
7. **Config.** Optional `dns_canary` per environment in `environments.yaml`
   and its loader/validation (`registry.py` / `environments_overlay.py`,
   whichever owns per-environment keys). Test override and invalid value.
8. **Docs.** `README.md` (command, dig requirement), `docs/user-guide.md`
   (command table row, a "DNS check" section explaining views and the macOS
   note), `docs/commands.md`, `docs/roadmap.md`, `docs/design/README.md` status,
   `AGENTS.md` layout entries for the new modules, `CONTRIBUTING.md` if it
   lists prerequisites. Mark this plan "Implemented".

## Acceptance criteria

- `moc-env dns-check ENV` with no `dig` on `PATH` exits 2 with the install hint
  and makes no DNS queries.
- On a machine without the internal view, internal-only names are `unknown`
  advisory, not blocking; `--fail-on blocking` exits 0 if nothing else fails.
  Since MOC publishes internal names in public DNS (2026-12), `--view auto`
  reports `internal` everywhere and `--view external` is what exercises this.
- With `--view internal`, the same NXDOMAIN becomes `missing` blocking.
- Hub `api` and `*.apps` NXDOMAIN is blocking in both views.
- A zonefile record whose authoritative answer differs on any NS is blocking
  even when the local resolver cannot see the name; the reason names the stale
  server(s).
- `--ref moc-dns=pull/N/head` reads that ref's zonefiles and the output states
  the declarations are not from main.
- No subprocess is started with `shell=True`; every argv element after `dig`
  is from the validated set.
- `make check` passes, including the PII scan; no real names or addresses in
  the diff.
- JSON validates against `docs/schema/moc-env-v1.json`.

## Review decisions (2026-12-10)

1. Hub `api.<domain>` and `*.apps.<domain>` are reachable from outside the VPN:
   `external`, so an NXDOMAIN from anywhere is blocking. `api-int` stays
   internal.
2. Authoritative comparison queries every NS of the zone.
3. Extra IPs alongside the expected ones are advisory.
4. `--ref` is in v1.

## Implementation notes (2026-12-10)

Differences from the plan as written:

- Step 0 changed the hosted-cluster name table (see "Names to check"), not the
  design: the apps wildcard is under `baseDomain` and uses `ingress.externalIpAddress`
  or `ingress.ipAddress`; chart records exist only when `dns.enabled` (and
  `dns.autoGenerate` for generated ones).
- `SystemResolver` runs each `getaddrinfo` in its own daemon thread rather than
  the shared pool, so a hung lookup neither queues behind others nor blocks
  interpreter exit.
- `Expectation` gained `zone_path` and `zone_expected` (the zonefile's addresses,
  which can differ from the declared ones); `DelegationExpectation` carries a
  `view` (the hub's internal HCP domain is `internal`, others `any`).
- Names declared in the hosted-cluster chart live in external-dns managed zones,
  so they get an authoritative finding only when a moc-dns zonefile also
  declares them.
- A zone whose NS lookup returns nothing yields one `unknown` finding
  (`dns.<zone>.ns`) and no per-name authoritative findings.
- `dig` is located before any GitHub read, so a missing `dig` exits 2 without
  network access. Per-file GitHub failures degrade to `unknown` findings; only
  environment discovery failures and rate limits exit 2.
- `dns.view` uses state `matches` (canary decided), `requested` (forced) or
  `unknown`, always severity `info`.
- `diff_observed` now exposes `read_hosted_dns` / `Delegation` (declared NS with
  name servers); `hosted_dns_facts` output is unchanged. The zonefile regex lives
  in `zonefile.py` and is shared by `cross_repo._dns_records_check`.

## Deferred

- **Hub `dns_ip` as an internal resolver.** The hub-image vars include `dns_ip`.
  If it is the internal resolver, `dig @dns_ip` would test the internal view
  independently of local VPN/split-DNS config. Its role is unconfirmed; revisit
  once known.
- **`status --include dns`** aggregation (see "Aggregation").
