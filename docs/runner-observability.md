# GitHub Actions runner observability

The `GitHub Actions Runners` Grafana dashboard combines two read-only data
sources:

- GitHub App installation metrics for online, offline, busy, and idle
  organization runners, plus queued workflow jobs grouped by runner pool,
  repository, and workflow.
- ARC Kubernetes metrics for each scale set's configured minimum/maximum and
  current/pending/running counts, plus runner pod phase and node placement.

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

GitHub queue discovery polls all FuzeOne repositories and inspects jobs for
queued workflow runs. The default ten-minute poll interval keeps the polling
load bounded while the dashboard refreshes every minute. A freshness panel
shows age since the last complete poll; failed polls retain the last complete
snapshot and expose a failure indicator instead of presenting partial counts
as current.

The dashboard reports current registered runner occupancy and ARC pod/capacity
state. It does not change runner min/max values, cancel workflows, or schedule
jobs.
