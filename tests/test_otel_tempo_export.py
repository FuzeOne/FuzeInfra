"""The otel-collector -> Tempo exporter must outlast Tempo's block-completion stall.

Tempo stalls ingest for ~20s while completing a block on its Longhorn disk
(prod, 2026-12-08). With the exporter's 5s default every flush produced
DeadlineExceeded export failures, so the timeout is pinned above that stall.
"""
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "helm" / "fuzeinfra"


def _seconds(v: str) -> int:
    v = str(v)
    assert v.endswith("s"), v
    return int(v[:-1])


def test_values_timeout_exceeds_observed_tempo_stall():
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    exp = values["otelCollector"]["tempoExport"]
    assert _seconds(exp["timeout"]) >= 30
    assert _seconds(exp["retryMaxElapsed"]) > _seconds(exp["timeout"])
    assert int(exp["queueSize"]) > 0


@pytest.fixture
def render_prod_chart():
    if shutil.which("helm") is None:
        pytest.skip("helm not installed")

    def render(*options):
        out = subprocess.run(
            ["helm", "template", "fuzeinfra", str(CHART), "--namespace", "fuzeinfra",
             "-f", str(CHART / "values-contabo.yaml"),
             "--set", "observability.nestedApplications.renderLegacyComponents=true",
             *options],
            check=True, capture_output=True, text=True,
        ).stdout
        return {(doc["kind"], doc["metadata"]["name"]): doc
                for doc in yaml.safe_load_all(out) if doc}

    return render


def test_rendered_exporter_has_timeout_retry_and_queue(render_prod_chart):
    chart = render_prod_chart()
    config_map = chart["ConfigMap", "fuzeinfra-otel-collector-config"]
    config = yaml.safe_load(config_map["data"]["otel-collector-config.yaml"])
    tempo = config["exporters"]["otlp/tempo"]
    assert _seconds(tempo["timeout"]) >= 30
    assert tempo["retry_on_failure"]["enabled"] is True
    assert tempo["sending_queue"]["enabled"] is True


def test_collector_config_change_rolls_pods(render_prod_chart):
    deployment = ("Deployment", "fuzeinfra-otel-collector")
    before = render_prod_chart()[deployment]["spec"]
    after = render_prod_chart("--set", "otelCollector.tempoExport.timeout=45s")[deployment]["spec"]
    annotation = "checksum/otel-collector-config"
    assert before["template"]["metadata"]["annotations"][annotation] != (
        after["template"]["metadata"]["annotations"][annotation]
    )
    assert before["replicas"] == 2
    assert before["strategy"]["rollingUpdate"]["maxUnavailable"] == 0


def test_prometheus_discovers_both_collector_ports(render_prod_chart):
    chart = render_prod_chart()
    prometheus = chart["ConfigMap", "fuzeinfra-prometheus-config"]
    jobs = {job["job_name"]: job
            for job in yaml.safe_load(prometheus["data"]["prometheus.yml"])["scrape_configs"]}
    for job_name, port in (("otel-collector", "self-metrics"), ("otel-collector-exported", "metrics")):
        job = jobs[job_name]
        assert job["kubernetes_sd_configs"] == [{
            "role": "endpoints", "namespaces": {"names": ["fuzeinfra"]},
        }]
        assert job["relabel_configs"][0]["regex"] == f"fuzeinfra-otel-collector;{port};true"


def test_distributed_tempo_switch_keeps_legacy_queries_available(render_prod_chart):
    chart = render_prod_chart("--set", "tempo.distributed.enabled=true")
    config = yaml.safe_load(chart["ConfigMap", "fuzeinfra-otel-collector-config"]["data"][
        "otel-collector-config.yaml"
    ])
    assert config["exporters"]["otlp/tempo"]["endpoint"] == "fuzeinfra-tempo-ha-distributor:4317"

    grafana = yaml.safe_load(chart["ConfigMap", "fuzeinfra-grafana-datasources"]["data"][
        "datasources.yaml"
    ])
    urls = {datasource["uid"]: datasource["url"] for datasource in grafana["datasources"]}
    assert urls["fuzeinfra-tempo"] == "http://fuzeinfra-tempo-ha-query-frontend:3200"
    assert urls["fuzeinfra-tempo-legacy"] == "http://fuzeinfra-tempo:3200"
    assert ("PersistentVolumeClaim", "fuzeinfra-tempo-data") in chart
