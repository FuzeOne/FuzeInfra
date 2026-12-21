"""Check dashboard discovery, folder mounts and GitHub dashboard metrics."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "helm" / "fuzeinfra"


@pytest.fixture(scope="module")
def rendered():
    if not shutil.which("helm"):
        pytest.skip("helm is required")
    result = subprocess.run(
        ["helm", "template", "fuzeinfra", str(CHART), "-n", "fuzeinfra",
         "-f", str(CHART / "values-contabo.yaml"),
         "--set", "observability.nestedApplications.renderLegacyComponents=true"],
        check=True, capture_output=True, text=True,
    )
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def test_dashboard_files_are_mounted_once(rendered):
    configmaps = {
        doc["metadata"]["name"]: doc for doc in rendered
        if doc["kind"] == "ConfigMap"
    }
    grafana = next(doc for doc in rendered if doc["kind"] == "StatefulSet"
                   and doc["metadata"]["name"] == "fuzeinfra-grafana")
    volumes = grafana["spec"]["template"]["spec"]["volumes"]
    mounted = {}
    for volume in volumes:
        if not volume["name"].startswith("dashboards-"):
            continue
        for source in volume["projected"]["sources"]:
            name = source["configMap"]["name"]
            dashboard = json.loads(next(iter(configmaps[name]["data"].values())))
            assert dashboard["uid"] not in mounted
            assert len(dashboard["uid"]) <= 40
            mounted[dashboard["uid"]] = volume["name"]
    for path in (CHART / "dashboards").rglob("*.json"):
        assert json.loads(path.read_text())["uid"] in mounted
    assert mounted["fuzeinfra-k8s-cluster"] == "dashboards-cluster-observability"
    assert mounted["fuzeinfra-selfheal-loop"] == "dashboards-fuzeinfra"
    assert mounted["github-actions-operations"] == "dashboards-github-operations"
    assert mounted["fuzeone-overview"] == "dashboards-overview"
    assert sum(folder == "dashboards-fuzeinfra" for folder in mounted.values()) > 20


def test_external_discovery_is_enabled(rendered):
    provisioning = next(doc for doc in rendered if doc["kind"] == "ConfigMap"
                        and doc["metadata"]["name"] == "fuzeinfra-grafana-dashboard-provisioning")
    providers = yaml.safe_load(provisioning["data"]["dashboards.yaml"])["providers"]
    discovered = next(provider for provider in providers if provider["name"] == "discovered")
    assert "folder" not in discovered and "folderUid" not in discovered
    assert discovered["options"]["foldersFromFilesStructure"]
    grafana = next(doc for doc in rendered if doc["kind"] == "StatefulSet"
                   and doc["metadata"]["name"] == "fuzeinfra-grafana")
    sidecar = next(container for container in grafana["spec"]["template"]["spec"]["containers"]
                   if container["name"] == "dashboard-sidecar")
    env = {item["name"]: item["value"] for item in sidecar["env"]}
    assert env["NAMESPACE"] == "ALL"
    assert env["LABEL"] == "grafana_dashboard"
    assert env["UNIQUE_FILENAMES"] == "true"


def test_service_dashboards_expose_three_pillars(rendered):
    configmap = next(doc for doc in rendered if doc["kind"] == "ConfigMap"
                     and doc["metadata"]["name"] == "fuzeinfra-grafana-dashboard-service-postgres")
    dashboard = json.loads(configmap["data"]["postgres.json"])
    assert {panel["datasource"]["type"] for panel in dashboard["panels"]} == {
        "prometheus", "loki", "tempo"
    }
    assert 'namespace="fuzeinfra"' in dashboard["panels"][0]["targets"][0]["expr"]
