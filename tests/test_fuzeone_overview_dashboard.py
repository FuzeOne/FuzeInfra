"""Guards for the org-level FuzeOne Overview dashboard (offline, no cluster).

Asserts: datasources are template variables or the real provisioned uids, every
metric the queries use is one the platform actually produces (Tempo
metrics-generator span-metrics/service-graphs, otel-collector self-metrics),
the dashboard is wired into the chart in BOTH places (ConfigMap list + Grafana
projected volume), both dashboard directories carry an identical copy, and no
table panel uses the pre-v13 `custom.displayMode`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CHART = REPO_ROOT / "helm" / "fuzeinfra"
HELM_JSON = CHART / "dashboards" / "fuzeone-overview.json"
MON_JSON = REPO_ROOT / "monitoring" / "grafana" / "dashboards" / "fuzeone-overview.json"
NAME = "fuzeone-overview"

REAL_UIDS = {"fuzeinfra-prometheus", "fuzeinfra-loki", "fuzeinfra-tempo"}
#: Metric families that exist: Tempo span-metrics + service-graphs (generator is
#: configured in templates/tracing.yaml) and otel-collector self-metrics
#: (scraped by the `otel-collector` job).
ALLOWED_METRIC = re.compile(
    r"^(traces_spanmetrics_(calls_total|latency_bucket)"
    r"|traces_service_graph_request_total"
    r"|otelcol_(receiver_(accepted|refused)_(spans|log_records|metric_points)"
    r"|exporter_(send_failed|enqueue_failed)_(spans|log_records|metric_points)))$"
)


def _load():
    return json.loads(HELM_JSON.read_text())


def _panels(d):
    for p in d["panels"]:
        yield p
        yield from p.get("panels", [])


def test_copies_identical():
    assert HELM_JSON.read_text() == MON_JSON.read_text()


def test_datasources_are_variables_or_real_uids():
    d = _load()
    var_names = {v["name"] for v in d["templating"]["list"] if v["type"] == "datasource"}
    assert {"prometheus_datasource", "loki_datasource", "tempo_datasource"} <= var_names
    for p in _panels(d):
        dss = [p.get("datasource")] + [t.get("datasource") for t in p.get("targets", [])]
        for ds in filter(None, dss):
            uid = ds["uid"]
            if uid.startswith("${"):
                assert uid[2:-1] in var_names, uid
            else:
                assert uid in REAL_UIDS, uid


def test_template_variables_present_and_used():
    d = _load()
    names = {v["name"] for v in d["templating"]["list"]}
    assert {"service", "namespace"} <= names
    blob = json.dumps(d["panels"])
    assert "$service" in blob and "$namespace" in blob


def test_prometheus_queries_use_real_metrics():
    d = _load()
    seen = set()
    for p in _panels(d):
        if (p.get("datasource") or {}).get("type") != "prometheus":
            continue
        for t in p["targets"]:
            for m in re.findall(r"\b((?:traces|otelcol)_[a-z_]+)", t["expr"]):
                assert ALLOWED_METRIC.match(m), f"{p['title']}: unknown metric {m}"
                seen.add(m)
    assert "traces_spanmetrics_calls_total" in seen
    assert "traces_spanmetrics_latency_bucket" in seen
    # variable query must use the same label the generator emits
    svc = next(v for v in d["templating"]["list"] if v["name"] == "service")
    assert svc["query"] == "label_values(traces_spanmetrics_calls_total, service)"


def test_span_metrics_generator_is_configured_in_chart():
    tracing = (CHART / "templates" / "tracing.yaml").read_text()
    assert "span-metrics" in tracing and "service-graphs" in tracing


def test_no_legacy_table_displaymode():
    for p in _panels(_load()):
        if p["type"] == "table":
            assert "displayMode" not in p.get("fieldConfig", {}).get("defaults", {}).get("custom", {})


def test_schema_and_uid():
    d = _load()
    assert d["schemaVersion"] >= 39
    assert d["uid"] == "fuzeone-overview"
    ids = [p["id"] for p in _panels(d)]
    assert len(ids) == len(set(ids))


def test_wired_into_chart():
    dash = (CHART / "templates" / "grafana-dashboards.yaml").read_text()
    mon = (CHART / "templates" / "monitoring.yaml").read_text()
    assert 'Files.Glob "dashboards/**.json"' in dash
    assert 'Files.Glob $folder.source' in mon
    assert (CHART / "dashboards" / "fuzeone-overview.json").is_file()
