"""Invariants for the fuze-products monorepo's CI infrastructure.

* argocd/applications/arc-runners.yaml registers an org-scoped `fuze-products`
  scale set whose runner group is declared in runners/arc/org-runner-groups.json
  (the group restricts the set to the monorepo; without it the listener cannot
  register).
* deploy/nx-cache/ stays cluster-internal and secret-free in Git: FuzeInfra is a
  PUBLIC repo, so no plaintext Secret, no Ingress/NodePort/LoadBalancer, and every
  image pinned by digest.

Offline: parses committed manifests only.
"""

import json
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).parents[1]
ARC_APPS = ROOT / "argocd" / "applications" / "arc-runners.yaml"
GROUPS = ROOT / "runners" / "arc" / "org-runner-groups.json"
NX_DIR = ROOT / "deploy" / "nx-cache"
NX_APP = ROOT / "argocd" / "applications" / "nx-cache.yaml"
PROJECT = ROOT / "argocd" / "projects" / "fuzeinfra.yaml"


def _docs(path):
    return [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d]


def _params(app):
    src = next(s for s in app["spec"]["sources"] if s.get("chart"))
    return {p["name"]: p["value"] for p in src["helm"]["parameters"]}


@pytest.fixture(scope="module")
def fuze_products_app():
    apps = [a for a in _docs(ARC_APPS) if a["metadata"]["name"] == "arc-runners-fuze-products"]
    assert len(apps) == 1, "exactly one arc-runners-fuze-products Application"
    return apps[0]


def test_fuze_products_scale_set_is_org_scoped(fuze_products_app):
    p = _params(fuze_products_app)
    assert p["runnerScaleSetName"] == "fuze-products"
    assert p["githubConfigUrl"] == "https://github.com/FuzeOne"
    assert p["githubConfigSecret"] == "arc-fuzeone-org-runners"
    assert int(p["minRunners"]) in (0, 1)
    assert int(p["maxRunners"]) >= int(p["minRunners"])


def test_fuze_products_runner_group_is_declared_for_the_monorepo(fuze_products_app):
    group = _params(fuze_products_app)["runnerGroup"]
    cfg = json.loads(GROUPS.read_text(encoding="utf-8"))
    assert cfg["org"] == "FuzeOne"
    assert group in cfg["groups"], "runner group must be ensured by arc-org-runner-group.yml"
    assert "fuze-products" in cfg["groups"][group]["repos"]
    assert "fuze-products" in cfg["groups"][group]["scale_sets"]


def test_runner_groups_file_does_not_claim_the_hand_managed_groups():
    cfg = json.loads(GROUPS.read_text(encoding="utf-8"))
    assert not {"high-priority-runner", "low-priority-runner"} & set(cfg["groups"])


def _nx_docs():
    out = []
    for f in sorted(NX_DIR.glob("*.yaml")):
        out.extend((f.name, d) for d in _docs(f))
    return out


def test_nx_cache_commits_no_plaintext_secret():
    kinds = {d["kind"] for _, d in _nx_docs()}
    assert "Secret" not in kinds
    assert "SealedSecret" in kinds


def test_nx_cache_is_cluster_internal():
    for name, d in _nx_docs():
        assert d["kind"] not in ("Ingress", "IngressRoute"), name
        if d["kind"] == "Service":
            assert d["spec"].get("type", "ClusterIP") == "ClusterIP", name


def test_nx_cache_images_are_pinned_by_digest():
    for name, d in _nx_docs():
        spec = d.get("spec", {})
        pod = spec.get("template", {}).get("spec")
        if not pod:
            continue
        for c in pod.get("containers", []) + pod.get("initContainers", []):
            assert "@sha256:" in c["image"], f"{name}: {c['image']} not digest-pinned"
            assert ":latest" not in c["image"], name


def test_nx_cache_namespace_is_an_allowed_destination():
    app = _docs(NX_APP)[0]
    assert app["spec"]["project"] == "fuzeinfra"
    ns = app["spec"]["destination"]["namespace"]
    project = _docs(PROJECT)[0]
    assert ns in {d["namespace"] for d in project["spec"]["destinations"]}


def test_nx_cache_server_admits_the_runner_namespace():
    pols = {d["metadata"]["name"]: d for _, d in _nx_docs() if d["kind"] == "NetworkPolicy"}
    sources = pols["nx-cache-server-ingress"]["spec"]["ingress"][0]["from"]
    names = {s.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name")
             for s in sources}
    assert "arc-runners" in names
