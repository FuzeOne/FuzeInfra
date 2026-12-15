{{- define "fuzeinfra.otelCollectorConfig" -}}
receivers:
  otlp:
    protocols:
      grpc:
        endpoint: 0.0.0.0:{{ .Values.otelCollector.otlpGrpcPort }}
      http:
        endpoint: 0.0.0.0:{{ .Values.otelCollector.otlpHttpPort }}
        {{- if .Values.otelCollector.browserIngest.enabled }}
        max_request_body_size: {{ printf "%.0f" .Values.otelCollector.browserIngest.maxRequestBodyBytes }}
        cors:
          allowed_origins:
            {{- if not .Values.otelCollector.browserIngest.allowedOrigins }}{{ fail "otelCollector.browserIngest.allowedOrigins must list at least one origin when browserIngest.enabled" }}{{ end }}
            {{- toYaml .Values.otelCollector.browserIngest.allowedOrigins | nindent 12 }}
          allowed_headers: ["*"]
          max_age: {{ .Values.otelCollector.browserIngest.corsMaxAge }}
        {{- end }}

processors:
  memory_limiter:
    check_interval: 5s
    limit_percentage: 80
    spike_limit_percentage: 25
  batch: {}

exporters:
  {{- if .Values.tempo.enabled }}
  otlp/tempo:
    {{- if .Values.tempo.distributed.enabled }}
    endpoint: fuzeinfra-tempo-ha-distributor:4317
    {{- else }}
    endpoint: fuzeinfra-tempo:{{ .Values.tempo.otlpGrpcPort }}
    {{- end }}
    tls:
      insecure: true
    # Tempo (single binary, local Longhorn disk) stalls ingest for ~20s
    # while it completes a block (observed 2026-12-08: "block completed
    # ... duration=20.7s"). The exporter's 5s default turned every flush
    # into DeadlineExceeded storms; 30s rides through a flush, and the
    # explicit retry/queue keep spans buffered instead of dropped.
    timeout: {{ .Values.otelCollector.tempoExport.timeout }}
    retry_on_failure:
      enabled: true
      max_elapsed_time: {{ .Values.otelCollector.tempoExport.retryMaxElapsed }}
    sending_queue:
      enabled: true
      queue_size: {{ .Values.otelCollector.tempoExport.queueSize }}
  {{- end }}
  {{- if .Values.loki.enabled }}
  loki:
    endpoint: http://fuzeinfra-loki:{{ .Values.loki.port }}/loki/api/v1/push
  {{- end }}
  prometheus:
    endpoint: 0.0.0.0:{{ .Values.otelCollector.metricsPort }}

extensions:
  health_check:
    endpoint: 0.0.0.0:{{ .Values.otelCollector.healthCheckPort }}

service:
  extensions: [health_check]
  telemetry:
    metrics:
      address: 0.0.0.0:8888
  pipelines:
    {{- if .Values.tempo.enabled }}
    traces:
      receivers: [otlp]
      processors: [memory_limiter, batch]
      exporters: [otlp/tempo]
    {{- end }}
    metrics:
      receivers: [otlp]
      processors: [memory_limiter, batch]
      exporters: [prometheus]
    {{- if .Values.loki.enabled }}
    logs:
      receivers: [otlp]
      processors: [memory_limiter, batch]
      exporters: [loki]
    {{- end }}
{{- end }}
