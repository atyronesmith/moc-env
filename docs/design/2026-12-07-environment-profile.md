# Environment profile: one authored file per hub

Status: Draft, proposed 2026-12-07.

Related:

- [ops-docs PR #61: Separate hub configuration from oac-apps](https://github.com/CCI-MOC/ops-docs/pull/61)
- OAC production bring-up reconstruction — moved to the `fcto-work` knowledge base
  (`topics/open-accelerator/artifacts/2026-12-06-oac-prod-bringup-reconstruction.md`)
- [Hub cluster terminology](../hub-cluster-terminology.md)
- [Current oac-prod InfraCluster export](../../desired-state/infra-clusters/oac-prod-infra.yaml)
- [Current oac-prod WorkloadCluster export](../../desired-state/workload-clusters/oac-prod-workload0.yaml)

## Summary

This document proposes **Option A**: one human-authored
`environment.yaml` in each hub configuration repository. The file describes
the hub and its hosted workload clusters in environment terms: domains,
networks, addresses, hosts, node pools, versions, feature selection, and chart
deltas. `moc-env` compiles that file into the inputs that Helm, Kustomize,
Argo CD, and `oac-infra` already consume.

Option A deliberately does not render Kubernetes manifests, replace Helm,
replace Kustomize, or replace Argo CD ApplicationSets. It adds the
environment-level source and lock that those tools do not provide.

The input is a new `EnvironmentProfile` kind. The existing `Environment`,
`InfraCluster`, and `WorkloadCluster` documents keep their current schema.
They remain the observation and comparison format; the profile does not
replace them. `moc-env compile` produces deployment inputs, not a new
observation document.

The design assumes the repository split in ops-docs PR #61: one
`hub-config-<name>` repository for a hub and its hosted clusters. It does not
modify that ADR. It fills the authoring gap above the layout the ADR proposes.

## The problem

The current `export-infra` command is useful, but it is an observation, not a
source of truth. It emits provenance-bearing values from `CCI-MOC/oac-infra`,
including a flattened inventory, a boot-image URL, and six hub variables. It
does not contain the chart configuration, the hosted-cluster definition, the
network and cloud inputs, or the runtime steps needed to reproduce the
environment. The command documentation calls the result a draft observation,
not a deployment claim.

That creates three practical problems.

1. Editing the exported draft loses the edits on the next export.
2. The configuration needed for one environment lives in several repositories,
   and Git tags are per repository. There is no atomic environment label.
3. The chart catalog has 881 leaf defaults across 58 chart value files. Asking
   an operator to restate them is not a design; it is a copy of the catalog.

Ops-docs PR #61 solves the first half of the repository problem for
`oac-apps`: it separates chart code from hub configuration, gives each hub and
its hosted clusters one `hub-config-<name>` repository, and pins one
`oac-apps` release that covers both the charts and the ApplicationSet
templates. It does not make the environment fully atomic by itself. The
`oac-infra` hardware and install inputs, and the DNS, AWS, Keycloak, and Pure
inputs, still live elsewhere. The ADR's open question 8 already asks whether
the hub repository should record the `oac-infra` commit.

Option A addresses that gap with a small environment source and a lock file,
without asking any of the downstream tools to change their job.

## Decision

Adopt Option A: one `environment.yaml` per hub configuration repository,
compiled into the native Helm, Kustomize, Argo CD, and `oac-infra` inputs, with
external revisions pinned in `moc-env.lock`.

## Goals

- Describe a hub and all of its workload clusters in one readable file.
- Make the common case short by deriving names and supplying defaults.
- Allow any chart value to be set, without inventing a parallel chart schema.
- Generate the existing `values/`, `hosted-clusters/`, ApplicationSet, and
  `oac-infra` inputs from that file, and validate the Kustomize overlays.
- Pin the catalog and every external input so one environment tag names a
  complete, reproducible revision pair.
- Keep manual customizations in input layers where regeneration preserves
  them by construction.
- Validate cross-cutting facts that no single chart can validate, such as
  address uniqueness, node-pool counts, and domain consistency.

## Non-goals

- Rendering Kubernetes manifests inside `moc-env`.
- Replacing Helm value merging, Kustomize patches, or Argo CD ApplicationSets.
- Managing secret material. The file may reference a secret, never contain its
  value.
- Provisioning hardware, switches, DNS, AWS, Keycloak, or storage.
- Migrating existing OAC hubs. Ops-docs PR #61 explicitly leaves them for
  decommissioning and targets new hubs.
- Making generated output hand-editable.

## Keep it simple

The design is governed by these rules. If a proposed feature breaks one of
them, it needs a separate decision.

1. **One authored file per environment.** Larger chart blocks may live in
   referenced value files, but the environment has one entry point.
2. **Author deltas, not defaults.** Chart defaults stay in the pinned catalog.
3. **Derive what is predictable.** Names, Ansible groups, labels, and common
   BMC settings do not need to be written twice.
4. **Chart values are Helm values.** Pass them through with Helm's merge
   semantics. Do not translate them into a new schema.
5. **Use the existing renderers.** Helm renders charts, Kustomize patches
   resources in its own source, Argo CD selects and syncs applications.
6. **Inputs are preserved; outputs are disposable.** Never put a setting that
   must survive regeneration in generated output.
7. **References, not locations.** The environment file does not contain Git
   repository URLs or provenance blocks. Those live in the lock and tool
   configuration.
8. **Strict input, tolerant output.** Reject unknown input fields, but allow
   arbitrary chart values.

## Relationship to ops-docs PR #61

The ADR text is
`adrs/2026-11-18-oac-apps-hub-repositories/README.md` in
[PR #61](https://github.com/CCI-MOC/ops-docs/pull/61).

The ADR proposes this layout for a hub repository:

```text
hub-config-<name>/
  bootstrap/applicationsets.yaml   # pins the oac-apps release
  values/<hub>/                    # shared, local-cluster, and workload layers
  hosted-clusters/<hub>/           # hosted-cluster and per-cluster values
  apps/<hub>/                      # hub-specific drop-in Applications
  kustomize/                       # hub-specific Kustomize overlay
```

Option A adds three things at the repository root:

```text
environment.yaml                   # the authored source
moc-env.lock                       # exact external revisions
config/                            # authored value files referenced by the profile
```

and, when needed, a `facts/` directory for discovered hardware facts:

```text
facts/hardware.yaml                # reviewed output of discovery
```

The rest of the layout remains the ADR's layout. `moc-env compile` writes
`values/` and `hosted-clusters/` from `environment.yaml`. Authored `apps/`
drop-ins and Kustomize overlays are left alone. Argo CD continues to read the
generated files through the `$config` ref described by the ADR.

Reviewers read `environment.yaml` and `config/`. The generated `values/` tree
keeps the paths the ADR and Argo CD already expect, so the review surface
changes without changing the deployment paths.

The ADR's `bootstrap/applicationsets.yaml` becomes the revision pair file. It
pins the `oac-apps` release that covers charts and templates, and the
environment revision that covers values, hosted-cluster directories, and
drop-ins. `moc-env.lock` records the same pair and adds the revisions the ADR
does not cover, including `oac-infra`, `moc-dns`, `moc-aws`, `moc-keycloak`,
and `everpure-moc`.

The ADR says existing OAC hubs are not migrated. That is compatible with this
design. Option A should be proven on the next new hub, not retrofitted onto
`oac-prod-infra` while it is scheduled for replacement.

## The input

### Example

The following is a trimmed `environment.yaml` for `oac-prod`. Repetitive host
entries and chart blocks are elided; the full set is generated by
`moc-env import` during migration.

The full example will be maintained as
`tests/fixtures/environment-profile-oac-prod.yaml`. The schema test asserts 16
hosts total: 3 `control`, 3 `compute-temp`, 3 `compute`, 5 `gpu`, and 2
`gpu-a100` with one marked `spare`, and that `compute-temp` is nested under
`hub.hosts`.

```yaml
apiVersion: moc-env/v1alpha1
kind: EnvironmentProfile
metadata:
  name: oac-prod
spec:
  issue: 322
  defaults:
    bmc:
      type: idrac
      user: root
      password: ref:bmcPassword
  management:
    method: bmc
    host:
      python: /usr/bin/python3
    cloud:
      account: "574733721584"
      region: us-east-1
    charts:
      cert-manager:
        aws: { region: us-east-1 }
        letsencrypt:
          email: contact@massopen.cloud
          cluster_issuers: { enabled: true }

  network:
    machine: 10.20.8.0/23
    cluster: 10.128.0.0/14
    service: 172.30.0.0/16
    gateway: 10.20.8.1
    dns: 8.8.8.8
    ntp: us.pool.ntp.org
    fips: false

  domains:
    base: oac.ocp.massopen.cloud
    hub: infra
    hosted:
      external: hcp.oac.massopen.cloud
      internal: hcp-int.oac.massopen.cloud

  refs:
    bmcPassword: env:BMC_PASSWORD
    pullSecret: secret:openshift/pull-secret
    sshPublicKey: file:credentials/oac-prod-infra-key.pub
    hcpZone: Z10405843KIKQ904M78I0
    hcpIntZone: Z02751472EG4OJ4TEAZ5J

  hub:
    profile: production-hub
    release: { channel: stable-4.22, version: 4.22.14 }
    api: { internal: 10.20.9.11 }
    ingress: { internal: 10.20.9.12, hcp: 10.20.9.10 }
    bootImage: http://10.2.0.82/boot/oac-prod-infra-agent.x86_64.iso
    hosts:
      control:
        - name: oac-prod-infra-control-0
          controlPlaneIndex: 1
          bmc: 10.2.13.171
          asset: MOC-R4PAC10U33-S1A
          ip: 10.20.8.22
        - name: oac-prod-infra-control-1
          controlPlaneIndex: 2
          bmc: 10.2.13.186
          asset: MOC-R4PAC10U35-S3B
          ip: 10.20.8.20
        - name: oac-prod-infra-control-2
          controlPlaneIndex: 3
          bmc: 10.2.13.197
          asset: MOC-R4PAC10U37-S3C
          ip: 10.20.8.21
      compute-temp:
        - { name: oac-prod-infra-compute-temp-0, bmc: 10.2.13.62,  asset: MOC-R4PAC10U11-S3, ip: 10.20.8.52 }
        - { name: oac-prod-infra-compute-temp-1, bmc: 10.2.13.52,  asset: MOC-R4PAC10U09-S3, ip: 10.20.8.53 }
        - { name: oac-prod-infra-compute-temp-2, bmc: 10.2.13.101, asset: MOC-R4PAC10U19-S1, ip: 10.20.8.51 }
    chartFiles:
      openshift-gitops: config/hub/openshift-gitops.yaml
      acm: config/hub/acm.yaml
      portworx: config/hub/portworx.yaml
      object-storage-proxy: config/hub/object-storage-proxy.yaml
    charts:
      metallb:
        addressPools:
          - name: default
            addresses: [10.20.9.200-10.20.9.250]
      lvmcluster:
        volumegroup:
          devices:
            - /dev/disk/by-id/scsi-SHGST_HUSMR3216ASS200_75V2HGYX
            - /dev/disk/by-id/scsi-SSAMSUNG_MZILT1T6HAJQ0D3_S40ENX0M806451
            - /dev/disk/by-id/scsi-SSAMSUNG_MZILS1T6HEJH0D3_S3FXNX0K301212

  workloads:
    - name: workload0
      profile: hosted-baseline
      release:
        channel: stable-4.22
        image: quay.io/openshift-release-dev/ocp-release:4.22.14-multi
      api:
        internal: 10.20.9.13
        external: 129.10.5.104
      ingress:
        external: 129.10.5.104
        pool: 10.20.13.10/32
      bootImage: http://10.2.0.82/boot/prod-workload0-agent-discovery.iso
      features: [portworx, metallb, gpu, virtualization]
      labels:
        massopen.cloud/feature-user-workloads: "true"
      nodePools:
        - name: compute
          replicas: 3
          machine: fc830
          hosts:
            - { name: oac-prod-workload0-compute-0, bmc: 10.2.13.152, asset: MOC-R4PAC10U29-S3 }
            - { name: oac-prod-workload0-compute-1, bmc: 10.2.13.142, asset: MOC-R4PAC10U27-S3 }
            - { name: oac-prod-workload0-compute-2, bmc: 10.2.13.132, asset: MOC-R4PAC10U25-S3 }
        - name: gpu
          replicas: 5
          machine: lenovo-sd665nv3-h100
          hosts: [...]  # full entries include name
        - name: gpu-a100
          replicas: 1
          machine: lenovo-sd650nv2-a100
          hosts:
            - { name: oac-prod-workload0-gpu-a100-0, asset: MOC-R8PAC23U31, bmc: 10.2.18.131, management: openstack, bmcType: lenovo }
            - { name: oac-prod-workload0-gpu-a100-1, asset: MOC-R8PAC23U26, bmc: 10.2.18.126, management: openstack, bmcType: lenovo, spare: true }
      chartFiles:
        user-projects: config/workloads/oac-prod-workload0/user-projects.yaml
        portworx: config/workloads/oac-prod-workload0/portworx.yaml
        object-storage-proxy: config/workloads/oac-prod-workload0/object-storage-proxy.yaml
      charts:
        rhoai:
          enabledHardwareProfiles: [nvidia-h100-gpu, nvidia-a100-gpu]
        metallb:
          addressPools:
            - name: default
              addresses: [10.20.13.200-10.20.13.250]
```

Discovered hardware facts live beside the environment file, keyed by asset:

```yaml
# facts/hardware.yaml
MOC-R4PAC10U33-S1A:
  mac: a8:99:69:8a:97:41
  installDisk: BTHC714605C8200QGN
  etcdWwn: "0x55cd2e414db91ad7"
MOC-R4PAC10U35-S3B:
  mac: a8:99:69:89:67:5d
  installDisk: 184S101MTCRT
  etcdWwn: "0x500080d910edcf14"
```

`environment.yaml` holds topology and identity: role, BMC address, asset, and
IP. `facts/hardware.yaml` holds the values discovery supplies: MAC address,
install-disk serial, and etcd WWN. Keeping them separate means a corrected
fact survives regeneration and a topology change does not require re-running
discovery.

### What the file means

`metadata.name` is the environment name. The default hub name is
`<name>-infra`; `spec.hub.name` may override it, but validation rejects a name
that does not follow the environment convention.

`spec.issue` records the request issue. It is optional for an environment that
is not driven by an issue.

`defaults` is merged first. It supplies values that would otherwise repeat on
every host or chart. `defaults.charts` and `defaults.chartFiles` are the
shared Helm values layer: they must be safe for the hub and every workload
that selects the chart. `defaults.cloud` supplies the account and region used
to build IAM role ARNs for charts such as cert-manager and external-secrets.

`hub.charts` and `hub.chartFiles` are hub-only. `workloads[].charts` and
`workloads[].chartFiles` are workload-specific. The compiler maps those three
authored layers to three distinct generated paths; it never merges hub-only
values into the shared path.

`hub.profile` and `workloads[].profile` name chart and default sets in the
catalog: `production-hub` supplies the fixed hub chart set, and
`hosted-baseline` supplies the charts every workload gets. A profile is the
smallest way to make the chart set complete. It lives in the pinned catalog,
not in the environment file, so changing the profile definition is a catalog
release rather than a per-environment edit.

V1 profiles are fixed, validated chart sets, not arbitrary chart lists.
`production-hub` must match the `hub-components` list exactly, and
`hosted-baseline` must match the `all-managed-clusters` list exactly. A
workload profile contains only baseline charts: the charts that every
workload gets and that no feature bundle selects. It never contains a bundle.
A workload's chart set is computed, not authored twice: the charts of its
baseline profile, plus the charts of the bundle for each entry in `features`.
The compiler derives the chart set, the placement labels, and the
per-cluster value-file paths from that computed set. A profile that does not
match its generator is rejected; supporting a different membership requires a
catalog template change.

`network` and `domains` are the facts every cluster shares. The hub domain is
`<domains.hub>.<domains.base>`. Hosted clusters use `domains.hosted.external`
and `domains.hosted.internal` for their control-plane endpoints.

`refs` entries are typed, and each type is valid only in consumers that can
represent it:

| Form | Allowed consumer | Resolution |
|---|---|---|
| literal string | normal chart values, domains, zone IDs, ARNs | substituted at compile time |
| `env:NAME` | `oac-infra` inventory and group variables only, such as `bmcPassword` | emitted as the native Jinja environment lookup at install time; never resolved by `moc-env compile` |
| `secret:path` | fields whose chart schema expects a secret reference, such as `externalSecret.remoteKey` or a credentials name; not arbitrary Helm scalars | emitted as the path/reference the consumer expects; never resolved |
| `file:path` | fields that accept file content, such as an SSH public key or CA bundle | read at compile time, confined to the repository; content is inlined and its hash is recorded |

Fields consume an entry with `ref:name`. Literal entries are substituted before
writing Helm values. `env:` is install-only; it is never read into a chart
value at compile time. `secret:` is accepted only in reference fields; Helm has
no universal secret-reference representation for an arbitrary scalar. If a
chart needs a secret value rather than a reference, use External Secrets; the
environment file cannot inject secret material.

`file:` paths are relative to the repository root. Absolute paths, `..`
traversal, and symlinks that resolve outside the repository are rejected. The
resolved content hash is part of `source.files` in the lock.

```yaml
# within spec:
refs:
  hcpZone: Z10405843KIKQ904M78I0
  bmcPassword: env:BMC_PASSWORD

hub:
  charts:
    external-dns-operator:
      externaldns:
        - name: aws-route53
          zones: [ref:hcpZone]
```

`hub.hosts` is grouped by role, not by Ansible group name. The compiler derives
the host name, Ansible group, and inherited host variables:

| Derived value | Rule |
|---|---|
| Host name | required `name`; never derived from list position |
| Ansible group | `<environment>_<cluster-short>_<role>`, with `-` in the role replaced by `_` |
| `node_name` | Lowercase `asset` |
| BMC type, user, password | `defaults.bmc`, unless overridden |
| Python interpreter | `defaults.host.python` |
| Boot image | `hub.bootImage` or the workload's `bootImage` |

`name` is a stable hardware identity, not an ordinal. Removing `compute-0`
must not rename `compute-1` or give its Ansible name to another machine. The
role key controls only the Ansible group. `moc-env import` preserves the names
in the current inventory; a host rename is a replacement, not a reorder.

The current oac-prod worker role is `compute-temp`, which maps to the existing
`oac_prod_infra_compute_temp` group and the explicit
`oac-prod-infra-compute-temp-*` host names in the example.

`workloads[].name: workload0` derives `oac-prod-workload0` from the environment
name. The full name is accepted when a cluster does not follow the convention.

`features` selects bundles, not charts. A bundle is the unit the existing
ApplicationSets can actually place. In v1 the supported bundles are the
existing placements:

| Bundle | Charts selected together |
|---|---|
| `gpu` | `jobset-operator`, `kueue-operator`, `nfd-operator`, `nvidia-gpu-operator`, `nvidia-maintenance-operator`, `nvidia-network-operator`, `serverless-operator`, `servicemesh-operator`, `rhoai` |
| `compliance-gpu` | `nfd-operator`, `nvidia-gpu-operator` |
| `portworx` | `nmstate`, `portworx`, `object-storage-proxy` |
| `metallb` | `metallb`, plus the `hosted-ingress` ApplicationSet |
| `virtualization` | `openshift-virtualization` |

The ApplicationSet generates an Application for every bundle entry. A chart
disabled by its values still has an Application name; selection and rendering
are different questions.

`features` emits the placement labels the ApplicationSets consume:

```yaml
clusterLabels:
  massopen.cloud/feature-portworx: "true"
  massopen.cloud/feature-metallb: "true"
  massopen.cloud/feature-gpu: "true"
  massopen.cloud/feature-virtualization: "true"
```

A bundle is atomic in v1. `features: [gpu]` selects the whole GPU list,
including `rhoai`; `gpu-clusters.yaml` has no placement input that can keep
`nvidia-gpu-operator` and drop `rhoai` on one cluster. There is no per-chart
`include` or `exclude`. A request for that combination is rejected with an
error naming the `gpu` bundle as atomic.

GPU placement comes from exactly one of two paths. On a hub without the
compliance marker, GPUs come from the `gpu` feature. On a compliant hub, the
`gpu` feature is rejected at validation and GPUs come from
`compliance-gpu-clusters`, requested with the feature `compliance-gpu`.
`compliance-gpu` selects only `nfd-operator` and `nvidia-gpu-operator`, emits
no placement label, and makes compile write
`values/<hub>/<cluster>/nvidia-gpu-operator.yaml`, which is what
`compliance-gpu-clusters` selects on. `compliance-gpu` never emits
`massopen.cloud/feature-gpu`, and the compiler never substitutes one GPU
feature for the other. `compliance-gpu` is rejected on a hub without the
compliance marker, and a workload that lists both `gpu` and
`compliance-gpu` is rejected. Both ApplicationSets would otherwise generate
the same Application names.

`charts` supplies values, not selection. A chart with no entry receives its
bundle or profile defaults. A value for a chart that is not in a selected
bundle is an error. To change selection, add or remove a bundle in `features`.

Labels that do not select a chart, such as `feature-user-workloads`, belong
under `labels`, not `features`.

Only the exact placement-selector keys that the compiler emits from `features`
are reserved. Authored `labels` cannot set those keys. Other
`massopen.cloud/feature-*` keys, including `feature-user-workloads`, are
allowed under authored `labels`. This prevents a second, unreviewed selection
mechanism.

Per-chart selection remains an upstream prerequisite. It requires changing the
ApplicationSet templates to split a bundle or add a supported per-chart
toggle. That is a catalog release and a schema change, not a per-environment
override, and it is still an open question in ops-docs PR #61.

`chartFiles` is a sibling of `charts`, not a key inside a Helm values map. It
is the only file-reference mechanism, so a chart can still use any value key,
including one named `from`. `defaults.chartFiles` is shared, `hub.chartFiles`
is hub-only, and `workloads[].chartFiles` is workload-specific.

`nodePools[].machine` is shorthand for the full agent label selector:

```yaml
agentLabelSelector:
  massopen.cloud/cluster: oac-prod-workload0
  openstack/resource-class: fc830
```

The full selector remains available when a pool needs labels beyond that
convention.

`nodePools[].replicas` is desired scale, not inventory size. It must equal the
number of assigned hosts in the pool. A host marked `spare: true` is inventory
capacity and does not count toward replicas; it is not labeled or booted as an
agent until it is promoted. The production A100 pool is one replica over two
inventoried hosts, with one marked spare.

`management.method` is independent of the BMC model. `method: bmc` requires a
BMC address, user, and password reference. `method: openstack` uses the ESI
management endpoint and does not imply an iDRAC or Lenovo BMC; `bmcType`
remains the hardware model.

Exactly three control hosts are required, with unique `controlPlaneIndex`
values 1, 2, and 3. The installer maps those to the `master1_*`, `master2_*`,
and `master3_*` variables consumed by `agent-config.j2`.

### Chart values

Chart values are Helm values. There is no second schema to learn.

```yaml
charts:
  metallb:
    addressPools:
      - name: default
        addresses: [10.20.9.200-10.20.9.250]
```

A large block may be replaced by a file reference:

```yaml
chartFiles:
  object-storage-proxy: config/hub/object-storage-proxy.yaml
```

The referenced file is a normal Helm values file. `chartFiles` is resolved
relative to the environment repository root. If both a `chartFiles` entry and
inline `charts` values are present, the file is loaded first and the inline
values override it.

The merge order is Helm's merge order:

1. chart defaults from the pinned `oac-apps` release
2. `defaults.charts.<chart>`
3. the chart's `chartFiles` entry, if any
4. the chart's inline values

Maps are deep-merged. Lists are replaced. The design does not invent different
merge semantics.

In Argo CD's default multi-source model, each source is rendered independently
and the outputs are combined. A Kustomize source cannot patch resources
produced by a Helm source. Chart-generated fields must come from Helm values.
If the chart exposes no value, change the chart or adopt a custom Argo CD
config management plugin that post-processes Helm output; that is a separate
decision. A Kustomize source that renders the chart itself with `--enable-helm`
is another option, but it changes the production render path. The Kustomize
overlay is only for resources it owns.

The generated `values/` tree contains deltas, not a copy of the catalog
defaults. Helm performs the merge at render time. A complete effective-values
snapshot is optional render output for audit, not a committed source file.

### Where larger settings live

The top-level file stays readable because it holds only small blocks. A block
moves to `config/` when it is longer than roughly 20 lines, or when it changes
for a different reason than the rest of the environment.

```text
config/
  compliance/
    hub.yaml
    hosted-clusters/<component>.yaml
    workloads/<workload>.yaml
  shared/
    cert-manager.yaml
  hub/
    openshift-gitops.yaml
    portworx.yaml
    object-storage-proxy.yaml
  workloads/
    oac-prod-workload0/
      user-projects.yaml
      portworx.yaml
      object-storage-proxy.yaml
```

`config/shared/` is the shared layer, `config/hub/` is hub-only, and
`config/workloads/<workload>/` is workload-specific. This split is a review
convenience, not a second source of truth. The environment file references the
files; it does not copy them.

A shared large block is referenced from `defaults.chartFiles`:

```yaml
defaults:
  chartFiles:
    cert-manager: config/shared/cert-manager.yaml
```

## Repository layout

```text
hub-config-oac-prod-infra/
  environment.yaml
  moc-env.lock
  facts/
    hardware.yaml
  config/                          # authored value files referenced by the profile
    compliance/
    shared/
    hub/
    workloads/
  values/                          # generated path contract
    <hub>/
      <chart>.yaml                 # shared: hub and managed clusters
      hosted-clusters/
        <component>.yaml           # compliance overrides
      local-cluster/
        <chart>.yaml               # hub-only
      <workload>/
        <chart>.yaml               # workload-only
  generated/
    oac-infra/
      hub-images/group_vars/<hub>/vars.yml
      hub-images/inventory.yml
      infra/inventory/00hosts.yaml
      infra/inventory/hub-only.yaml
  bootstrap/
    applicationsets.yaml
  hosted-clusters/
    oac-prod-infra/
      compliance.yaml              # generated only when compliance is enabled
      <workload>/
        compliance.yaml            # optional generated override
  apps/                            # authored drop-in Applications
    oac-prod-infra/
  kustomize/
    pure-cosi/
      overlays/
        oac-prod-infra/
        oac-prod-workload0/
```

`bootstrap/`, `hosted-clusters/`, `apps/`, and `kustomize/` keep the paths
from ops-docs PR #61. `environment.yaml`, `moc-env.lock`, `config/`, and
`facts/` are the new inputs.

`facts/hardware.yaml` holds discovered values that are reviewed and owned:
MAC addresses, disk serials, etcd WWNs, and BMC inventory identifiers. It is
an input, not generated output. Discovery may update a candidate file, but a
human reviews and commits the result. This keeps a later discovery run from
silently replacing a corrected fact.

## Compilation

```text
environment.yaml ─┐
config/ ──────────┼─> moc-env compile ─> values/, hosted-clusters/,
facts/ ───────────┤                       oac-infra inputs,
moc-env.lock ─────┘                       bootstrap/applicationsets.yaml
```

`moc-env compile` produces ordinary artifacts. This is the authoritative
mapping from authored field to generated path to consumer:

| Authored field | Generated path | Consumer | Scope |
|---|---|---|---|
| pinned catalog profile defaults | chart `values.yaml` and profile overlay; no environment path | Helm for every consumer | bundle |
| `defaults.charts.<chart>` / `defaults.chartFiles.<chart>` | `values/<hub>/<chart>.yaml` | `hub-components` and managed-cluster ApplicationSets | shared: hub and workloads |
| `hub.charts.<chart>` / `hub.chartFiles.<chart>` | `values/<hub>/local-cluster/<chart>.yaml` | `hub-components` only | hub only |
| `workloads[].charts.<chart>` / `.chartFiles` | `values/<hub>/<workload>/<chart>.yaml` | that workload's managed-cluster ApplicationSets | one workload |
| compiler-derived shared values | `values/<hub>/<chart>.yaml` | `hub-components` and managed-cluster ApplicationSets | shared: hub and workloads |
| compiler-derived hub values | `values/<hub>/local-cluster/<chart>.yaml` | `hub-components` | hub only |
| compiler-derived workload values | `values/<hub>/<workload>/<chart>.yaml` | that workload | one workload |
| `hosted-clusters` definition | `hosted-clusters/<hub>/values.yaml`, `hosted-clusters/<hub>/<workload>/values.yaml` | hosted-cluster ApplicationSet | cluster definition |
| `config/compliance/hub.yaml` | `hosted-clusters/<hub>/compliance.yaml` | compliance ApplicationSets marker | hub compliance enabled |
| `config/compliance/hosted-clusters/<component>.yaml` | `values/<hub>/hosted-clusters/<component>.yaml` | `compliance-clusters` | hub compliance override |
| `config/compliance/workloads/<workload>.yaml` | `hosted-clusters/<hub>/<workload>/compliance.yaml` | `hosted-cluster-compliance` | workload compliance override |
| Kustomize overlay | `kustomize/...` | separate Kustomize source | overlay-owned resources |
| `oac-infra` install inputs | `generated/oac-infra/hub-images/group_vars/<hub>/vars.yml`, `generated/oac-infra/hub-images/inventory.yml`, `generated/oac-infra/infra/inventory/00hosts.yaml`, `generated/oac-infra/infra/inventory/hub-only.yaml` | `hub-images/build.sh`, `infra/boot-image.yaml` | hub build and install |
| `bootstrap/applicationsets.yaml` | revision-pair file | Argo CD bootstrap | deployment pin |

The Helm value precedence for one chart is:

1. chart defaults and profile overlay from the pinned `oac-apps` release
2. shared `values/<hub>/<chart>.yaml`
3. hub-only `values/<hub>/local-cluster/<chart>.yaml`, or workload-only
   `values/<hub>/<workload>/<chart>.yaml`

Compiler-derived values are written into the same shared, hub, or workload
files, but their keys are reserved. Authored `charts` and `chartFiles` entries
must not set a reserved key; the compiler fails with a diagnostic naming both
the key and the authored source. There is no implicit override order.

The first implementation reserves these keys:

| Consumer | Reserved keys |
|---|---|
| workload HostedCluster chart | `clusterName`, `managementCluster`, `baseDomain`, `hcpInternalDomain`, `hcpExternalDomain`, `platform.type`, `clusterLabels`, and each `nodePools[].agentLabelSelector` |
| hub installer group variables | `master1_*`, `master2_*`, `master3_*`, `workers`, `machine_network`, `cluster_network`, `svc_network`, `gateway_ip`, `dns_ip`, `rendezvous_ip`, `api_ip`, `ingress_ip`, and `fips_enabled` |

To change a reserved value, change the environment field it comes from, such
as `workloads[].name`, `workloads[].release`, a host, a node pool, or
`features`; do not write the derived chart key directly.

There is no Kustomize step in this merge. Kustomize is a separate Argo CD
source for resources it owns.

`defaults.charts` and `defaults.chartFiles` are the only layers visible to both
the hub and workloads. `hub.charts` and `hub.chartFiles` never reach a workload
path, and `workloads[].charts` and `workloads[].chartFiles` never reach another
workload. The compiler derives the path from the authored field, not from the
value key.

The managed-cluster templates currently use
`ignoreMissingValueFiles: true`. That is safe only if every expected file
exists. `moc-env compile` therefore writes an empty `{}` file for each selected
chart and layer with no values, and `compile --check` compares the exact path
set. The production catalog release must also set
`ignoreMissingValueFiles: false` for these ApplicationSets, so a wrong path
fails instead of silently falling back to chart defaults.

### Generated ownership and workload removal

The compiler owns these paths and may prune them:

- `values/**`
- `hosted-clusters/<hub>/compliance.yaml`
- `hosted-clusters/<hub>/values.yaml`
- `hosted-clusters/<hub>/<workload>/`
- `hosted-clusters/<hub>/<workload>/compliance.yaml`
- `generated/oac-infra/**`
- `bootstrap/applicationsets.yaml`

Authored paths are never pruned: `environment.yaml`, `config/**`, `facts/**`,
`apps/**`, `kustomize/**`, and `moc-env.lock`.

Compliance inputs are authored under `config/compliance/` and generated into
the paths the compliance ApplicationSets read:

| Authored source | Generated destination | Reader | When absent |
|---|---|---|---|
| `config/compliance/hub.yaml` | `hosted-clusters/<hub>/compliance.yaml` | `compliance-clusters`, `compliance-gpu-clusters`, `hosted-cluster-compliance` marker | compliance disabled; no compliance Applications |
| `config/compliance/hosted-clusters/<component>.yaml` | `values/<hub>/hosted-clusters/<component>.yaml` | `compliance-clusters` hub override | no override; the path is omitted from the rendered source |
| `config/compliance/workloads/<workload>.yaml` | `hosted-clusters/<hub>/<workload>/compliance.yaml` | `hosted-cluster-compliance` cluster override | no override; the path is omitted from the rendered source |

`compliance-gpu-clusters` reads the same `hosted-clusters/<hub>/compliance.yaml`
marker and selects a cluster when
`values/<hub>/<cluster>/nvidia-gpu-operator.yaml` exists; it deploys
`nfd-operator` and `nvidia-gpu-operator`.

A cluster is selected by this set only through the `compliance-gpu` feature,
never together with the `gpu` feature.

Regeneration preserves authored compliance overrides and prunes only their
generated copies when the source is removed. The compiler omits a nonexistent
optional override path from the rendered source, and every path that is listed
must exist, so `ignoreMissingValueFiles` is `false` for the compliance
ApplicationSets too. The hub marker must be absent, not empty, to mean “not
compliant.”

On an existing cluster, removing the marker stops generating compliance
Applications, but both `compliance-clusters` and `compliance-gpu-clusters` set
`preserveResourcesOnDeletion: true`, so already-deployed compliance resources
stay on the cluster; removing them is a separate deliberate step.

`moc-env compile` computes the exact expected path set and removes stale files
only under owned roots. It is idempotent: a second compile, or a compile from
a fresh checkout with no stale files, succeeds. `compile --check` rejects
unexpected files under owned roots but does not require stale paths to exist.
A stale `hosted-clusters/<hub>/<workload>/` directory is dangerous because the
hosted-cluster git generator discovers workloads by directory; it would keep
the removed workload selected, so compile prunes it when present.

Removing a workload is an explicit operation:

1. Remove the workload from `spec.workloads`.
2. Add a matching entry under `spec.removals.workloads`:

   ```yaml
   removals:
     workloads:
       - name: oac-prod-workload0
         reason: decommissioned
   ```

3. Run `moc-env compile`, which deletes the owned workload directories if they
   exist. A fresh checkout with no stale directories also compiles cleanly.
4. Run the promotion gate. It compares the candidate with the exact pair
   currently promoted and requires a matching removal entry and approval for
   every workload that disappears. Promote the pair only after it passes.
5. The hosted-cluster generator no longer discovers the directory, and Argo
   prunes the Application and HostedCluster. That deprovisions the workload.

A removal entry records intent; it is not the approval. Production removal
requires a promotion pull request approved by the hub owner and the
compliance/change-control reviewer, with a backup and retention check recorded
in the PR. Git revert restores configuration, not deleted infrastructure or
data.

### Installer input contract

`oac-infra` does not read the environment repository. It reads files relative
to its own checkout:

| Stage | Path `oac-infra` reads | Generated destination |
|---|---|---|
| image build | `<oac-infra>/hub-images/group_vars/<hub>/vars.yml` | `generated/oac-infra/hub-images/group_vars/<hub>/vars.yml` |
| image build | `<oac-infra>/hub-images/inventory.yml` | `generated/oac-infra/hub-images/inventory.yml` |
| install reference | `<oac-infra>/infra/inventory/00hosts.yaml` | `generated/oac-infra/infra/inventory/00hosts.yaml` |
| install power/boot | `<oac-infra>/infra/inventory/hub-only.yaml` | `generated/oac-infra/infra/inventory/hub-only.yaml` |

The compiler maps control hosts to the existing `master1_*`, `master2_*`, and
`master3_*` variables and non-control hosts to the `workers` list, preserving
the explicit host names and the asset-keyed facts.

The install wrapper must not pass the full `00hosts.yaml` to
`infra/boot-image.yaml`: that playbook targets `all`, powers hosts off, and
mounts boot media. It uses `hub-only.yaml` and, before any power action,
asserts that `ansible_play_hosts` equals the exact intended hub host set. A
workload host in the target set aborts the run.

`hub-images/build.sh` changes into `hub-images/`, checks
`group_vars/$cluster/vars.yml`, and mounts the repository checkout into the
builder. Checking out the pinned SHA is necessary but not sufficient; the
generated files must be present in that checkout before the script runs.

The wrapper creates a clean worktree at the pinned `oac-infra` commit, overlays
the generated files, and invokes the scripts there:

```bash
git -C <oac-infra> worktree add --detach <tmp> <pinned-oac-infra-sha>
rsync -a generated/oac-infra/hub-images/ <tmp>/hub-images/
(cd <tmp>/hub-images && ./build.sh <hub>)
rsync -a generated/oac-infra/infra/ <tmp>/infra/
(cd <tmp>/infra && ansible-playbook -i inventory/hub-only.yaml boot-image.yaml)
```

`moc-env build-hub-iso` and `moc-env install-hub` perform those steps. They do
not write generated files into a shared checkout in place. Test builds must set
both `NO_UPLOAD=1` and `NO_STORE=1`: `NO_UPLOAD` only skips the rsync, while
`NO_STORE` prevents `in-container.sh` from writing
`cluster/<hub>/kubeadmin`. Tests also run with an isolated or read-only secret
store, such as a separate test AWS profile or an IAM policy that denies
`secretsmanager:PutSecretValue` on `cluster/*`, so an omitted flag cannot
overwrite the real credential.

`bootstrap/applicationsets.yaml` is generated from the revision pair in
`moc-env.lock`. It is the deployment pin described by the ADR; the lock is the
audit record of the same pair.

Kustomize overlays and bespoke drop-ins that the profile cannot express are
authored inputs. `moc-env compile` validates their references and leaves them
unchanged, so regeneration cannot overwrite them. They remain separate Argo
sources and do not patch Helm-generated resources.

The compiler does not render manifests. If a review needs the final Kubernetes
objects, `moc-env render` shells out to `helm template` and `kustomize build`.
Those are the same renderers used in production.

`moc-env compile --check` regenerates into a temporary directory and fails if
the committed artifacts differ. CI runs it on every pull request.

The command surface is intentionally small:

| Command | Purpose |
|---|---|
| `moc-env validate` | Strict schema and cross-cutting checks |
| `moc-env compile` | Write the native Helm, Argo CD, and oac-infra inputs; validate Kustomize overlays |
| `moc-env compile --check` | Prove the committed inputs match the source |
| `moc-env lock` | Resolve the catalog revision and external inputs; record the revision pair in `moc-env.lock` |
| `moc-env render` | Render manifests, and optionally effective values, for review or audit |
| `moc-env build-hub-iso` | Build the hub ISO from a pinned `oac-infra` worktree with generated inputs |
| `moc-env install-hub` | Run the install playbook from a pinned worktree with generated inventory |
| `moc-env drift` | Compare deployed state with desired state and report live drift |
| `moc-env import` | Bootstrap the authored source from the current repositories |

## Revisions, promotion, and rollback

Two revisions must be pinned independently:

| Revision | Repository | Supplies |
|---|---|---|
| `catalogRevision` | `CCI-MOC/oac-apps` | charts and ApplicationSet templates |
| `environmentRevision` | `hub-config-<name>` | values, hosted-clusters, apps, Kustomize overlays |

The environment tag, for example `env-v1.2.0`, is a human-readable name for a
known-good pair. It is not a lookup key in `oac-apps`, and it is not the only
pin.

### The revision pair

`bootstrap/applicationsets.yaml` is the promotion input. It pins both
revisions and passes the environment revision to every template:

```yaml
spec:
  sources:
    - repoURL: https://github.com/CCI-MOC/oac-apps.git
      targetRevision: 41f44da8f0d1c4b9a2f3e5d6c7b8a9e0f1d2c3b4
      path: applicationsets
      helm:
        parameters:
          - name: hubName
            value: oac-prod-infra
          - name: configRepoURL
            value: https://github.com/CCI-MOC/hub-config-oac-prod-infra.git
          - name: configRevision
            value: env-v1.2.0
          - name: catalogRevision
            value: 41f44da8f0d1c4b9a2f3e5d6c7b8a9e0f1d2c3b4
    - repoURL: https://github.com/CCI-MOC/hub-config-oac-prod-infra.git
      targetRevision: env-v1.2.0
      ref: config
```

The hand-applied bootstrap Application only points at `bootstrap/` in the
environment repository. It is a pointer to the pair file, not the pin. The pair
file pins both revisions. Production runs the pair from a protected bootstrap
ref; no production child Application follows `main`.

Pinning only the bootstrap Application would not be enough: generated child
Applications and git generators could still follow `main`. The pair file is the
propagation point for both revisions.

### How the environment revision reaches every reader

The pair file passes `configRepoURL` and `configRevision` into the
ApplicationSet templates. Every config reader must use them:

| Reader | Required pin |
|---|---|
| `applicationsets` Application config source | `targetRevision: <environmentRevision>`, `ref: config` |
| ApplicationSet-generated child chart source | `targetRevision: {{ .catalogRevision }}` |
| ApplicationSet-generated child config source | `targetRevision: {{ .configRevision }}`, `ref: config` |
| Git generators over `hosted-clusters/` or `apps/` | `repoURL: {{ .configRepoURL }}`, `revision: {{ .configRevision }}` |
| Kustomize overlay source | environment repository at `<environmentRevision>` |

This includes the `hosted-clusters` and `cluster-apps` git generators; none
may keep a hard-coded `main`.

The pinned catalog release must add `configRevision` and `catalogRevision` to
the templates that build config and chart sources. The existing
`hosted-clusters.yaml` hard-codes `main`; it and every other child template
must use `{{ .catalogRevision }}` for chart sources and
`{{ .configRevision }}` for config sources. That is a one-time template
change, reviewed and tagged with the catalog; hubs only supply the values.
The same release must set `ignoreMissingValueFiles: false` for production
ApplicationSets, because `moc-env compile` now guarantees that every expected
value path exists.

No production template may default `configRevision` to `main`.
`moc-env compile --check` renders the generated Applications and fails if any
child chart source does not use `catalogRevision` or any child config reader
does not use `configRevision`. It also fails if either resolves to `main` or a
different revision. It inspects Applications delivered through authored paths
(`apps/` drop-ins), and fails if a chart source does not resolve to
`catalogRevision`, if environment values do not resolve to `configRevision`, or
if either resolves to `main`. Pinning the parent Application pins the YAML
that contains `main`, not the content the child deploys.
`oac-apps/apps/oac-prod-infra/keycloak-oauth.yaml` is itself an Argo
Application: it sets `targetRevision: main`, takes its chart from
`charts/keycloak-oauth`, and reads its value files from that same single
source. The Keycloak drop-in must be converted to satisfy this check.

### The lock

The lock serves three different claims. Do not use one hash to stand for all
three.

| Claim | What it answers | What must be pinned |
|---|---|---|
| Reviewed Git state | What exactly did reviewers approve? | catalog/environment/external revisions and a hash of every authored input |
| Reproducible generated files | Can `moc-env compile` produce the committed values, ApplicationSets, and installer inputs again? | `moc-env` version/commit, Helm/Kustomize versions, full source file manifest, lock |
| Reproducible installation | Can the installer build and boot the same hub and workload? | `oac-infra` commit, builder image digest, `openshift-install` version, release image digests, ISO digest or build recipe |

The source hash covers every authored file that can affect output, not three
named directories. `source.files` lists each path and SHA-256, including
referenced public keys, CA bundles, extra manifests, Kustomize overlays, and
`apps/`. A file outside the list is not allowed to affect generated output.
`compile --check` fails if a generated output depends on a file that is not in
`source.files`.

```yaml
apiVersion: moc-env/v1alpha1
kind: EnvironmentLock
environment: oac-prod
toolchain:
  moc-env: { version: 0.9.0, commit: 5b6c7d8e... }
  helm: 3.18.5
  kustomize: 5.6.0
source:
  treeSha256: 3f2a...
  files:
    - { path: environment.yaml, sha256: 1a2b... }
    - { path: config/shared/cert-manager.yaml, sha256: 2b3c... }
    - { path: facts/hardware.yaml, sha256: 3c4d... }
    - { path: credentials/oac-prod-infra-key.pub, sha256: 4d5e... }
revisions:
  catalog: { repository: CCI-MOC/oac-apps, ref: 41f44da8... }
  environment: { repository: CCI-MOC/hub-config-oac-prod-infra, ref: env-v1.2.0 }
  oac-infra: 4d3c2b1a...
  moc-dns: 8e7f6d5c...
  moc-aws: 1a2b3c4d...
  moc-keycloak: 5e6f7a8b...
  everpure-moc: 9c8b7a6d...
  documentation: 2b3c4d5e...
install:
  hubIso: { url: http://10.2.0.82/boot/oac-prod-infra-agent.x86_64.iso, sha256: 5e6f... }
  builder: { image: quay.io/example/hub-image-builder@sha256:6f7a..., openshiftInstall: 4.22.14 }
  workloads:
    oac-prod-workload0: { releaseImage: quay.io/openshift-release-dev/ocp-release@sha256:7a8b... }
secretRefs:
  bmcPassword: env:BMC_PASSWORD
  pullSecret: secret:openshift/pull-secret
schema: "1"
```

Tags are inputs, not reproducible identities. Each workload release tag in
`environment.yaml` is resolved to a digest under `install.workloads.<workload>`.
Each rendered HostedCluster must be checked against that digest. A hub ISO URL
is mutable; the lock records its SHA-256, or the build recipe and resulting
image digest. A URL without a digest does not establish reproducibility.

`build.sh` selects a local image tag from `builder/release`. The wrapper must
verify or retag that local image so its digest equals
`install.builder.image` before the build. The upload path is also mutable, so
the URL handed to the BMC must be an overwrite-protected object or a pinned
object version. SHA-256 verification is an upload check only and cannot
substitute for immutability: another upload can replace the object between the
check and the BMC fetch, or before a later reboot fetches it again.

The example `bootImage` URLs and the `hubIso` URL are the current mutable
names. They do not yet satisfy this rule and must be replaced with versioned or
overwrite-protected names before promotion.

`builder/release` currently names 4.22.22, while the example hub requests
4.22.14 with `fips: false`. The installer role selects `openshift-install`
when `fips_enabled` is false and `openshift-install-fips` when it is true, and
the builder image ships only `openshift-install-fips`. `build.sh` and
`in-container.sh` also refuse to run on a non-FIPS host. The digest check
proves which builder image was selected; it does not prove the builder can
build the requested hub. This is an upstream prerequisite in `oac-infra`, the
same way per-chart selection is a catalog prerequisite. Before any build
starts, preflight must verify that the selected installer executable exists in
the build environment, and that its version and release payload match the
hub's requested release. Because the builder is FIPS-only today, a hub with
`fips: false` needs either a builder that also ships `openshift-install` or a
documented non-builder build path. The builder release must also equal the hub
release; the current 4.22.22 versus 4.22.14 mismatch must be resolved before
the example can be built.

Secret material never enters the lock. `secretRefs` records only the names and
paths needed to fetch pull secrets, BMC passwords, SSH keys, kubeconfigs, and
other runtime material.

The catalog reference covers the charts and ApplicationSet templates together,
as PR #61 requires. The environment reference covers the values,
hosted-cluster directories, and drop-ins. Tags must be protected and
immutable.

`oac-infra` is the boot-time input. The lock records the commit used to build
and install the hub, which is the practical answer to the ADR's open question
8. The install workflow must check out that commit before building the ISO;
recording it without using it is only an audit trail. The build and install
wrappers must also create a worktree at that commit and overlay the generated
installer inputs at the paths in the installer input contract. Checking out
the commit alone is not enough because `build.sh` and the install playbook read
files relative to their own checkout.

### Promotion

1. Merge the profile or config change into the environment repository.
2. Resolve the catalog revision, for example `oac-apps@v1.4.0` to its commit
   SHA, and record it with the planned environment tag in `moc-env.lock`.
3. Run `moc-env compile` and commit the lock, generated inputs, and the pair
   file. The pair names the environment tag that will be created next.
4. Create a protected, immutable tag on that commit, for example
   `env-v1.2.0`.
5. Run the promotion gate. It is a required check and must pass before the
   protected bootstrap ref is updated. It compares the candidate with the
   exact pair currently promoted. A workload that disappears requires a
   matching `removals.workloads` entry and removal approval. If the promoted
   pair changes before the update, rerun the gate.
6. Promote the pair to the protected bootstrap ref. The ref must not move
   until the gate passes: once it moves, Argo reconciles and can prune a
   HostedCluster, which deprovisions the workload.
7. Argo reconciles bootstrap, then `applicationsets`, then the child
   Applications. Every config reader resolves `env-v1.2.0`; every chart source
   resolves `catalogRevision`.

### Rollback

Rollback is redeploying a known-good revision pair, not moving a production
tag.

1. Select the previous pair from the promotion history.
2. Revert the promotion commit on the protected bootstrap ref, or apply the
   previous lock and pair file as a new promotion. The environment tag from
   the old pair remains immutable.
3. Let Argo reconcile. Config readers resolve the old environment tag; chart
   sources resolve the old catalog revision.

If a rollback removes a workload, the promotion gate still applies. When pair
B added a workload that pair A does not contain, rolling back to A makes that
workload disappear, but immutable pair A cannot carry a `removals.workloads`
entry. Authorize the removal with a separately approved removal record bound
to the exact B-to-A transition. The record names the from-pair, the to-pair,
and each workload removed. It lives with the promotion pull request, not
inside either pair, and needs the same approvers as a normal removal: the hub
owner and the compliance/change-control reviewer. The gate accepts either a
`removals.workloads` entry in the candidate or this transition-bound record.

Rollback restores desired state. It does not undo an installation or recover
deleted infrastructure. It does not uninstall operators, revert CRD or storage
changes, restore deleted PVCs, un-boot hosts, or recover a deleted cluster.
Git reconciliation can delete resources that the newer pair created, depending
on Argo's prune settings, but that is not data recovery. Destructive changes
need backups, retention, and a separate recovery runbook before promotion.

## Customization without regeneration loss

The old generated-code problem appears when a legitimate setting has nowhere
to live except the generated output. Option A gives every setting an input
home:

| Need | Where it goes |
|---|---|
| Change a chart value | `defaults` for shared, `hub` for hub-only, or `workloads[]` for workload-only |
| Change a value on a chart-generated resource | `charts`/`chartFiles` in the correct shared, hub, or workload layer; if the chart exposes no value, change the chart |
| Add or change a resource the overlay owns | Kustomize `resources`, `patches`, or `extraManifests` |
| Correct a discovered hardware fact | `facts/hardware.yaml` |
| Reference a secret or external identifier | `refs` |
| Emergency live change | Codify it in an input, or let `moc-env drift` report live drift; `compile --check` compares files only |

There are no protected regions and no three-way merge in generated YAML.
Every file written by `moc-env compile` carries a header:

```yaml
# GENERATED by moc-env from the environment profile@<sha256>. Do not edit.
```

`moc-env compile --check` verifies the committed artifacts. `moc-env render`
output carries the same header when written to a file, but it is not committed
by default. If someone edits generated output, the check fails and the change
must move to an input layer. If no input layer can express it, that is a schema
gap to fix, not a merge problem to solve.

## Validation and completeness

Input validation is strict. Unknown fields are errors, not warnings. List
validation includes:

- `metadata.name` does not end in `-infra`, and the derived hub name is
  `<environment>-infra` unless explicitly overridden.
- `domains.hub` and `domains.base` form a valid domain.
- Every host `ip` that is declared is inside `network.machine`.
- Every host has a unique, explicit `name`; names are never derived from list
  position. Reordering or deleting a host must leave every surviving
  host-to-BMC mapping unchanged.
- Every host has a unique `asset` and `bmc`.
- Internal API, ingress, router, and MetalLB addresses are unique across the
  hub and its workloads. External API and ingress may share a public IP when
  NAT separates `:6443` from `:80`/`:443`.
- Every `nodePool.replicas` matches the number of non-spare hosts in the pool;
  spare hosts are allowed and are not counted as replicas.
- Exactly three control hosts have unique `controlPlaneIndex` values 1, 2, and
  3. `management.method` is independent of `bmcType`; BMC fields are required
  only for `method: bmc`.
- Every feature maps to a known bundle.
- GPU placement is exclusive: `gpu` is rejected on a hub with the compliance
  marker, `compliance-gpu` is rejected on a hub without it, and a workload
  that lists both is rejected.
- Every profile's membership matches its generator's chart list, and a
  workload profile that contains a bundle is rejected; authored
  `massopen.cloud/feature-*` labels are rejected only when they use a
  placement-selector key that the compiler emits from `features`. Other
  `massopen.cloud/feature-*` keys are allowed.
- Every chart with values is selected by a bundle or the profile baseline; a
  value for an unselected chart is an error.
- `hub.charts` and `hub.chartFiles` only name charts selected by the hub
  profile; `workloads[].charts` and `.chartFiles` only name charts selected by
  that workload's bundles and profile.
- Authored chart values must not set a compiler-reserved key; the error names
  both the key and the authored source.
- Per-chart `include`/`exclude` is rejected in v1; the error names the atomic
  bundle.
- Promotion validation: every `removals.workloads` entry names a workload
  absent from `spec.workloads` and present in the previously promoted pair. It
  does not require stale files in the current tree. `compile --check` rejects
  unexpected files under compiler-owned roots.
- Every `chartFiles` path exists and parses as a YAML mapping.
- Every `ref:name` resolves to a `spec.refs` entry.
- `env:` references appear only in install consumers such as `oac-infra`
  inventory/group variables; `secret:` references appear only in fields the
  chart documents as secret-reference fields.
- `file:` references resolve inside the repository after symlink resolution;
  absolute paths and `..` escapes are rejected.
- The lock's `source.files` covers every referenced input file and every hash
  matches; `toolchain` and the required install digests are present for the
  claimed reproduction level.
- Secret-like literal values are rejected; only references are allowed.
- Every selected chart has the exact generated path set: a shared file, a
  `local-cluster` file for the hub, and a workload file for each managed
  cluster. Missing layers are written as empty `{}` files.
- No generated `values/hub/` or `values/workloads/` directories are accepted.
- Required chart values such as `baseDomain`, `managementCluster`,
  `hcpInternalDomain`, and `hcpExternalDomain` are present before rendering.

Completeness is tested by import and regeneration, not by counting fields:

1. `moc-env import oac-prod` reads the current `oac-apps` and `oac-infra`
   inputs and writes `environment.yaml`, `config/`, and `facts/`.
2. Run `moc-env compile`, then `moc-env compile --check oac-prod` to regenerate
   the current values files and compare them semantically.
3. The migration report lists every current override with its new home, and
   fails if any override has no home.

The size expectation is explicit: the catalog has roughly 880 leaf defaults,
but `oac-prod` has only about 77 changed or added override keys, plus 17
restatements that do not need to be authored. The authored source should be a
few hundred lines including hosts, not a copy of the chart catalog.

### Acceptance tests

The manifest test must exercise production composition, not only local
rendering.

1. Change one field on a chart-generated resource through `charts` or
   `chartFiles`, for example `openshift-gitops.controller.resources.limits.cpu`.
2. Promote the revision pair and sync `hub-openshift-gitops`.
3. Run `argocd app manifests hub-openshift-gitops` or inspect the Argo CD UI,
   and verify the rendered resource contains the new value.
4. Change the `BucketClass/fb-bucket` `s3Endpoint` in the pure-cosi overlay,
   sync `hub-pure-cosi`, and verify the change in
   `argocd app manifests hub-pure-cosi`. Do not expect the GitOps and pure-cosi
   changes in one Application; separate Applications own them.
5. For a fixture with `features: [gpu]`, apply the pinned pair to a staging
   hub, wait for the ApplicationSet controller, and compare the exact set of
   generated Application names for the GPU bundle to this exact list:
   `oac-prod-workload0-jobset-operator`,
   `oac-prod-workload0-kueue-operator`, `oac-prod-workload0-nfd-operator`,
   `oac-prod-workload0-nvidia-gpu-operator`,
   `oac-prod-workload0-nvidia-maintenance-operator`,
   `oac-prod-workload0-nvidia-network-operator`,
   `oac-prod-workload0-serverless-operator`,
   `oac-prod-workload0-servicemesh-operator`, and
   `oac-prod-workload0-rhoai`.
   Use `argocd app list -o name` or
   `kubectl get applications -n openshift-gitops`; checking labels or values
   files is not sufficient.
6. A fixture that requests the `gpu` bundle while trying to exclude `rhoai`
   must fail validation. V1 has no syntax for that combination, because the
   ApplicationSet cannot express it.
7. Use a chart selected by both the hub and a workload, such as
   `cert-manager`, with deliberately different values:
   - shared: `defaults.charts.cert-manager.letsencrypt.email:
     shared@example.com`
   - hub-only: `hub.charts.cert-manager.aws.roleArn: hub-role`
   - workload-only: `workloads[0].charts.cert-manager.aws.roleArn:
     workload-role`

   Promote the pair and inspect `<hub>-cert-manager` and
   `<workload>-cert-manager` with `argocd app manifests`. The shared email must
   appear in both manifests; `hub-role` must appear only in the hub; and
   `workload-role` must appear only in the workload. Move `hub-role` to
   `defaults.charts` in a fixture and confirm it then appears in both, proving
   the layer distinction is real. The moved value is deliberately wrong; the
   compiler does not infer intent from a key name.
8. Assert the generated path set for every selected chart: the shared file,
   the `local-cluster` file for hub charts, and the workload file for managed
   charts exist. There must be no `values/hub/` or `values/workloads/`
   directories.
9. Installer wiring:
   - Change a control host's install-disk serial to `VERIFY-DISK`. Run
     `moc-env compile` and confirm it appears in
     `generated/oac-infra/hub-images/group_vars/<hub>/vars.yml`. Run
     `moc-env build-hub-iso` with `NO_UPLOAD=1 NO_STORE=1` and an isolated or
     read-only secret store, then assert
     `hub-images/output/<hub>/rendered_manifests/agent-config.yaml` contains
     `serialNumber: VERIFY-DISK` under the expected host.
   - Change a host's BMC address to `10.20.8.222`. Confirm it appears in
     `generated/oac-infra/infra/inventory/00hosts.yaml` and `hub-only.yaml`.
     Run `ansible-inventory --host <host> -i inventory/hub-only.yaml` and
     assert `bmc_addr` is `10.20.8.222`. Do not expect the BMC address in
     `agent-config.yaml`; that consumer reads disk serials and host network
     configuration, not power-management inventory.
   - The fixture must include a workload host and assert it is absent from
     `hub-only.yaml` and `ansible_play_hosts`; an install with a workload host
     in the target set must abort before any power action. A build with the
     pinned SHA but the original `group_vars` must not pass the disk-serial
     assertion.
10. Lock coverage:
    - Change `credentials/oac-prod-infra-key.pub`; assert `source.files` and
      the generated header hash change.
    - Add a referenced file that is not listed in `source.files`; assert
      `compile --check` fails.
    - Give a workload release as a tag without resolving it to a digest;
      assert the lock step fails.
11. Host identity:
    - Reorder hosts in the fixture; assert every host name and BMC mapping is
      unchanged.
    - Delete `compute-0`; assert `compute-1` and `compute-2` keep their names
      and no other machine receives `compute-0`.
    - Assert `moc-env import` preserves the existing inventory names.
12. Workload removal:
    - Remove a workload from `spec.workloads`; run compile twice and from a
      fresh checkout. Both runs must be clean and idempotent, whether or not
      stale directories are present.
    - Assert the promotion gate comparing the candidate with the previous pair
      fails without a matching `removals.workloads` entry and passes with the
      entry and approval. Compile deletes only owned paths and preserves
      authored `apps/`, `config/workloads/`, and compliance inputs.
    - A rollback that removes a live workload must require the same approval
      gate.
    - Roll back across a pair that added a workload; assert the gate fails
      without the transition-bound record and passes with it.
    - Assert a rejected promotion leaves the watched bootstrap ref unchanged.
    - Assert the hosted-cluster generator no longer lists the removed
      workload.
13. Comparison modes:
    - Run legacy parity against the pinned fixture and compare exact
      Application names, rendered manifests, and installer inputs.
    - Simulate live drift; assert `moc-env drift` reports it while
      `compile --check` remains clean, because it does not inspect the cluster.
14. Reference placement:
    - Put `env:` in a chart value and assert rejection.
    - Put `secret:` in an arbitrary Helm scalar and assert rejection.
    - Point `file:` at a symlink escaping the repository and assert rejection.
15. Schema fixture:
    - Load `tests/fixtures/environment-profile-oac-prod.yaml`.
    - Assert 3 `control`, 3 `compute-temp`, 3 `compute`, 5 `gpu`, and 2
      `gpu-a100` hosts with one spare. Assert control-plane indices 1, 2, and 3
      and that `compute-temp` is nested under `hub.hosts`.
16. Child-source pinning:
    - Change `catalogRevision` and `configRevision` independently.
    - Assert every generated child chart source uses `catalogRevision`, every
      generated config source uses `configRevision`, and none uses `main`.
    - Use the `oac-prod-infra` Keycloak drop-in as the fixture; assert its
      chart resolves to the catalog revision and its environment values to the
      config revision.
    - Render the exact generated Application set and ordered value-file paths,
      not only the compiled profile YAML.
17. Compliance ownership:
    - Regenerate with an existing hub and workload compliance override; assert
      the authored source is preserved and the generated copy is unchanged.
    - Remove an optional override source; assert its generated copy is pruned
      and strict rendering still succeeds.
    - With `values/<hub>/<cluster>/nvidia-gpu-operator.yaml` present, assert
      `compliance-gpu-clusters` selects the cluster and deploys `nfd-operator`
      and `nvidia-gpu-operator`; remove the file and assert it no longer
      selects the cluster.
    - Assert validation rejects `gpu` on a hub with the compliance marker.
    - Assert validation rejects `compliance-gpu` on a hub without the
      compliance marker.
    - Assert validation rejects a workload that lists both `gpu` and
      `compliance-gpu`.
    - On a compliant hub with `compliance-gpu`, assert the workload uses
      `profile: hosted-baseline` and compiles, that exactly one Application
      named `<cluster>-nvidia-gpu-operator` is generated and comes from
      `compliance-gpu-clusters`, and that no `massopen.cloud/feature-gpu`
      label is emitted.
    - Remove `config/compliance/hub.yaml`; assert neither `compliance-clusters`
      nor `compliance-gpu-clusters` generates compliance Applications, and that
      deployed compliance resources remain in place.
18. Profile selection:
    - Use a profile whose chart membership differs from its generator; assert
      validation rejects it.
    - A workload profile that contains a bundle chart is rejected.
    - Use `profile: hosted-baseline` with `features: [gpu]` on a hub without
      the compliance marker; assert it compiles and the rendered Application
      set equals the baseline list plus the `gpu` bundle.
    - Put a key that `features` emits, such as
      `massopen.cloud/feature-gpu`, under authored `labels`; assert rejection.
    - Compile the published production example unchanged; assert it passes.
    - Render the exact hub and workload Application sets and ordered
      valueFiles paths, not only labels or compiled profile YAML.
19. Installation pins:
    - Use two workloads with different release digests; assert each rendered
      HostedCluster uses its own locked digest.
    - Mismatch the local builder image digest and assert the build aborts.
    - Assert preflight fails when the selected installer binary is missing,
      and fails when its version differs from the hub release.
    - Mismatch the local or remote ISO SHA-256 and assert boot/upload aborts.
    - Assert the build or boot is refused when the boot image URL is neither
      overwrite-protected nor version-pinned.
    - Run the build with `NO_UPLOAD=1 NO_STORE=1` and the isolated credential
      store from the earlier installer test.
20. Hardware capacity:
    - Run the production fixture with one A100 replica over two A100 hosts and
      one host marked spare; assert it validates and the spare is not labeled
      or booted.
    - Remove the spare marker and assert replica validation fails.
    - Include a workload host in the install fixture and assert it is excluded
      from the hub-only target set.
21. Compiler-key collision:
    - Set `workloads[0].charts.hosted-cluster.clusterName` and
      `clusterLabels`; assert compilation fails with a diagnostic naming the
      reserved key and the authored source.
    - Change `workloads[0].name` and verify the same cluster name is emitted
      through the environment field instead.

Do not use the Kustomize test to patch a Helm-generated resource; production
does not compose that way. A local `helm template` or `kustomize build` check
is necessary but not sufficient, because it does not prove Argo CD combined the
sources as production does.

## Migration

Ops-docs PR #61 does not migrate existing OAC hubs, so this follows the same
rule.

### Legacy parity

Legacy parity validates an import against the old repositories. It is not the
same as `compile --check`.

1. Pin a fixture of the current `oac-prod` state: the `oac-apps` and
   `oac-infra` commits, exact Application names, rendered manifests, and
   generated installer inputs.
2. Run `moc-env import` against that fixture.
3. Run `moc-env compile` into a temporary directory.
4. Compare the exact Application-name set, `helm template`/`kustomize build`
   output, and installer inputs with the fixture.
5. Fail on any difference. Do not run `compile --check` before generated
   output has been committed; it compares files, not legacy behavior.

### New-hub bootstrap

A new hub has no legacy parity target.

1. Create `hub-config-<name>` from the ADR layout.
2. Run `moc-env import` or author `environment.yaml` from scratch.
3. Review `environment.yaml`, `config/`, and `facts/hardware.yaml`.
4. Run `moc-env lock --catalog <ref>`, `moc-env validate`, and
   `moc-env compile`. Review the generated paths and the revision pair.
5. Commit the lock, generated inputs, and pair file.
6. Run `moc-env compile --check` against the committed output.
7. Create a protected, immutable tag, for example `env-v0.1.0`.
8. Promote the pair `(catalogRevision, env-v0.1.0)` to the protected bootstrap
   ref.
9. Verify every generated config source points at `env-v0.1.0`.

### Live drift

`compile --check` compares committed files with the source. It does not inspect
a cluster. After promotion, use `moc-env drift` to compare deployed state with
desired state and report drift.

Rollback is redeploying the previous revision pair, as described under
Revisions, promotion, and rollback. It does not undo an installation or
recover deleted infrastructure. The old `oac-apps` paths remain until the hub
is cut over.

## What we are not building

- A template engine. Helm is the template engine.
- A patch engine. Kustomize patches the resources in its own source.
- A second chart selector. Profiles emit bundle labels; ApplicationSets remain
  the selector at deploy time.
- A values merger with different semantics. Helm already merges values.
- A manifest renderer. `helm template` and `kustomize build` already render.
- A secret manager. External Secrets and the existing secret stores already
  hold the material.
- A hardware provisioner. `oac-infra`, switch automation, and the BMC tooling
  already do that work.

The new code is the environment schema, the compiler that emits existing
artifacts, the lock, and the cross-cutting validator.

## Rejected alternatives

- **Edit the exported `InfraCluster` as the source.** The next export
  overwrites the edits, and the document contains provenance and observation
  fields that do not belong in an input.
- **Put all 881 chart defaults in the environment file.** That copies the
  catalog into every environment and makes review noisy without adding
  information.
- **Write a custom template or manifest renderer.** Helm and Kustomize already
  do that work, and a second renderer would drift from what production uses.
- **Use protected regions or three-way merges in generated YAML.** That
  recreates the old generated-code problem and makes ownership ambiguous.

## Open questions

1. Must `facts/hardware.yaml` be mandatory in every hub repository, or may a
   hub omit it while `oac-infra` remains authoritative? This design requires
   it whenever the hub repository is part of the pinned revision pair.
2. Should `moc-env render` output ever be committed? The default is no. A
   compliance profile may require it; in that case CI must prove it matches
   regeneration.
3. Which external inputs move into the hub repository, and which stay pinned
   by the lock? The minimum is `oac-infra` facts and the `oac-apps` release.
4. Is one `oac-apps` release enough, or do some charts need independent version
   pins? The ADR assumes one release for charts and templates.
5. How are private hub repositories authenticated by Argo CD and by CI? The
   ADR leaves the credential choice open.
6. Which protected ref does the hand-applied bootstrap Application watch, and
   who may promote a revision pair to it? The pair file pins both revisions;
   the bootstrap ref controls who may change that pin.
7. Which bundles, if any, should be split to allow per-chart selection? V1
   treats every bundle as atomic because the current ApplicationSets do.
8. Should `hub-images/build.sh` and the install playbooks accept explicit
   `--inventory`/`--group-vars` paths instead of relying on a worktree overlay?
   V1 uses the overlay so `oac-infra` needs no change; an upstream flag would
   simplify the wrapper.
9. Is the hub ISO a built artifact or a consumed artifact? The lock supports
   either an ISO digest or a builder/recipe pin, but production must choose
   one as the authoritative installation input.

## Appendix A: what the current export misses

The current `InfraCluster` export is not a reproduction spec. It captures:

- environment and hub names, with `main`-branch provenance
- flattened hosts from `infra/inventory/00hosts.yaml`
- the hub boot-image URL
- four presence checks for `hub-images/inventory.yml`
- six hub variables and the derived domain

It does not capture:

| Layer | Missing content |
|---|---|
| Hub install | control and worker IPs, MACs, install-disk serials, etcd WWNs, rendezvous IP, gateway, cluster and service CIDRs, NTP, FIPS, disk encryption, SSH key |
| Hub charts | ACM/CIM, GitOps resources, cert-manager, external-dns, external-secrets, MetalLB, LVM, Portworx, object-storage-proxy, monitoring, Keycloak drop-in |
| Workload definition | release image, API and ingress addresses, DNS records, OAuth, node pools, labels, platform type |
| Workload charts | Portworx, object-storage-proxy, RHOAI, MetalLB, cert-manager, external-secrets, hosted-ingress, user projects |
| Network | VLANs, switch ports, DNS zones and delegations, firewall NAT, public IPs, MetalLB pools, router addresses |
| Cloud and identity | AWS account, OIDC providers, IAM roles, Route53 zone IDs, B2 buckets, Keycloak clients, ExternalSecret paths |
| Storage | LVM devices, Portworx interfaces and networks, Pure endpoints and CAs |
| Runtime | pull secret, SSH key, BMC password reference, OIDC publication, agent approval, bootstrap order |

Option A is the source that fills those gaps. The existing exports remain the
machine-readable observation and comparison format.






