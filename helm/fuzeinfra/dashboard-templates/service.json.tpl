{{- $name := .name -}}
{{- $service := .service -}}
{{- $prom := dict "type" "prometheus" "uid" "fuzeinfra-prometheus" -}}
{{- $loki := dict "type" "loki" "uid" "fuzeinfra-loki" -}}
{{- $tempo := dict "type" "tempo" "uid" "fuzeinfra-tempo" -}}
{{- $selector := printf "namespace=%q,pod=~%q" $service.namespace $service.podRegex -}}
{{- $traceName := $service.otelName | default $name -}}
{{- $panels := list
  (dict "id" 1 "type" "timeseries" "title" "Ready pods" "datasource" $prom
    "gridPos" (dict "x" 0 "y" 0 "w" 12 "h" 8)
    "targets" (list (dict "refId" "A" "expr" (printf "sum(kube_pod_status_ready{%s,condition=\"true\"})" $selector))))
  (dict "id" 2 "type" "timeseries" "title" "Container memory" "datasource" $prom
    "fieldConfig" (dict "defaults" (dict "unit" "bytes"))
    "gridPos" (dict "x" 12 "y" 0 "w" 12 "h" 8)
    "targets" (list (dict "refId" "A" "expr" (printf "sum by (pod) (container_memory_working_set_bytes{%s,container!=\"\",container!=\"POD\"})" $selector))))
  (dict "id" 3 "type" "timeseries" "title" "Container CPU" "datasource" $prom
    "gridPos" (dict "x" 0 "y" 8 "w" 24 "h" 8)
    "targets" (list (dict "refId" "A" "expr" (printf "sum by (pod) (rate(container_cpu_usage_seconds_total{%s,container!=\"\",container!=\"POD\"}[5m]))" $selector))))
  (dict "id" 4 "type" "logs" "title" "Pod logs" "datasource" $loki
    "gridPos" (dict "x" 0 "y" 16 "w" 24 "h" 10)
    "targets" (list (dict "refId" "A" "expr" (printf "{%s}" $selector))))
  (dict "id" 5 "type" "traces" "title" "Recent service traces" "datasource" $tempo
    "gridPos" (dict "x" 0 "y" 26 "w" 24 "h" 10)
    "targets" (list (dict "refId" "A" "queryType" "traceql" "limit" 30 "query" (printf "{ resource.service.name = %q }" $traceName))))
-}}
{{- range $index, $metric := ($service.metricQueries | default list) -}}
{{- $panels = append $panels (dict "id" (add 6 $index) "type" "timeseries"
  "title" $metric.title "datasource" $prom
  "gridPos" (dict "x" 0 "y" (add 36 (mul 8 $index)) "w" 24 "h" 8)
  "targets" (list (dict "refId" "A" "expr" $metric.expr))) -}}
{{- end -}}
{{- dict "uid" (printf "fuzeinfra-service-%s" $name) "title" (printf "%s / Service" $name)
  "schemaVersion" 39 "version" 1 "editable" true "tags" (list "fuzeinfra" "service")
  "description" "Pod metrics and logs. Traces appear when the service exports OpenTelemetry spans."
  "refresh" "30s" "time" (dict "from" "now-1h" "to" "now") "panels" $panels | toPrettyJson -}}
