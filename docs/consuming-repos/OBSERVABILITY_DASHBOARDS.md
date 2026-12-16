# Grafana dashboards

FuzeInfra provisions shared dashboards from `helm/fuzeinfra/dashboards`. The
chart groups cluster dashboards under **Cluster Observability**, platform
services under **FuzeInfra**, and CI dashboards under **GitHub Operations**.
The FuzeOne Overview opens at the Grafana root and links to the main views.

## Register a dashboard from another repository

Commit a ConfigMap alongside the application's GitOps manifests and let its
Argo CD application sync it to the cluster. Grafana's sidecar watches labeled
ConfigMaps in all namespaces. No FuzeInfra change is required.

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: skywatch-grafana-overview
  namespace: skywatch
  labels:
    grafana_dashboard: "1"
  annotations:
    grafana_dashboard_folder: /var/lib/grafana/dashboards-discovered/SkyWatch
data:
  skywatch-overview.json: |
    {
      "uid": "skywatch-overview",
      "title": "SkyWatch Overview",
      "schemaVersion": 39,
      "panels": []
    }
```

Use a unique dashboard UID and filename. The folder annotation selects a
directory under the sidecar's shared volume. Without it, dashboards appear in
the configured Discovered folder. Removing the ConfigMap removes its
provisioned dashboard on the next scan. Grafana provisions dashboards read-only,
so edit the JSON in Git. The sidecar requires the ConfigMap to be included in
the application's Argo CD destination and resource permissions.

## Add a FuzeInfra dashboard

Place a JSON model in the appropriate chart directory. Helm discovers and
mounts files automatically. For another folder, add its source and provisioning
settings to `fuzeinfra.grafanaDashboardFolders` in `templates/_helpers.tpl`.
Keep the UID stable when editing an existing dashboard. The root directory is
reserved for the fleet overview.

For a FuzeInfra service, add an entry under `grafana.serviceDashboards` in the
environment values. Supply the namespace, a pod-name regular expression and the
OpenTelemetry service name. The shared template in
`dashboard-templates/service.json.tpl` generates readiness, CPU, memory, logs
and trace panels. Optional `metricQueries` entries add service-specific
PromQL panels with a title and expression. Trace results require the service to emit spans with that
name. Adjust the shared template to change all generated dashboards.

## Telemetry

The chart provisions Prometheus, Loki and Tempo with UIDs
`fuzeinfra-prometheus`, `fuzeinfra-loki` and `fuzeinfra-tempo`. Dashboard
models can reference these UIDs or use Grafana datasource variables. Alloy
labels Kubernetes logs with namespace, pod, container and app. The OTLP
collector sends traces to Tempo and exports metrics for Prometheus scraping.
Applications can send OTLP to
`http://fuzeinfra-otel-collector.fuzeinfra:4317` using gRPC or port 4318 using
HTTP. Structured logs containing a trace_id link to Tempo through Loki's
derived field configuration.

GitHub dashboards support repository selection and All for organization totals.
Actions and PR history use the exporter’s bounded rolling window. Open issue
counts are estimates calculated from repository metadata minus open PRs.
Repositories with disabled issues or inconsistent counts are excluded.
The issues dashboard reports estimate coverage. GitHub exporter logs and traces
appear when the exporter emits them.

## Validate

Render the production chart with
`helm template fuzeinfra helm/fuzeinfra -n fuzeinfra -f helm/fuzeinfra/values-contabo.yaml`.
Run the dashboard and self-heal chart tests with
`pytest tests/test_grafana_dashboard_provisioning.py tests/test_fuzeone_overview_dashboard.py tests/test_selfheal_metrics.py`.
After GitOps sync, check Grafana provisioning logs, dashboard search and panel
data. An empty trace panel can indicate missing instrumentation.
