"""Production runtime contract for FuzeQuality's LiteLLM model route."""

from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]
VALUES = ROOT / "helm/litellm/values.yaml"
PROD_VALUES = ROOT / "helm/litellm/values-contabo.yaml"
SMOKE_TEMPLATE = ROOT / "helm/litellm/templates/job-provider-smoke.yaml"


def _values() -> dict:
    return yaml.safe_load(VALUES.read_text())


def test_fuzequality_model_alias_is_served_and_has_cross_provider_fallbacks():
    values = _values()
    models = {model["name"]: model for model in values["models"]}
    assert models["quality-analysis"] == {
        "name": "quality-analysis",
        "provider": "anthropic/claude-sonnet-4-6",
        "keyEnv": "ANTHROPIC_API_KEY",
    }
    for key in ("fallbacks", "context_window_fallbacks"):
        routes = {
            primary: alternatives
            for route in values["routerSettings"][key]
            for primary, alternatives in route.items()
        }
        assert routes["quality-analysis"] == ["gpt-4.1", "gemini-flash-latest"]


def test_production_enables_runtime_provider_smoke():
    prod = yaml.safe_load(PROD_VALUES.read_text())
    assert prod["providerSmoke"]["enabled"] is True


def test_runtime_smoke_checks_direct_anthropic_and_litellm_without_printing_keys():
    template = SMOKE_TEMPLATE.read_text()
    assert "argocd.argoproj.io/hook\": PostSync" in template
    assert "https://api.anthropic.com/v1/models?limit=1" in template
    assert "http://litellm:{{ .Values.port }}/v1/chat/completions" in template
    assert 'key: ANTHROPIC_API_KEY' in template
    assert 'key: LITELLM_MASTER_KEY' in template
    assert 'include "litellm.selectorLabels"' not in template
    assert "readOnlyRootFilesystem: true" in template
    assert "emptyDir: {}" in template
    assert "echo ${ANTHROPIC_API_KEY}" not in template
    assert "echo ${LITELLM_MASTER_KEY}" not in template


def test_gateway_image_is_pinned_to_a_release_with_the_gemini_thought_signature_fix():
    """Multi-turn Gemini/Vertex tool calling needs LiteLLM >= 1.112.0.

    LiteLLM embeds Gemini's thoughtSignature in the tool_call id; clients that
    mangle the id made Vertex answer 400 "Invalid thought signature" on every later
    turn. BerriAI/litellm #52207 (v1.112.0) only replays a still-valid base64
    signature. A moving tag (`main-stable`, `latest`) under IfNotPresent is cached
    per node, so the running version is unknowable from git -- require an exact pin.
    """
    import re

    tag = _values()["tag"]
    match = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", tag)
    assert match, f"image tag must be an exact vMAJOR.MINOR.PATCH release, got {tag!r}"
    assert tuple(int(p) for p in match.groups()) >= (1, 112, 0)
    prod = yaml.safe_load(PROD_VALUES.read_text())
    assert "tag" not in prod, "prod must not override the pinned tag"
    chart = yaml.safe_load((ROOT / "helm/litellm/Chart.yaml").read_text())
    assert chart["appVersion"] == tag


def _rendered_models(extra_values: Path | None = None) -> list[str]:
    """Render the configmap's model_list with helm template (skips if helm absent)."""
    import shutil
    import subprocess

    import pytest

    helm = shutil.which("helm")
    if not helm:
        pytest.skip("helm not installed")
    cmd = [helm, "template", "litellm", str(ROOT / "helm/litellm"), "-f", str(PROD_VALUES), "--set", "enabled=true"]
    if extra_values:
        cmd += ["-f", str(extra_values)]
    out = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
    for doc in yaml.safe_load_all(out):
        if doc and doc.get("kind") == "ConfigMap" and doc["metadata"]["name"] == "litellm-config":
            cfg = yaml.safe_load(doc["data"]["proxy_config.yaml"])
            return [m["model_name"] for m in cfg["model_list"]]
    raise AssertionError("litellm-config ConfigMap not rendered")


def test_kimi_models_are_declared_but_gated_off_and_keyed_on_moonshot():
    values = _values()
    kimi = {m["name"]: m for m in values["models"] if m["name"].startswith("kimi-")}
    assert kimi, "kimi-* entries must be declared"
    for name, model in kimi.items():
        assert model["enabled"] is False, f"{name} must ship disabled"
        assert model["provider"].startswith("moonshot/")
        assert model["keyEnv"] == "MOONSHOT_API_KEY"
    key = next(k for k in values["providerKeys"] if k["name"] == "MOONSHOT_API_KEY")
    assert key["required"] is False, "a missing Moonshot key must never block pod start"
    for chain in ("fallbacks", "context_window_fallbacks"):
        for route in values["routerSettings"][chain]:
            for primary, alternatives in route.items():
                assert not primary.startswith("kimi-")
                assert not any(a.startswith("kimi-") for a in alternatives)


def test_disabled_models_are_not_rendered_and_enabled_ones_are(tmp_path):
    assert not [m for m in _rendered_models() if m.startswith("kimi-")]
    assert "claude-opus-5" in _rendered_models()
    # Helm replaces lists wholesale, so the override must carry the full models list.
    models = _values()["models"]
    for model in models:
        if model["name"] == "kimi-k2.6":
            model["enabled"] = True
    override = tmp_path / "enable-kimi.yaml"
    override.write_text(yaml.safe_dump({"models": models}))
    rendered = _rendered_models(override)
    assert "kimi-k2.6" in rendered and "kimi-k3" not in rendered


def test_no_self_hosted_kimi_workload_is_added():
    templates = "\n".join(p.read_text() for p in (ROOT / "helm/litellm/templates").glob("*.yaml")).lower()
    assert "vllm" not in templates and "nvidia.com/gpu" not in templates


def test_provider_smoke_job_runs_as_a_numeric_non_root_user():
    """runAsNonRoot needs a numeric UID when the image names its user.

    curlimages/curl sets `USER curl_user`. With runAsNonRoot and no runAsUser the
    kubelet rejects the pod ("image has non-numeric user ... cannot verify user is
    non-root"), the PostSync hook hits its deadline, and Argo never marks litellm
    Synced -- every deploy-prod went red on it in Dec 2026.
    """
    template = (ROOT / "helm/litellm/templates/job-provider-smoke.yaml").read_text()
    assert "runAsNonRoot: true" in template
    assert "runAsUser: {{ .Values.providerSmoke.runAsUser }}" in template
    smoke = _values()["providerSmoke"]
    assert isinstance(smoke["runAsUser"], int) and smoke["runAsUser"] > 0
    assert isinstance(smoke["runAsGroup"], int) and smoke["runAsGroup"] > 0
