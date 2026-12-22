# FuzeInfra monitoring Application hierarchy

`fuzeinfra-prod` remains the root Application. It manages `fuzeinfra-monitoring`, which manages the four monitoring workload Applications and the existing standalone Tempo HA Application:

```text
fuzeinfra-prod
└── fuzeinfra-monitoring
    ├── fuzeinfra-monitoring-core
    ├── fuzeinfra-monitoring-collectors
    ├── fuzeinfra-monitoring-exporters
    ├── fuzeinfra-monitoring-misc
    └── fuzeinfra-tempo-ha
```

| Child Application | Workloads and supporting resources |
| --- | --- |
| `fuzeinfra-monitoring-core` | Grafana, Prometheus, Loki, chart-managed Tempo, Alertmanager, storage, dashboards, datasources, rules, and scrape configuration |
| `fuzeinfra-monitoring-collectors` | Grafana Alloy and OpenTelemetry Collector, including configuration and PDB |
| `fuzeinfra-monitoring-exporters` | Node Exporter, kube-state-metrics, and Kube Event Exporter with RBAC and configuration |
| `fuzeinfra-monitoring-misc` | Runner Observability and Selfheal Metrics with service accounts, RBAC, Services, and Deployments |
| `fuzeinfra-tempo-ha` | Existing upstream `tempo-distributed` chart at `2.26.2` |

All monitoring Applications and workloads remain in the `fuzeinfra` namespace. The HA Tempo Application keeps its chart version, Helm release name, values, namespace, and automated policy. The workload chart and all resource names, labels, selectors, images, configurations, services, storage, and cross-component DNS remain unchanged. `fuzeinfra-admin-ingress` and the shared `fuzeinfra-secrets` Secret remain owned by `fuzeinfra-prod`.

The workload chart is at `helm/fuzeinfra-monitoring-workloads`; its Helm metadata name remains `fuzeinfra` so the existing `helm.sh/chart` label is preserved. The four child Applications keep the release name `fuzeinfra` and destination namespace `fuzeinfra`.

## Safe child Application rename

The old workload Application objects have resource finalizers. Deleting one while its finalizer is present can delete its workloads, so the rename uses two stages:

1. Remove the four child Application resource finalizers and wait for `fuzeinfra-monitoring` to reconcile. Confirm the live old Applications no longer have resource finalizers.
2. Rename the four Application objects and move the workload chart source path. The parent prunes only the old Application objects; the new Applications adopt the existing workload resources under the stable Helm release name.
3. Verify the four new Applications are Synced and Healthy, the old Application objects are gone, workload UIDs and PVC bindings are unchanged, and no workload restarted as a result of the rename.

Do not move the workloads to a new namespace. In particular, Tempo HA and the core monitoring services use Longhorn-backed PVCs, and changing namespaces would require a separate volume and service-endpoint migration.

## Rollback

Before the new Applications adopt workloads, revert the rename and source-path commit. After adoption, restore the old Application names and source path while keeping resource finalizers absent, then verify that the old Applications adopt the existing workloads. The namespace, Helm release name, and workload manifests remain the same in both directions.

## Validation

The render test compares the original root render against the refactored root and four workload groups. It fails on missing, extra, changed, or multiply rendered resources and checks the Application names, workload assignments, release name, and namespace. CI lints the monitoring parent and workload charts and validates their rendered manifests.
