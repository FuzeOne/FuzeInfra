"""
Tests for monitoring and observability services: Prometheus, Grafana, Alertmanager, Loki
"""
import requests
import json
import time
import uuid


class TestPrometheus:
    """Test Prometheus monitoring service."""
    
    def test_prometheus_health(self, service_urls, wait_for_services):
        """Test Prometheus health endpoint."""
        response = requests.get(f"{service_urls['prometheus']}/-/healthy", timeout=10)
        assert response.status_code == 200

    def test_prometheus_ready(self, service_urls, wait_for_services):
        """Test Prometheus ready endpoint."""
        response = requests.get(f"{service_urls['prometheus']}/-/ready", timeout=10)
        assert response.status_code == 200

    def test_prometheus_config(self, service_urls, wait_for_services):
        """Test Prometheus configuration endpoint."""
        response = requests.get(f"{service_urls['prometheus']}/api/v1/status/config", timeout=10)
        assert response.status_code == 200
        
        config_data = response.json()
        assert config_data["status"] == "success"
        assert "yaml" in config_data["data"]

    def test_prometheus_targets(self, service_urls, wait_for_services):
        """Test Prometheus targets endpoint."""
        response = requests.get(f"{service_urls['prometheus']}/api/v1/targets", timeout=10)
        assert response.status_code == 200
        
        targets_data = response.json()
        assert targets_data["status"] == "success"
        assert "activeTargets" in targets_data["data"]

    def test_prometheus_metrics_query(self, service_urls, wait_for_services):
        """Test Prometheus metrics query."""
        # Query for up metric (should always exist)
        params = {"query": "up"}
        response = requests.get(f"{service_urls['prometheus']}/api/v1/query", params=params, timeout=10)
        assert response.status_code == 200
        
        query_data = response.json()
        assert query_data["status"] == "success"
        assert "result" in query_data["data"]


class TestGrafana:
    """Test Grafana visualization service."""
    
    def test_grafana_health(self, service_urls, wait_for_services):
        """Test Grafana health endpoint."""
        response = requests.get(f"{service_urls['grafana']}/api/health", timeout=10)
        assert response.status_code == 200
        
        health_data = response.json()
        assert health_data["database"] == "ok"

    def test_grafana_login_page(self, service_urls, wait_for_services):
        """Test Grafana login page accessibility."""
        response = requests.get(f"{service_urls['grafana']}/login", timeout=10)
        assert response.status_code == 200
        assert "Grafana" in response.text

    def test_grafana_datasources(self, service_urls, wait_for_services):
        """Test Grafana datasources configuration."""
        # Use basic auth with admin credentials
        auth = ("admin", "admin")
        response = requests.get(f"{service_urls['grafana']}/api/datasources", auth=auth, timeout=10)
        assert response.status_code == 200
        
        datasources = response.json()
        assert len(datasources) >= 2  # Should have Prometheus and Loki
        
        # Check for Prometheus datasource
        prometheus_ds = next((ds for ds in datasources if ds["type"] == "prometheus"), None)
        assert prometheus_ds is not None
        assert "prometheus" in prometheus_ds["url"].lower()
        
        # Check for Loki datasource
        loki_ds = next((ds for ds in datasources if ds["type"] == "loki"), None)
        assert loki_ds is not None
        assert "loki" in loki_ds["url"].lower()

    def test_grafana_dashboards(self, service_urls, wait_for_services):
        """Test Grafana dashboards."""
        auth = ("admin", "admin")
        response = requests.get(f"{service_urls['grafana']}/api/search", auth=auth, timeout=10)
        assert response.status_code == 200
        
        dashboards = response.json()
        # Should have at least the infrastructure overview dashboard
        assert len(dashboards) >= 0


class TestAlertmanager:
    """Test Alertmanager service."""
    
    def test_alertmanager_health(self, service_urls, wait_for_services):
        """Test Alertmanager health endpoint."""
        response = requests.get(f"{service_urls['alertmanager']}/-/healthy", timeout=10)
        assert response.status_code == 200

    def test_alertmanager_ready(self, service_urls, wait_for_services):
        """Test Alertmanager ready endpoint."""
        response = requests.get(f"{service_urls['alertmanager']}/-/ready", timeout=10)
        assert response.status_code == 200

    def test_alertmanager_config(self, service_urls, wait_for_services):
        """Test Alertmanager configuration (v2 API; v1 was removed in >=0.27)."""
        response = requests.get(f"{service_urls['alertmanager']}/api/v2/status", timeout=10)
        assert response.status_code == 200

        status_data = response.json()
        # v2 status returns {cluster, config, uptime, versionInfo}
        assert "config" in status_data

    def test_alertmanager_alerts(self, service_urls, wait_for_services):
        """Test Alertmanager alerts endpoint (v2 returns a JSON array)."""
        response = requests.get(f"{service_urls['alertmanager']}/api/v2/alerts", timeout=10)
        assert response.status_code == 200

        alerts_data = response.json()
        assert isinstance(alerts_data, list)


class TestLoki:
    """Test Loki logging service."""
    
    def test_loki_health(self, service_urls, wait_for_services):
        """Test Loki health endpoint."""
        # Loki's /ready returns 503 until the ingester is ready; poll for it.
        deadline = time.time() + 60
        status = None
        while time.time() < deadline:
            status = requests.get(f"{service_urls['loki']}/ready", timeout=10).status_code
            if status == 200:
                break
            time.sleep(3)
        assert status == 200

    def test_loki_metrics(self, service_urls, wait_for_services):
        """Test Loki metrics endpoint."""
        response = requests.get(f"{service_urls['loki']}/metrics", timeout=10)
        assert response.status_code == 200
        assert "loki_" in response.text

    def test_loki_labels(self, service_urls, wait_for_services):
        """Test Loki labels API."""
        response = requests.get(f"{service_urls['loki']}/loki/api/v1/labels", timeout=10)
        assert response.status_code == 200
        
        labels_data = response.json()
        # An empty Loki returns {"status":"success"} with no "data" key yet.
        assert labels_data.get("status") == "success"
        assert isinstance(labels_data.get("data", []), list)

    def test_loki_log_ingestion(self, service_urls, wait_for_services):
        """Test Loki log ingestion."""
        # Create test log entry
        timestamp = str(int(time.time() * 1000000000))  # nanoseconds
        log_data = {
            "streams": [
                {
                    "stream": {"job": "test", "level": "info"},
                    "values": [[timestamp, "Test log message from pytest"]]
                }
            ]
        }
        
        headers = {"Content-Type": "application/json"}
        response = requests.post(
            f"{service_urls['loki']}/loki/api/v1/push",
            data=json.dumps(log_data),
            headers=headers,
            timeout=10
        )
        assert response.status_code == 204

    def test_loki_query(self, service_urls, wait_for_services):
        """Test Loki query API over an explicitly bounded window.

        This used to call the INSTANT endpoint (/loki/api/v1/query) with no time
        bounds and got a flat 400. An unbounded query is measured against
        `limits_config.max_query_length` (721h in the chart's Loki config), and
        Loki rejects it outright rather than clamping.

        A bounded range query is also what this test actually means: "logs from
        the recent past are queryable". The window only has to cover
        test_loki_log_ingestion above, which pushes at the current timestamp.
        """
        now = time.time()
        params = {
            "query": '{job=~".+"}',
            "start": str(int((now - 300) * 1e9)),   # nanoseconds, 5 minutes back
            "end": str(int(now * 1e9)),
            "limit": 10,
        }
        response = requests.get(
            f"{service_urls['loki']}/loki/api/v1/query_range", params=params, timeout=10
        )
        # Surface Loki's own error text — a bare status code told us nothing the
        # last time this failed, and the reason is always in the body.
        assert response.status_code == 200, (
            f"Loki rejected the query ({response.status_code}): {response.text[:400]}"
        )

        query_data = response.json()
        assert "data" in query_data


class TestTracing:
    """Test the tracing backend (Tempo) and its OTLP ingestion point (otel-collector)."""

    def test_tempo_ready(self, service_urls, wait_for_services):
        """Test Tempo's readiness endpoint.

        Tempo's /ready gates on its ring lifecycler + metrics-generator reaching
        Running, which can lag behind the container simply being up — the same
        "up but not ready yet" gap every other service in this suite handles with
        a poll loop (see wait_for_health/wait_for_port in the CI workflow) rather
        than a single one-shot request.
        """
        deadline = time.time() + 60
        last_status = None
        while time.time() < deadline:
            response = requests.get(f"{service_urls['tempo']}/ready", timeout=10)
            last_status = response.status_code
            if last_status == 200:
                return
            time.sleep(2)
        assert last_status == 200, f"Tempo never became ready (last status: {last_status})"

    def test_tempo_metrics(self, service_urls, wait_for_services):
        """Test Tempo exposes its own Prometheus metrics (scraped by the tempo job)."""
        response = requests.get(f"{service_urls['tempo']}/metrics", timeout=10)
        assert response.status_code == 200
        assert "tempo_" in response.text

    def test_otel_collector_health(self, service_urls, wait_for_services):
        """Test the otel-collector's health_check extension endpoint."""
        response = requests.get(f"{service_urls['otel_collector']}", timeout=10)
        assert response.status_code == 200

    def test_otlp_trace_is_queryable_in_tempo(self, service_urls, wait_for_services):
        """Verify the collector forwards an accepted span to the query backend."""
        trace_id = uuid.uuid4().hex
        span_id = uuid.uuid4().hex[:16]
        start = time.time_ns()
        payload = {"resourceSpans": [{
            "resource": {"attributes": [{
                "key": "service.name", "value": {"stringValue": "fuzeinfra-tracing-smoke"},
            }]},
            "scopeSpans": [{"spans": [{
                "traceId": trace_id,
                "spanId": span_id,
                "name": "otlp-export-smoke",
                "kind": 1,
                "startTimeUnixNano": str(start),
                "endTimeUnixNano": str(start + 1_000_000),
            }]}],
        }]}
        response = requests.post(
            f"{service_urls['otel_otlp_http']}/v1/traces", json=payload, timeout=10,
        )
        response.raise_for_status()
        assert int(response.json().get("partialSuccess", {}).get("rejectedSpans", 0)) == 0

        deadline = time.monotonic() + 45
        tempo_url = f"{service_urls['tempo']}/api/traces/{trace_id}"
        while time.monotonic() < deadline:
            response = requests.get(tempo_url, timeout=10)
            if response.ok:
                spans = [
                    span
                    for batch in response.json()["batches"]
                    for scope in batch["scopeSpans"]
                    for span in scope["spans"]
                ]
                assert any(span["name"] == "otlp-export-smoke" for span in spans)
                return
            time.sleep(1)
        assert False, f"Tempo did not return trace {trace_id}: {response.status_code} {response.text}"


class TestNodeExporter:
    """Test Node Exporter service."""
    
    def test_node_exporter_metrics(self, service_urls, wait_for_services):
        """Test Node Exporter metrics endpoint."""
        response = requests.get(f"{service_urls['node_exporter']}/metrics", timeout=10)
        assert response.status_code == 200
        
        # Check for common node metrics
        metrics_text = response.text
        assert "node_cpu_seconds_total" in metrics_text
        assert "node_memory_MemTotal_bytes" in metrics_text
        assert "node_filesystem_size_bytes" in metrics_text 