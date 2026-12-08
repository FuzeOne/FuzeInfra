# FuzeInfra workflow runner allocation

FuzeInfra's active in-cluster workflow jobs target the organization ARC scale set
with the bare label `high-priority-runner`. Its pods are pinned to `ci-2` by
`runners/arc/high-priority-runner-values.yaml`; the scale set and runner group
are defined in `argocd/applications/arc-runners.yaml`.

The organization runner group must use selected-repository access for FuzeFront
and FuzeInfra. Public repository access is enabled for this group, so workflow
code from public pull requests can execute on the self-hosted runner. Keep the
group selected-repository scoped, and do not broaden it to all repositories.

## Recovery workflows stay hosted

Cluster recovery paths must stay on `ubuntu-latest`, including:

- `cluster-query.yml` — read-only kubectl against production
- `cluster-node-status.yml` — node and ARC status
- `deploy-prod.yml` — production ArgoCD sync
- `apply-cluster-config.yml` — applies production bootstrap manifests
- ARC controller and scale-set bootstrap/recovery workflows

These jobs must remain reachable while the cluster and its runners are down.

## Targeting rule

ARC scale sets match the bare scale-set name. FuzeInfra jobs use:

```yaml
runs-on: high-priority-runner
```

Do not use `[self-hosted, high-priority-runner]`; ARC registers jobs by
scale-set name, not classic self-hosted labels.

`staging` remains a legacy scale-set entry in the Argo manifest, but active
FuzeInfra workflows no longer target it. Review live GitHub registrations and
remaining consumers before removing that legacy entry.

The manual smoke workflow is `.github/workflows/high-priority-runner-smoke.yml`.
