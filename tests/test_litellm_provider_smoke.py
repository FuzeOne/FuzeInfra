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
