"""Guard: no sticky-session / session-affinity config anywhere on the edge path.

Authority: docs/design/realtime-messaging-and-edge-hardening.md section 4.2 and
AC7.8 -- WebSocket-only transport (long-polling disabled) means the upgrade is one
request, so the platform ships NO Traefik sticky service, NO IngressRoute sticky
cookie and NO Service.spec.sessionAffinity. keepalived/VRRP fronts only the k3s API
(6443); ingress is Cloudflare Tunnel -> Traefik ClusterIP, so no VRRP address is on
a browser WebSocket path.

If a genuine affinity need appears, amend the design record first, then this test.
Offline; the helm render is skipped when helm is absent.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
CHART = REPO / "helm" / "fuzeinfra"
OVERLAYS = ["values.yaml", "values-local.yaml", "values-aws.yaml", "values-contabo.yaml"]

STICKY_ANNOTATION = re.compile(
    r"traefik\.ingress\.kubernetes\.io/service\.sticky|"
    r"nginx\.ingress\.kubernetes\.io/(affinity|session-cookie)", re.I
)
STICKY_TEXT = re.compile(r"\bsticky\b|sessionAffinity\s*:\s*ClientIP", re.I)

EDGE_FILES = (
    [REPO / "argocd" / "cluster-bootstrap" / "traefik-clusterip.yaml",
     REPO / "terraform" / "contabo" / "provisioning.tf"]
    + sorted((CHART / "templates").glob("*.yaml"))
    + [CHART / name for name in OVERLAYS]
)


def _walk(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k, v
            yield from _walk(v)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


@pytest.mark.parametrize("path", EDGE_FILES, ids=lambda p: str(p.relative_to(REPO)))
def test_no_sticky_config_in_edge_sources(path):
    text = path.read_text(encoding="utf-8")
    # Comments may explain the prohibition; only code lines count.
    code = "\n".join(
        ln for ln in text.splitlines() if not ln.lstrip().startswith(("#", "//"))
    )
    code = re.sub(r"\{\{-?\s*/\*.*?\*/\s*-?\}\}", "", code, flags=re.S)
    assert not STICKY_ANNOTATION.search(code), f"{path.name}: sticky annotation (AC7.8)"
    assert not STICKY_TEXT.search(code), f"{path.name}: sticky/sessionAffinity (AC7.8)"


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed")
@pytest.mark.parametrize("overlay", OVERLAYS)
def test_rendered_chart_has_no_affinity(overlay):
    cmd = ["helm", "template", "fuzeinfra", str(CHART), "-n", "fuzeinfra"]
    if overlay != "values.yaml":
        cmd += ["-f", str(CHART / overlay)]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    for doc in filter(None, yaml.safe_load_all(out)):
        name = f"{doc.get('kind')}/{doc.get('metadata', {}).get('name')}"
        for ann in (doc.get("metadata", {}).get("annotations") or {}):
            assert not STICKY_ANNOTATION.search(ann), f"{overlay}: {name} {ann}"
        for key, val in _walk(doc):
            assert key != "sticky", f"{overlay}: {name} has a sticky block"
            if key == "sessionAffinity":
                assert val in (None, "None"), f"{overlay}: {name} sessionAffinity={val}"


def test_ingress_is_tunnel_only_and_traefik_ha_preserved():
    """The premise of 'no sticky needed': ClusterIP Traefik, 2 replicas, PDB."""
    doc = yaml.safe_load(
        (REPO / "argocd/cluster-bootstrap/traefik-clusterip.yaml").read_text()
    )
    vals = yaml.safe_load(doc["spec"]["valuesContent"])
    assert vals["service"]["spec"]["type"] == "ClusterIP"
    assert vals["deployment"]["replicas"] >= 2
    assert vals["podDisruptionBudget"]["enabled"] is True


def test_vrrp_is_api_only():
    """keepalived templates must not reference ingress/Traefik: VIP is k3s API only."""
    for name in ("api-vip-keepalived.yaml", "api-vip-keepalived-config.yaml"):
        text = (CHART / "templates" / name).read_text(encoding="utf-8").lower()
        assert "traefik" not in text and "websocket" not in text, name


def test_doc_cites_the_decision_record():
    doc = (REPO / "docs/consuming-repos/REALTIME_WEBSOCKET_INGRESS.md").read_text()
    assert "AC7.8" in doc and "realtime-messaging-and-edge-hardening.md" in doc
