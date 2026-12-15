"""Prometheus' TSDB claim: one source of truth, retired claims kept, backup follows.

2026-10-14: fuzeinfra-prometheus-data had a corrupt ext4 that kubelet's mount-time
fsck could not repair, wedging the pod and Argo's sync. The fix is a fresh claim
(`prometheus.pvcName`) with the damaged one kept in `prometheus.retiredPvcs`.
Offline: helm template only.
"""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[1] / "helm" / "fuzeinfra"
CONTABO_VALUES = CHART / "values-contabo.yaml"

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed")


@pytest.fixture(scope="module")
def prometheus_values():
    return yaml.safe_load(CONTABO_VALUES.read_text())["prometheus"]


@pytest.fixture(scope="module")
def rendered_chart():
    out = subprocess.run(
        ["helm", "template", "fuzeinfra", str(CHART), "--namespace", "fuzeinfra",
         "-f", str(CONTABO_VALUES)],
        capture_output=True, text=True, check=True).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def _by(docs, kind, name):
    return next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)


def test_deployment_mounts_the_active_claim(rendered_chart, prometheus_values):
    dep = _by(rendered_chart, "Deployment", "fuzeinfra-prometheus")
    vols = {v["name"]: v for v in dep["spec"]["template"]["spec"]["volumes"]}
    claim = vols["data"]["persistentVolumeClaim"]["claimName"]
    assert claim == prometheus_values["pvcName"]
    _by(rendered_chart, "PersistentVolumeClaim", claim)


def test_previous_claims_are_kept_and_never_mounted(rendered_chart, prometheus_values):
    previous_claims = set(prometheus_values["retiredPvcs"])
    recovery = prometheus_values.get("recoveryVolume")
    if recovery:
        previous_claims.add(recovery["originalClaim"])

    for name in previous_claims:
        pvc = _by(rendered_chart, "PersistentVolumeClaim", name)
        ann = pvc["metadata"]["annotations"]
        assert ann["argocd.argoproj.io/sync-options"] == "Prune=false"
        assert ann["helm.sh/resource-policy"] == "keep"

    for doc in rendered_chart:
        spec = doc.get("spec", {})
        if doc["kind"] == "CronJob":
            spec = spec["jobTemplate"]["spec"]
        pod_spec = spec.get("template", {}).get("spec", {})
        for volume in pod_spec.get("volumes", []):
            claim = volume.get("persistentVolumeClaim", {}).get("claimName")
            assert claim not in previous_claims, f"{doc['metadata']['name']} mounts {claim}"


def test_backup_cronjob_follows_the_active_claim(rendered_chart, prometheus_values):
    job = _by(rendered_chart, "CronJob", "fuzeinfra-backup-prometheus")
    vols = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["volumes"]
    claims = {v["persistentVolumeClaim"]["claimName"] for v in vols if "persistentVolumeClaim" in v}
    assert claims == {prometheus_values["pvcName"]}


def test_retired_claims_do_not_follow_the_active_size(rendered_chart, prometheus_values):
    """Increasing the active TSDB capacity must not expand the retired claims."""
    active = _by(rendered_chart, "PersistentVolumeClaim", prometheus_values["pvcName"])
    assert active["spec"]["resources"]["requests"]["storage"] == prometheus_values["storage"]
    for name in prometheus_values["retiredPvcs"]:
        retired = _by(rendered_chart, "PersistentVolumeClaim", name)
        assert retired["spec"]["resources"]["requests"]["storage"] == "20Gi"
