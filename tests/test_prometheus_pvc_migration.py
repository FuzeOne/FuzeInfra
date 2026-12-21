"""Prometheus has exactly one managed TSDB claim and one active Longhorn volume.

The fresh v3 claim is pinned to the active Longhorn volume. Older recovery data is
removed through the approved cleanup workflow, not rendered as additional claims.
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
         "-f", str(CONTABO_VALUES),
         "--set", "observability.nestedApplications.renderLegacyComponents=true"],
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


def test_only_one_prometheus_claim_and_longhorn_volume_are_declared(rendered_chart, prometheus_values):
    assert [d for d in rendered_chart if d["kind"] == "PersistentVolumeClaim"
            and d["metadata"]["name"].startswith("fuzeinfra-prometheus-data")] == [
        _by(rendered_chart, "PersistentVolumeClaim", prometheus_values["pvcName"])
    ]
    pv = _by(rendered_chart, "PersistentVolume", prometheus_values["activeVolumeName"])
    assert pv["spec"]["csi"]["volumeHandle"] == prometheus_values["activeVolumeName"]
    assert pv["spec"]["capacity"]["storage"] == prometheus_values["pvCapacity"]
    assert pv["spec"]["claimRef"]["name"] == prometheus_values["pvcName"]
    assert not {"fuzeinfra-prometheus-data-v2", "fuzeinfra-prometheus-data"} & {
        d["metadata"]["name"] for d in rendered_chart if d["kind"] == "PersistentVolumeClaim"
    }


def test_backup_cronjob_follows_the_active_claim(rendered_chart, prometheus_values):
    values = yaml.safe_load(CONTABO_VALUES.read_text())
    enabled = values["backups"]["enabled"] and values["backups"]["volumes"]["prometheus"]["enabled"]
    jobs = [d for d in rendered_chart if d["kind"] == "CronJob"
            and d["metadata"]["name"] == "fuzeinfra-backup-prometheus"]
    if not enabled:
        # Contabo uses Longhorn RecurringJobs for this PVC; the in-chart
        # snapshot CronJob is intentionally disabled to avoid a duplicate path.
        assert jobs == []
        return
    job = jobs[0]
    vols = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["volumes"]
    claims = {v["persistentVolumeClaim"]["claimName"] for v in vols if "persistentVolumeClaim" in v}
    assert claims == {prometheus_values["pvcName"]}
