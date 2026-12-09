# GitHub Actions CI operations dashboard

The `GitHub Actions CI — Operations Dashboard` uses two read-only telemetry
sources and separates GitHub job demand from Kubernetes node utilization:

- GitHub App metrics for registered runners by group and state, queued and
  running jobs, distinct queued and running workflow runs, and current demand
  by repository, workflow, pool, and runner group.
- ARC metrics for configured and observed scale-set capacity, pod phase and
  node placement, pending pod age, and pods Kubernetes reports as unschedulable.
- Prometheus node and cAdvisor metrics for CPU and memory use on each node.
  These resource panels include all workloads sharing a node, including
  workloads unrelated to the FuzeOne GitHub organization. GitHub queue and job
  panels remain scoped to the selected organization.

The dashboard filters by organization, repository, active workflow, runner
group, runner pool, and Kubernetes node pool. Fixed versus elastic scale-set
capacity and its pool assignment come from `runnerObservability.poolConfig` in
Helm values. Moving a scale set between groups or pools is a configuration
change; the exporter does not assume that high priority is more important or
that an elastic set must stay in a particular pool. Keep the same dashboard
model in `monitoring/grafana/dashboards/runner-observability.json` and
`helm/fuzeinfra/dashboards/runner-observability.json`.

The exporter is enabled only by `values-contabo.yaml`. Its ServiceAccount has a
Role limited to listing runner pods and `AutoscalingRunnerSet` resources in the
`arc-runners` namespace. Its GitHub App grants read access only to Actions,
Checks, Pull requests, and organization self-hosted runners. The PEM is mounted
from a strict-scoped SealedSecret; no token or private key is written to the
chart values or logs.

The image is published to a private FuzeOne GHCR package. Its image-pull Secret
is separate from the metrics App credential and uses a classic PAT with only
`read:packages`. GHCR PATs are account-scoped, so the token can pull any package
that account can read; keep it read-only and do not reuse an upload token. The
Secret is sealed strictly to the `fuzeinfra` namespace and referenced only by
this Deployment.

GitHub discovery polls all FuzeOne repositories and inspects jobs in queued and
in-progress runs. The default ten-minute poll interval keeps API use bounded
while the dashboard refreshes every minute. A freshness panel shows age since
the last complete poll; failed polls retain the last complete snapshot and
expose a failure indicator instead of presenting partial counts as current.
Queued jobs and queued workflow runs are separate metrics because one run can
contain several jobs. The “oldest queued run age” is measured from workflow
run creation: the GitHub Actions API response used here does not provide a
separate per-job `queued_at` timestamp, so this is an explicit approximation
of queue wait rather than a fabricated exact job wait time.

The node CPU and memory queries use node labels exported by kube-state-metrics
to let operators compare fixed CI nodes, elastic nodes, and other nodes. The
scrape config attaches the Kubernetes node name to kubelet and cAdvisor metrics
so those measurements can be grouped by node. The exporter keeps its existing
namespace-scoped Kubernetes permissions; it does not need node API access.

The dashboard reports runner occupancy, demand, ARC pod/capacity state, and
resource pressure. It does not change runner min/max values, cancel workflows,
or schedule jobs.
