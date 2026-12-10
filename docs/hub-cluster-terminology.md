# Hub Cluster and Hosted Control Plane Terminology

## Why the terminology matters

In today's cluster names, `-infra` means the **hub**. The **infrastructure
cluster** role described below is a different thing. Future hubs are expected
to be named `<env>-hub`.

- **Hub cluster**: the management cluster. It runs shared services such as
  ACM and hosts the control planes for hosted clusters.
- **Hosted cluster**: a cluster whose control plane runs as hosted control
  plane workloads on the hub cluster.
- **Workload cluster**: the hosted cluster from the user or application
  perspective. Its worker nodes provide the data plane where workloads run.
- **Infrastructure cluster**: a workload cluster whose OpenShift Virtualization
  runs the worker VMs of KubeVirt hosted clusters on the same hub. This is a
  role, not a third kind of cluster; each KubeVirt hosted cluster remains a
  workload cluster of that hub.

In a hosted control plane deployment, the control plane and data plane are
separate. The hub cluster runs the hosted control planes; the hosted cluster's
worker nodes run its workloads.

## Repository mapping

The `oac-apps` paths already reflect this model:

```text
values/<hub-cluster>/
  Values shared by hub-scoped applications.

values/<hub-cluster>/local-cluster/
  Values for components installed in the hub cluster's local cluster.

hosted-clusters/<hub-cluster>/<hosted-cluster>/values.yaml
  Values that define the hosted cluster and its node pools.

values/<hub-cluster>/<hosted-cluster>/
  Values for charts installed into that hosted workload cluster.
```

## Compatibility naming

The JSON environment key `infra_cluster` is unchanged for report consumers.
User-facing check display names and documentation use **hub cluster**
terminology.

## Chart inventory

`moc-env charts` maps the terminology above onto repository mechanisms:

```sh
uv run moc-env charts
uv run moc-env charts --view cluster bu-ist-demo
uv run moc-env charts --view overrides bu-ist-demo
```

The summary view shows which baseline and optional feature charts each workload
cluster receives, plus the fixed charts, compliance group, and per-hub drop-ins
for each hub. The cluster view resolves the ApplicationSet and placement behind
every received chart, the feature label or `drop-in` marker, the values files
that apply, and any unmet required values. The overrides view lists the chart
values each cluster changes or adds relative to the chart defaults. It reports
declared repository configuration, not live cluster state.
