# FuzeInfra monitoring nested Application migration

## Target ownership

`fuzeinfra-prod` remains the root Application. During the handoff it temporarily renders both `fuzeinfra-observability` and `fuzeinfra-monitoring`; the old parent is retained without automated sync until the new parent adopts the existing child Application objects. The final parent is `fuzeinfra-monitoring`.

The four existing workload Applications keep their names and source paths, so their workload tracking identities and rendered resources do not change:

| Child Application | Workloads and supporting resources |
| --- | --- |
| `fuzeinfra-observability-core` | Grafana, Prometheus, Loki, the chart-managed Tempo, Alertmanager, storage, dashboards, datasources, rules, and scrape configuration |
| `fuzeinfra-observability-collectors` | Grafana Alloy and OpenTelemetry Collector, including configuration and PDB |
| `fuzeinfra-observability-exporters` | Node Exporter, kube-state-metrics, and Kube Event Exporter with RBAC and configuration |
| `fuzeinfra-observability-misc` | Runner Observability and Selfheal Metrics with service accounts, RBAC, Services, and Deployments |

The existing `fuzeinfra-tempo-ha` Application is also declared by the monitoring parent. Its upstream chart, version `2.26.2`, Helm release name, values, `fuzeinfra` namespace, and automated policy are preserved. It remains a separate child Application so its existing resources and persistent volumes retain their current ownership identity. This adds the already separately managed HA Tempo service to the monitoring Application tree without merging it into the workload chart.

The workload chart remains released as `fuzeinfra` in namespace `fuzeinfra`. The move does not change workload templates, names, labels, selectors, configuration, images, services, storage, or cross-component DNS. `fuzeinfra-admin-ingress` and the shared `fuzeinfra-secrets` Secret remain owned by `fuzeinfra-prod`.

The HA Tempo ingester and metrics-generator use Longhorn PVCs. Keep all monitoring workloads in namespace `fuzeinfra`; moving them to `fuzeinfra-monitoring` would require volume and service-endpoint migration and could restart stateful components. That adds risk without improving this ownership-only change.

## Staged production migration

Do not combine these stages into one sync. The root is manual and root pruning stays disabled until the new parent and children are verified.

1. **Preflight.** Confirm no Argo operation is running. Render the legacy root chart and the four monitoring workload groups with the same Contabo values. Compare the aggregate object keys and manifests. Record UIDs for StatefulSets, PVCs, PVs, Services, and pods. Confirm Argo annotation tracking is active.
2. **Freeze and introduce the new parent.** Keep `fuzeinfra-prod` manual. Render both parents, with automation disabled on the old and new parents; keep the four workload children manual. Remove the central `argocd/applications/tempo-ha.yaml` registration and include the byte-equivalent `fuzeinfra-tempo-ha` Application under the new parent. Sync `fuzeinfra-prod` without pruning. Verify both parents exist, the old parent has no automated sync, the new parent has not changed workloads, and the live Tempo Application spec still matches its existing chart and values.
3. **Adopt Application objects.** Manually sync `fuzeinfra-monitoring` without pruning. Verify it owns the four existing child Application objects and `fuzeinfra-tempo-ha`. The four workload child names, source paths, chart values, and owners remain unchanged; only the parent tracking metadata on the Application objects moves. Confirm original workload UIDs, pod readiness, Service endpoints, and PV/PVC bindings. Stop if a workload object changes or if any pod restarts unexpectedly.
4. **Finalize automation and remove the old parent.** After all five children are Synced/Healthy and tracking only their intended resources, enable automated sync/self-heal/prune on `fuzeinfra-prod`, `fuzeinfra-monitoring`, and the four workload children. The old parent has no resources finalizer; root pruning may then remove only the obsolete `fuzeinfra-observability` Application object. Verify no child or workload remains tracked by the old parent and all workload UIDs and endpoints remain unchanged.

The `deploy-prod.yml` workflow applies `argocd/applications/*.yaml` and requests a root sync after chart changes. The source policy must therefore remain frozen through adoption, and the workflow's explicit root sync must run without `--prune`. Do not rely on sync waves as the ownership-transfer safety mechanism.

## Rollback

Before child adoption, keep both parent Application objects, disable automation, and revert the staged PR. The old parent and all workloads remain available.

After adoption, pause root, parent, and child automation and wait for any current operation to finish. Restore the old parent source path, sync the existing workload Applications without pruning, and verify that resource identities and data remain intact. Restore the old parent as owner of the four workload Application objects, then remove the new parent. Keep `fuzeinfra-tempo-ha` as the same child Application with the same chart and namespace; if central registration must be restored, copy its unchanged manifest back to `argocd/applications/tempo-ha.yaml`. Resume automation only after ownership is unambiguous.

## Validation

The render tests compare the existing root render against the refactored root plus the four workload groups and fail on missing, extra, changed, or multiply rendered Kubernetes resources. Assertions verify the 12 existing components, preserved workload Application names, Helm release and namespace, and the additional `fuzeinfra-tempo-ha` child with its existing chart version and values. CI also lints the new parent chart and validates rendered manifests.
