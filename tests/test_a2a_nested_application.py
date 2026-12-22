"""Nested A2A component switches must control each workload's resources."""

import subprocess
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "helm/fuzeinfra-a2a"
FUZEINFRA = ROOT / "helm/fuzeinfra"


def _render(*extra: str) -> list[dict]:
    result = subprocess.run(
        [
            "helm", "template", "fuzeinfra", str(CHART), "--namespace", "fuzeinfra",
            "-f", str(FUZEINFRA / "values.yaml"),
            "-f", str(FUZEINFRA / "values-contabo.yaml"),
            "-f", str(CHART / "values-contabo.yaml"),
            "--set-file", f"a2aGateway.code={FUZEINFRA / 'files/a2a-gateway/gateway.mjs'}",
            "--set-file", f"a2aRelay.code={FUZEINFRA / 'files/a2a-relay/relay.py'}",
            *extra,
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def test_each_component_enable_flag_controls_its_resources() -> None:
    docs = _render("--set", "a2aGateway.enabled=false")
    gateway = {"a2a-gateway", "a2a-gateway-code", "fuzeinfra-a2a-gateway"}
    assert not gateway.intersection(doc["metadata"]["name"] for doc in docs)
    assert {"a2a-relay", "a2a-relay-code", "fuzeinfra-a2a-relay"}.issubset(
        {doc["metadata"]["name"] for doc in docs}
    )

    docs = _render("--set", "a2aRelay.enabled=false")
    relay = {"a2a-relay", "a2a-relay-code", "fuzeinfra-a2a-relay"}
    assert not relay.intersection(doc["metadata"]["name"] for doc in docs)
    assert {"a2a-gateway", "a2a-gateway-code", "fuzeinfra-a2a-gateway"}.issubset(
        {doc["metadata"]["name"] for doc in docs}
    )
