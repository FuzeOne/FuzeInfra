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
`helm/fuzeinfra/dashboards/GitHub Operations/runner-observability.json`.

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

GitHub discovery polls current FuzeOne runs and runner state at a configurable
60-second target interval (`runnerObservability.pollIntervalSeconds`). The
poller measures each scan and immediately starts the next scan if the scan
itself takes longer than the target. It fetches job details for separate runs
concurrently (bounded to 12 workers) and reuses details for stable queued runs
until the workflow run changes state. Job details for running workflows refresh
on the configured interval. Runner state, workflow-run lists, and Kubernetes
capacity are still refreshed on every current-state poll. This avoids repeating
hundreds of unchanged job-detail API requests each minute. A freshness panel
and poll-duration telemetry show when scans exceed the target instead of
suggesting a one-minute scan completed when it did not. Failed polls retain the
last complete snapshot and expose a failure indicator rather than presenting
partial counts as current. During a scan, the last complete snapshot remains
scrapeable and `poll_in_progress` reports that an update is underway.

Historical metrics refresh every 15 minutes by default over a rolling 30-day
window. Failed history refreshes retry after 60 seconds by default
(`HISTORY_RETRY_INTERVAL_SECONDS`) instead of waiting another full history
interval. Per-repository history is bounded to 1,000 closed PRs and 1,000
completed workflow runs per refresh; PR paging stops once it reaches records
outside the window. Repository scans run concurrently with a bounded worker
pool (8 workers by default, configurable with `HISTORY_API_WORKERS`, capped at
12) so a fresh exporter can populate averages without waiting for a sequential
organization-wide scan. Contabo uses 2 workers to stay within the exporter's
memory limit. The conditional response cache is bounded to 64 entries and 8 MiB
of serialized response data; individual responses above 256 KiB are not cached.
This prevents a history refresh from retaining every paginated API response in
memory. The active worker limit is exposed as
`fuze_runner_history_api_workers`. Workflow duration uses workflow-run
timestamps. Queue time uses job creation-to-start timestamps from the five most
recent completed runs per repository by default (configurable with
`HISTORY_QUEUE_RUNS_PER_REPO`, capped at 20), because GitHub often gives a
workflow run identical creation and start timestamps even while its jobs wait
for a runner. The sampled-run count is exposed as
`fuze_runner_workflow_queue_samples`. Prometheus retains samples collected since
deployment, so Grafana can graph these rolling values over time from that point
onward. GitHub GET requests are conditionally revalidated with ETags so unchanged
runner, repository, run, job, and PR responses do not repeatedly consume the
installation's primary API quota. If GitHub explicitly reports primary rate
limiting, a recently cached response is used for at most ten minutes; other
authorization failures remain errors and are surfaced through poll health.
Queued jobs and queued workflow runs are separate metrics because one run can
contain several jobs. Runs queued longer than the configurable 24-hour stale
threshold are counted separately and omitted from active job-detail scans, so
a historical orphan does not make actionable queue age look current. They are
not cancelled automatically. Average workflow queue time uses job creation-to-
start timestamps from recent completed workflow runs, not workflow-level
creation/start timestamps. `fuze_runner_github_api_rate_limit_fallbacks_total`
counts brief stale-cache responses used during a confirmed GitHub rate limit.
PR time-to-merge uses creation-to-merge timestamps.

The exporter’s polling interval controls dashboard freshness only. GitHub
Actions and ARC schedule jobs independently, so reducing this interval cannot
make a runner accept a job sooner. Faster pickup depends on the requested
runner label/group being eligible for the repository and workflow, plus online
idle capacity in that same group. Keep the high- and low-priority groups
separate; the dashboard exposes queued demand by pool so routing and capacity
problems can be distinguished without silently allowing cross-pool pickup.

The node CPU and memory queries use node labels exported by kube-state-metrics
to let operators compare fixed CI nodes, elastic nodes, and other nodes. The
scrape config attaches the Kubernetes node name to kubelet and cAdvisor metrics
so those measurements can be grouped by node. The exporter keeps its existing
namespace-scoped Kubernetes permissions; it does not need node API access.

The dashboard reports runner occupancy, demand, ARC pod/capacity state, and
resource pressure. It does not change runner min/max values, cancel workflows,
or schedule jobs.
