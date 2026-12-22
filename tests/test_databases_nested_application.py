from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DB_CHART = ROOT / "helm/fuzeinfra-databases"
ROOT_CHART = ROOT / "helm/fuzeinfra"


def render(chart: Path, *args: str) -> list[dict]:
    result = subprocess.run(
        ["helm", "template", "fuzeinfra", str(chart), "--namespace", "fuzeinfra", *args],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    return [doc for doc in yaml.safe_load_all(result.stdout) if isinstance(doc, dict)]


def identity(doc: dict) -> tuple[str, str, str]:
    metadata = doc["metadata"]
    return (doc["kind"], metadata.get("namespace", "fuzeinfra"), metadata["name"])


def test_database_child_application_owns_database_resources_once() -> None:
    root = render(ROOT_CHART, "-f", "helm/fuzeinfra/values.yaml", "-f", "helm/fuzeinfra/values-contabo.yaml")
    child = render(DB_CHART, "-f", "helm/fuzeinfra/values.yaml", "-f", "helm/fuzeinfra/values-contabo.yaml", "-f", "helm/fuzeinfra-databases/values-contabo.yaml")
    root_ids = {identity(doc) for doc in root if doc.get("kind") != "Application"}
    child_ids = {identity(doc) for doc in child}
    assert child_ids
    assert not root_ids.intersection(child_ids)
    expected = {
        ("StatefulSet", "fuzeinfra", name) for name in (
            "fuzeinfra-postgres", "fuzeinfra-mongodb", "fuzeinfra-redis",
            "fuzeinfra-mariadb", "fuzeinfra-neo4j", "fuzeinfra-elasticsearch",
            "fuzeinfra-chromadb", "fuzeinfra-kafka", "fuzeinfra-rabbitmq",
            "fuzeinfra-neo4j-fuzesocial",
        )
    }
    assert expected <= child_ids
    apps = [doc for doc in root if doc.get("kind") == "Application"]
    app = next(doc for doc in apps if doc["metadata"]["name"] == "fuzeinfra-databases")
    source = app["spec"]["sources"][0]
    assert source["path"] == "helm/fuzeinfra-databases"
    assert source["helm"]["releaseName"] == "fuzeinfra"
    assert app["spec"]["destination"]["namespace"] == "fuzeinfra"
    assert "resources-finalizer.argocd.argoproj.io" not in app["metadata"].get("finalizers", [])


def test_database_nested_application_is_contabo_only() -> None:
    base = render(ROOT_CHART, "-f", "helm/fuzeinfra/values.yaml")
    assert not any(doc.get("kind") == "Application" and doc.get("metadata", {}).get("name") == "fuzeinfra-databases" for doc in base)
    local = render(ROOT_CHART, "-f", "helm/fuzeinfra/values.yaml", "-f", "helm/fuzeinfra/values-local.yaml")
    aws = render(ROOT_CHART, "-f", "helm/fuzeinfra/values.yaml", "-f", "helm/fuzeinfra/values-aws.yaml")
    for docs in (local, aws):
        ids = {identity(doc) for doc in docs}
        assert ("StatefulSet", "fuzeinfra", "fuzeinfra-postgres") in ids
        assert not any(doc.get("kind") == "Application" and doc.get("metadata", {}).get("name") == "fuzeinfra-databases" for doc in docs)


def test_database_child_templates_preserve_root_template_logic() -> None:
    names = (
        "databases.yaml", "messaging.yaml", "neo4j-instances.yaml", "neo4j-ingress.yaml",
        "chroma-authz.yaml", "backup-cronjobs.yaml", "service-db-provisioning.yaml",
        "service-mariadb-provisioning.yaml", "service-mongo-provisioning.yaml",
        "service-chroma-provisioning.yaml", "kafka-sasl-provision.yaml",
    )
    for name in names:
        root_source = (ROOT / "helm/fuzeinfra/templates" / name).read_text()
        child_source = (DB_CHART / "templates" / name).read_text()
        if name == "backup-cronjobs.yaml":
            root_source = root_source.replace(
                "{{- if and .Values.backups.enabled (not .Values.databaseApp.nestedApplication.enabled) }}",
                "{{- if .Values.backups.enabled }}",
                1,
            )
        else:
            prefix = "{{- if not .Values.databaseApp.nestedApplication.enabled }}\n"
            suffix = "\n{{- end }}\n"
            assert root_source.startswith(prefix) and root_source.endswith(suffix)
            root_source = root_source[len(prefix):-len(suffix)]
        assert child_source == root_source, f"database chart template drifted: {name}"
