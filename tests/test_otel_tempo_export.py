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


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed")
def test_rendered_exporter_has_timeout_retry_and_queue():
    out = subprocess.run(
        ["helm", "template", "fuzeinfra", str(CHART), "-f", str(CHART / "values-contabo.yaml")],
        check=True, capture_output=True, text=True,
    ).stdout
    cfg = None
    for doc in yaml.safe_load_all(out):
        if doc and doc.get("kind") == "ConfigMap" and "otel-collector" in doc["metadata"]["name"]:
            for v in doc.get("data", {}).values():
                parsed = yaml.safe_load(v)
                if isinstance(parsed, dict) and "exporters" in parsed:
                    cfg = parsed
    assert cfg is not None, "otel-collector config not rendered"
    tempo = cfg["exporters"]["otlp/tempo"]
    assert _seconds(tempo["timeout"]) >= 30
    assert tempo["retry_on_failure"]["enabled"] is True
    assert tempo["sending_queue"]["enabled"] is True
