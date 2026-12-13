"""Tiered LLM access for CI (FuzeOne/FuzeInfra#724).

Design: private/self-hosted repos use the full in-cluster key; public / GitHub-hosted
repos get ONLY the fallback tier, through the public gateway, with a least-privilege
virtual key. The hosted key sits in public repos' secrets, so these invariants keep it
small and keep it small *over time*:

  * its model allowlist is the fallback targets and nothing Anthropic;
  * its budget is tight and short-windowed, with no rpm/tpm (BerriAI/litellm#28146);
  * the PostSync reconciler that resets restricted keys to "all models" must SKIP it,
    otherwise the next Argo sync silently voids the tier;
  * the mint workflow never takes key material as an input and never lets the hosted
    tier overwrite this repo's own full-privilege LITELLM_CI_KEY.

The managed llm-endpoint action is intentionally untouched (governance-sync owns it); the
test below pins that the public tier it already implements stays fail-closed.

Offline: reads files, runs the mint script with --dry-run, and executes the reconciler's
Python against an in-process stub gateway.
"""

import importlib.util
import json
import re
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
MINT = REPO / "scripts" / "mint-litellm-ci-key.sh"
MINT_WF = REPO / ".github" / "workflows" / "mint-litellm-ci-key.yml"
GATEWAY_VALUES = REPO / "helm" / "litellm" / "values.yaml"
HOOK_TPL = REPO / "helm" / "litellm" / "templates" / "job-sync-key-models.yaml"
ACTION = REPO / ".github" / "actions" / "llm-endpoint" / "action.yml"
DOC = REPO / "docs" / "consuming-repos" / "LITELLM_GATEWAY.md"


def _dry_run(*args):
    out = subprocess.run(
        ["bash", str(MINT), *args, "--dry-run"], capture_output=True, text=True, check=True
    ).stdout
    return json.loads(out)


def _fallback_hops() -> set[str]:
    fb = yaml.safe_load(GATEWAY_VALUES.read_text())["routerSettings"]["fallbacks"]
    return {alt for entry in fb for alts in entry.values() for alt in alts}


def _served() -> set[str]:
    return {m["name"] for m in yaml.safe_load(GATEWAY_VALUES.read_text())["models"]}


# --- the key tiers ---------------------------------------------------------------

def test_default_tier_is_unchanged_full():
    body = _dry_run()
    assert body["key_alias"] == "a2a-maintain-ci"
    assert body["max_budget"] == 25 and body["budget_duration"] == "30d"
    assert any(m.startswith("claude-") for m in body["models"])


def test_hosted_tier_allows_only_fallback_targets_and_no_anthropic():
    body = _dry_run("--tier", "hosted")
    models = set(body["models"])
    assert models, "hosted key with an empty allowlist means ALL models"
    assert not any(m.startswith("claude") for m in models), models
    assert models <= _fallback_hops(), (
        f"hosted allowlist {sorted(models - _fallback_hops())} is not a fallback hop; "
        "the hosted tier is the fallback tier only"
    )
    assert models <= _served()
    assert body["metadata"]["tier"] == "hosted"


def test_hosted_tier_is_small_short_and_distinctly_aliased():
    hosted, full = _dry_run("--tier", "hosted"), _dry_run()
    assert hosted["key_alias"] == "ci-hosted-fallback" != full["key_alias"]
    assert 0 < hosted["max_budget"] <= 10 and hosted["max_budget"] < full["max_budget"]
    assert hosted["budget_duration"] == "7d"
    for forbidden in ("rpm_limit", "tpm_limit", "max_parallel_requests"):
        assert forbidden not in hosted


def test_hosted_defaults_can_be_overridden_but_unknown_tier_is_refused():
    assert _dry_run("--tier", "hosted", "--budget", "2")["max_budget"] == 2
    bad = subprocess.run(
        ["bash", str(MINT), "--tier", "root", "--dry-run"], capture_output=True, text=True
    )
    assert bad.returncode == 2 and "unknown --tier" in bad.stderr


# --- the reconciler must not widen the hosted key --------------------------------

def _hook_source() -> str:
    text = HOOK_TPL.read_text(encoding="utf-8")
    # Strip the helm wrapper and extract the python from the `args: - |` block.
    body = text.split("args:\n            - |\n", 1)[1].split("          env:", 1)[0]
    lines = [ln[14:] if ln.startswith(" " * 14) else ln for ln in body.splitlines()]
    return "\n".join(lines)


class _Gateway(BaseHTTPRequestHandler):
    updated: list = []

    KEYS = [
        {"token": "aaaaaaaa11", "key_alias": "ci-hosted-fallback", "models": ["gpt-4.1"],
         "metadata": {"tier": "hosted"}},
        {"token": "bbbbbbbb22", "key_alias": "renamed", "models": ["gpt-4.1"],
         "metadata": {"tier": "hosted"}},
        {"token": "cccccccc33", "key_alias": "a2a-maintain-ci", "models": ["claude-opus-5"],
         "metadata": {"tier": "full"}},
    ]

    def log_message(self, *a):
        pass

    def _send(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send({"ok": True} if "health" in self.path else {"keys": self.KEYS})

    def do_POST(self):
        n = int(self.headers.get("content-length", 0))
        _Gateway.updated.append(json.loads(self.rfile.read(n)))
        self._send({})


def test_sync_hook_preserves_hosted_keys_and_still_widens_others():
    _Gateway.updated = []
    srv = HTTPServer(("127.0.0.1", 0), _Gateway)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        src = _hook_source().replace(
            'BASE = "http://litellm:{{ .Values.port }}"', f'BASE = "http://127.0.0.1:{srv.server_port}"'
        )
        assert "{{" not in src, "helm template left in hook source"
        import os
        env = {**os.environ, "LITELLM_MASTER_KEY": "test-master"}
        res = subprocess.run(["python3", "-c", src], capture_output=True, text=True, env=env, timeout=60)
    finally:
        srv.shutdown()
    assert res.returncode == 0, res.stderr
    touched = {u["key"] for u in _Gateway.updated}
    assert touched == {"cccccccc33"}, (
        f"hook updated {touched}; hosted-tier keys must keep their restriction and "
        "only non-hosted restricted keys are widened"
    )
    assert "KEEP alias=ci-hosted-fallback" in res.stdout


def test_hook_still_renders_and_compiles():
    helm = shutil.which("helm")
    if not helm:
        pytest.skip("helm not installed")
    out = subprocess.run(
        [helm, "template", "litellm", str(REPO / "helm" / "litellm"),
         "-f", str(REPO / "helm" / "litellm" / "values-contabo.yaml")],
        capture_output=True, text=True, check=True,
    ).stdout
    jobs = {d["metadata"]["name"]: d for d in yaml.safe_load_all(out)
            if d and d.get("kind") == "Job"}
    src = jobs["litellm-sync-key-models"]["spec"]["template"]["spec"]["containers"][0]["args"][0]
    compile(src, "<sync>", "exec")
    assert "PRESERVE_TIERS" in src


def test_admin_clear_key_models_also_skips_hosted():
    spec = importlib.util.spec_from_file_location("litellm_admin", REPO / "scripts" / "litellm_admin.py")
    src = (REPO / "scripts" / "litellm_admin.py").read_text()
    assert spec and 'tier == "hosted"' in src and "ci-hosted-fallback" in src


# --- the mint workflow -----------------------------------------------------------

def _wf():
    return yaml.safe_load(MINT_WF.read_text())


def test_mint_workflow_inputs_carry_no_key_material():
    wf = _wf()
    inputs = (wf.get(True) or wf["on"])["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"tier", "alias", "budget", "window"}
    assert inputs["tier"]["type"] == "choice" and inputs["tier"]["options"] == ["full", "hosted"]
    for banned in ("key", "token", "secret", "password", "value"):
        assert not any(banned in name for name in inputs), name


def test_hosted_tier_never_overwrites_the_full_privilege_secret():
    run = _wf()["jobs"]["mint"]["steps"][1]["run"]
    hosted_branch = run.split('if [ "$TIER" = "hosted" ]; then', 1)[1].split("\nfi\n", 1)[0]
    assert "SRC_LITELLM_CI_KEY_HOSTED" in hosted_branch and "exit 0" in hosted_branch
    assert "gh secret set LITELLM_CI_KEY" not in hosted_branch
    assert re.search(r"--repo FuzeOne/FuzeSDLC", hosted_branch)
    # Masked before any use.
    assert run.index("add-mask") < run.index("gh secret set")


# --- managed action contract the tiering relies on (read-only) -------------------

def test_public_tier_in_managed_action_stays_fail_closed():
    """Not edited here (FuzeSDLC-managed), but the tier model depends on it: the public
    gateway is only attempted with BOTH CF Access creds AND the capped key, and a bare 302
    login redirect is never treated as ready."""
    text = ACTION.read_text(encoding="utf-8")
    assert '[ -n "${LITELLM_CI_KEY:-}" ]' in text
    assert '"$pub_code" = "200"' in text
    assert "add-mask::$LITELLM_CI_KEY" in text


def test_doc_describes_the_tiers():
    doc = DOC.read_text(encoding="utf-8")
    for needle in ("#724", "--tier hosted", "ci-hosted-fallback", "SRC_LITELLM_CI_KEY_HOSTED",
                   "Upstream FuzeSDLC work"):
        assert needle in doc, needle
