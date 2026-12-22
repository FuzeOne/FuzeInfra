"""The nested monitoring charts must be a no-op manifest ownership split."""
from __future__ import annotations

import subprocess
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
ROOT_CHART = ROOT / "helm/fuzeinfra"
NESTED_CHART = ROOT / "helm/fuzeinfra-monitoring"
WORKLOAD_CHART = ROOT / "helm/fuzeinfra-monitoring-workloads"
WORKLOAD_VALUES = ROOT / "helm/fuzeinfra-monitoring-workloads/values"
DATABASE_CHART = ROOT / "helm/fuzeinfra-databases"
DATABASE_VALUES = DATABASE_CHART / "values-contabo.yaml"
BASE_VALUES = ROOT_CHART / "values.yaml"
CONTABO_VALUES = ROOT_CHART / "values-contabo.yaml"
GROUPS = ("core", "collectors", "exporters", "misc")
APPLICATIONS = {
    "core": "fuzeinfra-monitoring-core",
    "collectors": "fuzeinfra-monitoring-collectors",
    "exporters": "fuzeinfra-monitoring-exporters",
    "misc": "fuzeinfra-monitoring-misc",
}


def _render(*args: str) -> list[dict]:
    result = subprocess.run(
        ["helm", "template", "fuzeinfra", *map(str, args)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def _key(doc: dict) -> tuple[str, str, str, str]:
    metadata = doc.get("metadata", {})
    return (
        doc.get("apiVersion", ""),
        doc.get("kind", ""),
        metadata.get("namespace", ""),
        metadata.get("name", ""),
    )


def _resource_map(documents: list[dict], *, skip_applications: bool = False) -> dict:
    result = {}
    for doc in documents:
        key = _key(doc)
        if skip_applications and key[1] == "Application":
            continue
        assert key not in result, f"duplicate rendered resource: {key}"
        result[key] = doc
    return result


def _child(group: str) -> list[dict]:
    return _render(
        str(WORKLOAD_CHART),
        "--namespace",
        "fuzeinfra",
        "-f",
        str(BASE_VALUES),
        "-f",
        str(CONTABO_VALUES),
        "-f",
        str(WORKLOAD_VALUES / f"{group}.yaml"),
    )


def test_nested_render_is_identical_and_has_single_resource_owners() -> None:
    legacy = _render(
        str(ROOT_CHART),
        "-f",
        str(CONTABO_VALUES),
        "--set",
        "observability.nestedApplications.enabled=false",
        "--set",
        "observability.nestedApplications.renderLegacyComponents=true",
        "--set",
        "databaseApp.nestedApplication.enabled=false",
        "--namespace",
        "fuzeinfra",
    )
    root = _render(
        str(ROOT_CHART),
        "-f",
        str(CONTABO_VALUES),
        "--set",
        "observability.nestedApplications.enabled=true",
        "--set",
        "observability.nestedApplications.renderLegacyComponents=false",
        "--namespace",
        "fuzeinfra",
    )

    owners: dict[tuple[str, str, str, str], str] = {}
    combined = _resource_map(root, skip_applications=True)
    for group in GROUPS:
        for key, doc in _resource_map(_child(group)).items():
            assert key not in owners, f"{key} is rendered by {owners.get(key)} and {group}"
            owners[key] = group
            assert key not in combined, f"{key} is rendered by both fuzeinfra-prod and {group}"
            combined[key] = doc

    database = _render(
        str(DATABASE_CHART),
        "-f", str(BASE_VALUES),
        "-f", str(CONTABO_VALUES),
        "-f", str(DATABASE_VALUES),
        "--namespace", "fuzeinfra",
    )
    for key, doc in _resource_map(database).items():
        assert key not in combined, f"{key} is rendered by both fuzeinfra-prod and fuzeinfra-databases"
        combined[key] = doc

    expected = _resource_map(legacy, skip_applications=True)
    assert combined == expected, (
        f"nested rendering differs: missing={sorted(expected.keys() - combined.keys())}, "
        f"extra={sorted(combined.keys() - expected.keys())}, "
        f"changed={sorted(k for k in expected.keys() & combined.keys() if expected[k] != combined[k])}"
    )


def test_four_child_applications_and_workload_assignments() -> None:
    parent = _render(str(NESTED_CHART), "--namespace", "argocd")
    apps = {doc["metadata"]["name"]: doc for doc in parent if doc.get("kind") == "Application"}
    assert set(apps) == set(APPLICATIONS.values()) | {"fuzeinfra-tempo-ha"}
    for group, name in APPLICATIONS.items():
        app = apps[name]
        spec = app["spec"]
        assert spec["project"] == "fuzeinfra"
        assert spec["destination"]["namespace"] == "fuzeinfra"
        assert spec["sources"][0]["path"] == "helm/fuzeinfra-monitoring-workloads"
        assert spec["sources"][0]["helm"]["releaseName"] == "fuzeinfra"
        assert spec["sources"][0]["helm"]["valueFiles"][-1] == (
            f"$fuzeinfra/helm/fuzeinfra-monitoring-workloads/values/{group}.yaml"
        )
        assert "automated" not in spec["syncPolicy"]
        assert spec["syncPolicy"]["syncOptions"] == [
            "ServerSideApply=true",
            "RespectIgnoreDifferences=true",
        ]

    expected_names = {
        "core": {
            "fuzeinfra-grafana",
            "fuzeinfra-prometheus",
            "fuzeinfra-loki",
            "fuzeinfra-tempo",
            "fuzeinfra-alertmanager",
        },
        "collectors": {"fuzeinfra-alloy", "fuzeinfra-otel-collector"},
        "exporters": {
            "fuzeinfra-node-exporter",
            "fuzeinfra-kube-state-metrics",
            "fuzeinfra-kube-event-exporter",
        },
        "misc": {"fuzeinfra-runner-observability", "fuzeinfra-selfheal-metrics"},
    }
    for group, expected in expected_names.items():
        workload_names = {
            doc["metadata"]["name"]
            for doc in _child(group)
            if doc.get("kind") in {"Deployment", "StatefulSet", "DaemonSet"}
        }
        assert workload_names == expected

    tempo = apps["fuzeinfra-tempo-ha"]
    assert tempo["spec"]["source"]["chart"] == "tempo-distributed"
    assert tempo["spec"]["source"]["targetRevision"] == "2.26.2"
    assert tempo["spec"]["source"]["helm"]["valuesObject"]["fullnameOverride"] == "fuzeinfra-tempo-ha"
    assert tempo["spec"]["destination"]["namespace"] == "fuzeinfra"
    assert tempo["spec"]["syncPolicy"]["automated"] == {"prune": True, "selfHeal": True}


def test_root_application_creates_nested_parent_only_when_enabled() -> None:
    docs = _render(
        str(ROOT_CHART),
        "--set",
        "observability.nestedApplications.enabled=true",
        "--namespace",
        "fuzeinfra",
    )
    apps = {
        doc["metadata"]["name"]: doc
        for doc in docs
        if doc.get("kind") == "Application"
    }
    app = apps["fuzeinfra-monitoring"]
    assert app["spec"]["source"]["path"] == "helm/fuzeinfra-monitoring"
    assert app["spec"]["syncPolicy"]["automated"] == {"prune": True, "selfHeal": True}
    assert app["spec"]["source"]["helm"]["valuesObject"]["children"] == {
        "automated": False,
        "prune": False,
        "selfHeal": False,
    }

    automated = _render(
        str(NESTED_CHART),
        "--namespace",
        "argocd",
        "--set",
        "children.automated=true",
        "--set",
        "children.prune=true",
        "--set",
        "children.selfHeal=true",
    )
    child = next(
        doc for doc in automated
        if doc.get("kind") == "Application"
        and doc.get("metadata", {}).get("name") == APPLICATIONS["core"]
    )
    assert child["spec"]["syncPolicy"]["automated"] == {"prune": True, "selfHeal": True}
    assert "RespectIgnoreDifferences=true" in child["spec"]["syncPolicy"]["syncOptions"]
    assert any(
        item.get("kind") == "StatefulSet"
        and "/spec/volumeClaimTemplates" in item.get("jsonPointers", [])
        for item in child["spec"]["ignoreDifferences"]
    )


def test_production_values_restore_root_pruning_after_nested_ownership() -> None:
    docs = _render(str(ROOT_CHART), "-f", str(CONTABO_VALUES), "--namespace", "fuzeinfra")
    names = {_key(doc)[3] for doc in docs}
    assert "fuzeinfra-prometheus" not in names
    assert "fuzeinfra-alloy" not in names
    parent = next(
        doc for doc in docs
        if doc.get("kind") == "Application"
        and doc.get("metadata", {}).get("name") == "fuzeinfra-monitoring"
    )
    assert parent["spec"]["source"]["path"] == "helm/fuzeinfra-monitoring"
    assert parent["spec"]["source"]["helm"]["valuesObject"]["children"] == {
        "automated": True,
        "prune": True,
        "selfHeal": True,
    }

    root_application = yaml.safe_load(
        (ROOT / "argocd/applications/fuzeinfra-prod.yaml").read_text(encoding="utf-8")
    )
    assert root_application["spec"]["syncPolicy"]["automated"] == {
        "prune": True,
        "selfHeal": True,
    }
