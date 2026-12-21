# FuzeInfra observability nested Application migration

## Target ownership

`fuzeinfra-prod` remains the production root Application and keeps all non-observability resources. When the nested structure is enabled, it creates `fuzeinfra-observability`, which creates four child Applications:

| Child Application | Workloads and supporting resources |
| --- | --- |
| `fuzeinfra-observability-core` | Grafana, Prometheus, Loki, Tempo, Alertmanager; their storage, dashboards, datasources, rules, and central scrape configuration |
| `fuzeinfra-observability-collectors` | Grafana Alloy and the OpenTelemetry Collector, including their configuration and PDB |
| `fuzeinfra-observability-exporters` | Node Exporter, kube-state-metrics, and Kube Event Exporter with their RBAC and configuration |
| `fuzeinfra-observability-misc` | Runner Observability and Selfheal Metrics with their service accounts, RBAC, Services, and Deployments |

The workload chart is named and released as `fuzeinfra` in namespace `fuzeinfra`, preserving Helm-generated names and labels. Grafana owns the dashboard ConfigMaps, and the core Application owns central Prometheus scrape configuration. `fuzeinfra-admin-ingress` remains with `fuzeinfra-prod`: one policy selects observability UIs and unrelated admin UIs, so moving it would split ownership of a shared object. The shared `fuzeinfra-secrets` Secret also remains with the root Application.

The nested feature is currently **off** in `values-contabo.yaml`; the legacy chart continues to render the existing resources. Merging this refactor alone does not create the new Applications or change live ownership.

## Staged production migration

Do not combine these stages into one sync. Use a reviewed, staged GitOps change and take no production action until that migration is approved.

1. **Preflight.** Render the legacy chart and all four children with the same Contabo values. Confirm the aggregate object-key and manifest comparison passes, there are no duplicate keys, the existing Argo operations are idle, and Argo CD still uses annotation tracking. The current Contabo Prometheus Deployment carries `argocd.argoproj.io/tracking-id=fuzeinfra-prod:apps/Deployment:fuzeinfra/fuzeinfra-prometheus`; re-check this immediately before migration. Annotation tracking is required so changing Application ownership cannot rewrite `app.kubernetes.io/instance` or selectors. Record UIDs for StatefulSets, PVCs, PVs, Services, and running pods.
2. **Create only the Application tree.** Set `observability.nestedApplications.enabled=true`, keep `renderLegacyComponents=true`, and keep `childrenAutomated=false`. Let `fuzeinfra-prod` sync. Verify the parent and all four child Application objects exist and are Healthy; they must not yet sync workloads.
3. **Freeze the old reconciler in Git.** In the dedicated migration change, update `argocd/applications/fuzeinfra-prod.yaml` to disable automated sync (and therefore self-heal) and set `automated.prune=false` before changing the rendered resource set. Merge and let `deploy-prod.yml` apply this frozen Application spec; its explicit root sync request does not pass `--prune`. Verify the live Application has automated pruning disabled and no running operation. A live-only patch is insufficient because the workflow reapplies the source manifest. Keep the parent Application active and child automation off.
4. **Remove legacy desired ownership without pruning.** Set `renderLegacyComponents=false` and sync `fuzeinfra-prod` with prune disabled. The root should retain the old workloads while reporting the expected out-of-sync/prune-skipped state. Do not continue if any workload, PVC, or PV is deleted or recreated.
5. **Adopt one child at a time.** Enable automated sync for the children with `childrenPrune=false` and `childrenSelfHeal=false`. Allow each child to apply its byte-equivalent resources and transfer Argo tracking metadata. After each child, verify its resource tree, original Kubernetes UIDs, pod UIDs/readiness, Service endpoints, and PVC/PV bindings. Stop on any diff beyond Argo ownership metadata, any replacement, or any readiness loss.
6. **Restore child policy.** After all four children show Synced/Healthy and own exactly their assigned resources, set `childrenPrune=true` and `childrenSelfHeal=true`. Confirm no resource is tracked by both a child and `fuzeinfra-prod`.
7. **Restore root policy.** Re-enable automated sync, self-heal, and prune on `fuzeinfra-prod`. Verify it is Synced/Healthy and no longer lists child-owned workloads as its managed resources. Verify the nested Applications and all 12 workloads remain healthy.

The repository's `deploy-prod.yml` workflow explicitly requests a sync of `fuzeinfra-prod` after chart changes, even if automated sync has been disabled. The workflow also applies every `argocd/applications/*.yaml` manifest first. Therefore the source manifest must carry the frozen policy before the workflow is allowed to sync a changed resource set; the explicit root sync runs without `prune=true`. Verify the live spec and workflow behavior immediately before the transfer. Do not rely on a live-only patch or let a normal auto-sync or an all-at-once values flip perform the transfer.

## Rollback

1. Disable automation and pruning on all four children and on `fuzeinfra-prod`; wait for all current operations to finish.
2. Restore `renderLegacyComponents=true` while keeping the root paused, then sync `fuzeinfra-prod` with prune disabled. This reapplies the original manifests and transfers tracking back to the root without deleting resources.
3. Verify every original resource key and UID, PVC/PV binding, and workload readiness. Confirm Argo tracking metadata points to `fuzeinfra-prod` before resuming it.
4. Keep child Applications manual and prune-disabled until the root is Synced/Healthy and the rollback is accepted. Only then may a separate reviewed change remove the nested Application tree. Do not delete child Applications while they still track workload resources.

## Validation

The tests compare the existing root render to the refactored root plus four child renders. They fail on a missing, extra, changed, or multiply rendered Kubernetes object. Separate assertions validate the four Application names, the 12 component assignments, and preserved Helm release/namespace settings. The comparison includes ConfigMap contents, pod templates/checksums, storage objects, RBAC, dashboards, rules, and cross-component service references.
