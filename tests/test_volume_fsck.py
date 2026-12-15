"""Longhorn volume fsck repair + self-healing watchdog (templates/volume-fsck.yaml).

Background: Prometheus' Longhorn volume had a corrupt ext4 on all three replicas
(2026-10-13). Kubelet's mount-time fsck refuses, a replica rebuild copies the damage,
and the only cure available in Git was a fresh PVC (monitoring.yaml MIGRATIONS 1-2),
so `VolumeFilesystemCorrupt` kept firing for the abandoned claim. The chart now owns a
real e2fsck path. A repair mechanism that can be wrong is worse than none, so what is
pinned here is the SAFETY shape, not just that something renders:

  1. It never mounts the damaged volume as a filesystem (that is what wedges kubelet):
     the Job gets a RAW BLOCK device via a static Block PV on the same Longhorn volume.
  2. Targets are explicit Longhorn volume names; a malformed name or mode fails the render.
  3. Off everywhere except where Longhorn is the storage class, and the shipped prod
     config is inert (diagnose-only, no one-shot run, watchdog dryRun) until a human flips it.
  4. The watchdog is least privilege: no Secrets, no exec, no cluster scope, mutating verbs
     pinned to the named Deployment.
  5. The watchdog state machine is crash-safe and idempotent (executed here against a fake
     kubectl): marker before scale-down, always restores replicas, never mutates when
     healthy / dry-run / mismatched / rate-limited.

Offline: helm template + a fake kubectl on PATH.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "helm" / "fuzeinfra"
WATCHDOG = CHART / "files" / "volume-fsck" / "watchdog.sh"
REPAIR = CHART / "files" / "volume-fsck" / "repair.sh"

needs_helm = pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed")


def _render(*args, overlay="values-contabo.yaml"):
    cmd = ["helm", "template", "fuzeinfra", str(CHART), "--namespace", "fuzeinfra"]
    if overlay:
        cmd += ["-f", str(CHART / overlay)]
    out = subprocess.run(cmd + list(args), capture_output=True, text=True, check=True).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def _by(docs, kind, name):
    return next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)


def _fsck(docs):
    return [d for d in docs if "fsck" in d["metadata"]["name"]]


@pytest.fixture(scope="module")
def prod():
    return _render()


# --------------------------------------------------------------------------- render


@needs_helm
def test_target_is_a_static_block_pv_on_the_same_longhorn_volume(prod):
    pv = _by(prod, "PersistentVolume", "fuzeinfra-fsck-prom-retired")
    assert pv["spec"]["volumeMode"] == "Block"
    assert pv["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
    assert pv["spec"]["csi"]["driver"] == "driver.longhorn.io"
    assert pv["spec"]["csi"]["volumeHandle"] == "pvc-88752815-1e8e-47be-ac77-8ebd0d6e9113"
    assert pv["spec"]["claimRef"]["name"] == "fuzeinfra-fsck-prom-retired"
    pvc = _by(prod, "PersistentVolumeClaim", "fuzeinfra-fsck-prom-retired")
    assert pvc["spec"]["volumeMode"] == "Block"
    assert pvc["spec"]["volumeName"] == pv["metadata"]["name"]
    assert pvc["spec"]["storageClassName"] == ""  # never dynamically provisioned
    assert pvc["metadata"]["annotations"]["argocd.argoproj.io/sync-options"] == "Prune=false"


@needs_helm
def test_repair_never_mounts_the_volume_as_a_filesystem(prod):
    """A filesystem mount is exactly what kubelet's failing fsck blocks."""
    for kind, name in (("CronJob", "fuzeinfra-fsck-prom-retired"), ("CronJob", "fuzeinfra-fsck-prom-active")):
        spec = _by(prod, kind, name)["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        c = spec["containers"][0]
        assert {d["name"] for d in c["volumeDevices"]} == {"target"}
        assert "target" not in {m["name"] for m in c.get("volumeMounts", [])}
        assert c["securityContext"]["privileged"] is False
        assert spec["restartPolicy"] == "Never"


@needs_helm
def test_no_workload_mounts_a_fsck_claim_as_a_filesystem(prod):
    """The Block claims belong to the repair pods only; a normal pod mounting one would
    be an RWO fight with the volume's real owner."""
    for d in prod:
        spec = (d.get("spec") or {}).get("template", {}).get("spec", {})
        spec = spec or (d.get("spec") or {}).get("jobTemplate", {}).get("spec", {}).get("template", {}).get("spec", {})
        if not spec or "fsck" in d["metadata"]["name"]:
            continue
        for v in spec.get("volumes", []):
            claim = v.get("persistentVolumeClaim", {}).get("claimName", "")
            assert not claim.startswith("fuzeinfra-fsck-"), d["metadata"]["name"]


@needs_helm
def test_shipped_prod_config_is_inert_until_a_human_flips_it(prod):
    """Step 1 of the rollout (values-contabo.yaml comment): mechanism present, nothing runs."""
    values = yaml.safe_load((CHART / "values-contabo.yaml").read_text(encoding="utf-8"))["volumeFsck"]
    assert values["watchdog"]["dryRun"] is True
    retired = next(t for t in values["targets"] if t["name"] == "prom-retired")
    assert retired["mode"] == "diagnose" and not retired.get("run")
    # no one-shot Job is rendered, and the template CronJobs are suspended forever
    assert not [d for d in prod if d["kind"] == "Job" and "fsck" in d["metadata"]["name"]]
    for name in ("fuzeinfra-fsck-prom-retired", "fuzeinfra-fsck-prom-active"):
        assert _by(prod, "CronJob", name)["spec"]["suspend"] is True
    # watchdog CronJob is only rendered when at least one target has a watch: block;
    # currently no target watches a deployment (prom-active's watch: block was removed
    # when v2 ceased being the active claim), so the watchdog is intentionally absent.
    watched = [t for t in values["targets"] if t.get("watch")]
    if watched:
        wd = _by(prod, "CronJob", "fuzeinfra-volume-fsck-watchdog")
        env = {e["name"]: e.get("value") for e in wd["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["env"]}
        assert env["DRY_RUN"] == "true"


@needs_helm
def test_run_token_renders_a_one_shot_job_without_self_deleting_ttl():
    """A TTL-deleted Job would be recreated by Argo and RE-RUN the fsck."""
    overlay = ROOT / "tests" / "_tmp_fsck_values.yaml"
    try:
        overlay.write_text(yaml.safe_dump({"volumeFsck": {"targets": [
            {"name": "prom-retired", "longhornVolume": "pvc-88752815-1e8e-47be-ac77-8ebd0d6e9113",
             "size": "20Gi", "mode": "diagnose", "run": "diag1"}]}}), encoding="utf-8")
        docs = _render("-f", str(overlay))
    finally:
        overlay.unlink(missing_ok=True)
    job = _by(docs, "Job", "fuzeinfra-fsck-prom-retired-diag1")
    assert "ttlSecondsAfterFinished" not in job["spec"]
    assert job["spec"]["backoffLimit"] == 0 and job["spec"]["activeDeadlineSeconds"] > 0
    env = {e["name"]: e["value"] for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["MODE"] == "diagnose"


@needs_helm
@pytest.mark.parametrize("overlay", ["values-local.yaml", "values-aws.yaml", None])
def test_disabled_outside_longhorn_clusters(overlay):
    docs = _render(overlay=overlay)
    assert not _fsck(docs)
    prom = _by(docs, "Deployment", "fuzeinfra-prometheus")
    assert prom["spec"]["replicas"] == 1  # Git still owns replicas where the watchdog is off


@needs_helm
def test_prometheus_replicas_are_not_pinned_when_the_watchdog_manages_them(prod):
    """When a fsck target watches fuzeinfra-prometheus, replicas must be omitted so Argo
    selfHeal does not fight the watchdog's scale-to-0.  When no target watches the
    deployment (current prod state: prom-active has no watch: block since v2 is no longer
    the active claim), replicas is pinned at 1 as normal."""
    values = yaml.safe_load((CHART / "values-contabo.yaml").read_text(encoding="utf-8"))
    watched_prom = any(
        t.get("watch", {}).get("deployment") == "fuzeinfra-prometheus"
        for t in values["volumeFsck"]["targets"]
        if t.get("watch")
    )
    dep_spec = _by(prod, "Deployment", "fuzeinfra-prometheus")["spec"]
    if watched_prom:
        assert "replicas" not in dep_spec
    else:
        assert dep_spec["replicas"] == 1
    # explicitly disabled: always pinned regardless
    off = _render("--set", "volumeFsck.watchdog.enabled=false")
    assert _by(off, "Deployment", "fuzeinfra-prometheus")["spec"]["replicas"] == 1


@needs_helm
def test_watched_target_matches_the_real_deployment_and_claim(prod):
    values = yaml.safe_load((CHART / "values-contabo.yaml").read_text(encoding="utf-8"))
    watched_targets = [t for t in values["volumeFsck"]["targets"] if t.get("watch")]
    if not watched_targets:
        pytest.skip("no watched targets in current prod config — watchdog not deployed")
    watched = watched_targets[0]
    dep = _by(prod, "Deployment", watched["watch"]["deployment"])
    claim = next(v["persistentVolumeClaim"]["claimName"] for v in dep["spec"]["template"]["spec"]["volumes"]
                 if "persistentVolumeClaim" in v)
    assert claim == watched["watch"]["claim"] == values["prometheus"]["pvcName"]
    k, v = watched["watch"]["podLabel"].split("=")
    assert dep["spec"]["template"]["metadata"]["labels"][k] == v
    # the size recorded for the static PV must equal the active claim's declared size
    pvc = _by(prod, "PersistentVolumeClaim", claim)
    assert pvc["spec"]["resources"]["requests"]["storage"] == watched["size"]


@needs_helm
def test_retired_target_is_the_retired_claims_volume_and_never_the_active_one(prod):
    values = yaml.safe_load((CHART / "values-contabo.yaml").read_text(encoding="utf-8"))["volumeFsck"]
    vols = {t["name"]: t["longhornVolume"] for t in values["targets"]}
    assert vols["prom-retired"] != vols["prom-active"]


@needs_helm
@pytest.mark.parametrize("bad", [
    {"longhornVolume": "prometheus-data"},            # not a Longhorn volume name
    {"longhornVolume": "pvc-123"},                    # truncated uuid
    {"mode": "yes-please"},                           # unknown mode
    {"name": "Bad_Name"},                             # not a DNS label
])
def test_malformed_targets_fail_the_render(bad):
    target = {"name": "t", "longhornVolume": "pvc-88752815-1e8e-47be-ac77-8ebd0d6e9113", "size": "1Gi"}
    target.update(bad)
    overlay = ROOT / "tests" / "_tmp_fsck_bad.yaml"
    try:
        overlay.write_text(yaml.safe_dump({"volumeFsck": {"enabled": True, "targets": [target]}}), encoding="utf-8")
        res = subprocess.run(["helm", "template", "x", str(CHART), "-f", str(overlay)], capture_output=True, text=True)
    finally:
        overlay.unlink(missing_ok=True)
    assert res.returncode != 0


@needs_helm
def test_watchdog_rbac_is_least_privilege(prod):
    values = yaml.safe_load((CHART / "values-contabo.yaml").read_text(encoding="utf-8"))
    watched = [t for t in values["volumeFsck"]["targets"] if t.get("watch")]
    if not watched:
        pytest.skip("watchdog not rendered: no watched targets in current prod config")
    role = _by(prod, "Role", "fuzeinfra-volume-fsck-watchdog")
    assert not [d for d in prod if d["kind"] in {"ClusterRole", "ClusterRoleBinding"}
                and "fsck" in d["metadata"]["name"]]
    for rule in role["rules"]:
        assert "secrets" not in rule["resources"]
        assert not {"pods/exec", "pods/attach", "*"} & set(rule["resources"])
        assert not {"*", "delete", "deletecollection"} & set(rule["verbs"])
        if "patch" in rule["verbs"] or "update" in rule["verbs"]:
            assert rule.get("resourceNames"), f"mutating rule not pinned to names: {rule}"
    dep_rules = [r for r in role["rules"] if "deployments" in r["resources"]]
    assert dep_rules and all(r["resourceNames"] == ["fuzeinfra-prometheus"] for r in dep_rules)
    binding = _by(prod, "RoleBinding", "fuzeinfra-volume-fsck-watchdog")
    assert binding["subjects"][0]["name"] == "fuzeinfra-volume-fsck-watchdog"


@needs_helm
def test_scripts_ship_verbatim_in_the_configmap(prod):
    data = _by(prod, "ConfigMap", "fuzeinfra-volume-fsck-scripts")["data"]
    assert data["watchdog.sh"].strip() == WATCHDOG.read_text(encoding="utf-8").strip()
    assert data["repair.sh"].strip() == REPAIR.read_text(encoding="utf-8").strip()


@needs_helm
def test_loki_rules_cover_the_watchdog_and_are_routable():
    rules = {}
    for path in (CHART / "loki-rules").glob("*.yaml"):
        for g in yaml.safe_load(path.read_text(encoding="utf-8"))["groups"]:
            for r in g["rules"]:
                rules[r["alert"]] = r
    failed = rules["VolumeFsckWatchdogFailed"]
    assert failed["labels"]["severity"] == "critical" and failed["labels"]["namespace"] == "fuzeinfra"
    assert "mapping_mismatch" in failed["expr"] and "failed" in failed["expr"]
    assert rules["VolumeFsckAutoRepaired"]["labels"]["namespace"] == "fuzeinfra"
    # the selector must name the stream the watchdog pod really produces; render with a
    # minimal watched target so the watchdog CronJob is present (the prod config currently
    # has no watched targets since prom-active's watch: block was removed when v2 ceased
    # being the active claim — the watchdog template still exists, just isn't deployed).
    overlay = ROOT / "tests" / "_tmp_fsck_watchdog_loki.yaml"
    try:
        overlay.write_text(yaml.safe_dump({"volumeFsck": {"targets": [
            {"name": "prom-retired", "longhornVolume": "pvc-88752815-1e8e-47be-ac77-8ebd0d6e9113",
             "size": "20Gi", "mode": "diagnose",
             "watch": {"deployment": "fuzeinfra-prometheus",
                       "claim": "fuzeinfra-prometheus-data",
                       "podLabel": "app.kubernetes.io/name=prometheus"}}]}}), encoding="utf-8")
        docs = _render("-f", str(overlay))
    finally:
        overlay.unlink(missing_ok=True)
    cj = _by(docs, "CronJob", "fuzeinfra-volume-fsck-watchdog")
    tpl = cj["spec"]["jobTemplate"]["spec"]["template"]
    assert f'app="{tpl["metadata"]["labels"]["app.kubernetes.io/name"]}"' in failed["expr"]
    assert f'container="{tpl["spec"]["containers"][0]["name"]}"' in failed["expr"]


# --------------------------------------------------------------- repair.sh (static)


def test_repair_script_cannot_write_in_diagnose_mode():
    text = "\n".join(l for l in REPAIR.read_text(encoding="utf-8").splitlines() if not l.lstrip().startswith("#"))
    diagnose_part = text.split('if [ "$MODE" = "diagnose" ]; then', 1)[1].split("\nfi\n", 1)[0]
    assert "exit 0" in diagnose_part
    # every write-capable e2fsck invocation comes AFTER the diagnose early-exit
    first_write = min(m.start() for m in re.finditer(r"e2fsck -f -[py]\b", text))
    assert first_write > text.index('if [ "$MODE" = "diagnose" ]')
    # -y only in repair mode
    yes_block = text.split("e2fsck -f -y", 1)[0].rsplit("if", 1)[1]
    assert 'MODE" = "repair"' in yes_block


def test_repair_script_refuses_a_non_block_device(tmp_path):
    res = subprocess.run(["bash", str(REPAIR)], env={"PATH": os.environ["PATH"], "DEVICE": str(tmp_path / "nope"),
                                                    "MODE": "repair"}, capture_output=True, text=True)
    assert res.returncode == 1 and "not_a_block_device" in res.stdout


# ------------------------------------------------- watchdog.sh against a fake kubectl

SHIM = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, re, sys
    args = " ".join(sys.argv[1:])
    with open(os.environ["KUBECTL_LOG"], "a") as f:
        f.write(args + "\\n")
    for pattern, out, rc in json.load(open(os.environ["KUBECTL_SCENARIO"])):
        if re.search(pattern, args):
            sys.stdout.write(out)
            sys.exit(rc)
    sys.exit(0)
''')

TARGET = "prom|fuzeinfra|fuzeinfra-prometheus|fuzeinfra-prometheus-data-v2|pvc-6b118a23-54b2-4a51-9b16-89ba5771ff15|app.kubernetes.io/name=prometheus"
LHVOL = "pvc-6b118a23-54b2-4a51-9b16-89ba5771ff15"
MUTATING = re.compile(r"\b(scale|annotate|create|delete|patch|apply|replace|edit)\b")


def _ts(ago_s):
    return (datetime.now(timezone.utc) - timedelta(seconds=ago_s)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _wedged_scenario(**over):
    """A Prometheus pod wedged on a failed fsck of the right volume, mapping intact."""
    s = {
        "restore": "", "bound": LHVOL, "ready": "", "pods": f"prom-pod {_ts(3600)}\n",
        "events": f'{_ts(60)}|MountVolume.MountDevice failed for volume "{LHVOL}" : fsck exit status 4 UNEXPECTED INCONSISTENCY; RUN fsck MANUALLY\n',
        "last": "", "replicas": "1", "active": "", "succeeded": "1", "failed": "", "create_rc": 0,
    }
    s.update(over)
    return s


def _scenario_rules(s):
    return [
        [r"get deployment/fuzeinfra-prometheus -o jsonpath=\{\.metadata\.annotations\.fuzeinfra\\\.io/fsck-restore-replicas\}", s["restore"], 0],
        [r"fsck-last-repair", s["last"], 0],
        [r"get pvc fuzeinfra-prometheus-data-v2", s["bound"], 0],
        [r"readyReplicas", s["ready"], 0],
        [r"\.spec\.replicas", s["replicas"], 0],
        [r"get pods -l", s["pods"], 0],
        [r"get events", s["events"], 0],
        [r"get jobs -l", s["active"], 0],
        [r"create job", "", s["create_rc"]],
        [r"jsonpath=\{\.status\.succeeded\}", s["succeeded"], 0],
        [r"jsonpath=\{\.status\.failed\}", s["failed"], 0],
    ]


def _run(tmp_path, scenario, dry_run="false", **env):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    shim = bindir / "kubectl"
    shim.write_text(SHIM, encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    scen, log = tmp_path / "scenario.json", tmp_path / "calls.log"
    scen.write_text(json.dumps(_scenario_rules(scenario)), encoding="utf-8")
    log.write_text("")
    full = {"PATH": f"{bindir}:{os.environ['PATH']}", "KUBECTL_SCENARIO": str(scen), "KUBECTL_LOG": str(log),
            "TARGETS": TARGET + "\n", "DRY_RUN": dry_run, "POLL_SECONDS": "1", "JOB_TIMEOUT_SECONDS": "3"}
    full.update(env)
    res = subprocess.run(["bash", str(WATCHDOG)], env=full, capture_output=True, text=True, timeout=60)
    calls = log.read_text().splitlines()
    return res, calls, [c for c in calls if MUTATING.search(c)]


def _first(calls, needle):
    return next(i for i, c in enumerate(calls) if needle in c)


def test_script_is_valid_bash():
    assert subprocess.run(["bash", "-n", str(WATCHDOG)]).returncode == 0
    assert subprocess.run(["bash", "-n", str(REPAIR)]).returncode == 0


def test_healthy_workload_is_never_touched(tmp_path):
    res, _, muts = _run(tmp_path, _wedged_scenario(ready="1"))
    assert res.returncode == 0 and "result=healthy" in res.stdout and not muts


def test_dry_run_detects_but_mutates_nothing(tmp_path):
    res, _, muts = _run(tmp_path, _wedged_scenario(), dry_run="true")
    assert res.returncode == 0 and "result=would_repair" in res.stdout and not muts


def test_mapping_mismatch_refuses_and_fails(tmp_path):
    res, _, muts = _run(tmp_path, _wedged_scenario(bound="pvc-00000000-0000-0000-0000-000000000000"))
    assert res.returncode == 1 and "result=mapping_mismatch" in res.stdout and not muts


@pytest.mark.parametrize("events", [
    "",                                                                           # no events
    f'{_ts(60)}|MountVolume.MountDevice failed for volume "{LHVOL}" : already mounted or mount point busy\n',  # not fsck
    f'{_ts(60)}|MountVolume failed for volume "pvc-other" : UNEXPECTED INCONSISTENCY\n',                      # other volume
    f'{_ts(86400)}|MountVolume failed for volume "{LHVOL}" : UNEXPECTED INCONSISTENCY\n',                    # stale
])
def test_only_a_recent_fsck_failure_on_this_volume_triggers(tmp_path, events):
    res, _, muts = _run(tmp_path, _wedged_scenario(events=events))
    assert res.returncode == 0 and "result=not_fsck_related" in res.stdout and not muts


def test_young_pod_is_given_time(tmp_path):
    res, _, muts = _run(tmp_path, _wedged_scenario(pods=f"prom-pod {_ts(10)}\n"))
    assert "result=pending_too_young" in res.stdout and not muts


def test_repair_orders_marker_then_scale_down_then_job_then_restore(tmp_path):
    res, calls, _ = _run(tmp_path, _wedged_scenario(replicas="1"))
    assert res.returncode == 0 and "result=repaired" in res.stdout, res.stdout
    marker = _first(calls, "fsck-restore-replicas=1")
    down = _first(calls, "scale deployment/fuzeinfra-prometheus --replicas=0")
    job = _first(calls, "create job")
    up = _first(calls, "scale deployment/fuzeinfra-prometheus --replicas=1")
    assert marker < down < job < up
    assert any("fsck-restore-replicas-" in c for c in calls)  # marker cleared
    assert "--from=cronjob/fuzeinfra-fsck-prom" in calls[job]


def test_failed_fsck_still_restores_the_workload_and_fails(tmp_path):
    res, calls, _ = _run(tmp_path, _wedged_scenario(succeeded="", failed="1"))
    assert res.returncode == 1 and "result=failed" in res.stdout and "fsck_job_not_successful" in res.stdout
    assert any("scale deployment/fuzeinfra-prometheus --replicas=1" in c for c in calls)


def test_job_that_never_finishes_still_restores(tmp_path):
    res, calls, _ = _run(tmp_path, _wedged_scenario(succeeded="", failed=""))
    assert res.returncode == 1
    assert any("scale deployment/fuzeinfra-prometheus --replicas=1" in c for c in calls)


def test_job_creation_failure_still_restores(tmp_path):
    res, calls, _ = _run(tmp_path, _wedged_scenario(create_rc=1))
    assert res.returncode == 1
    assert any("scale deployment/fuzeinfra-prometheus --replicas=1" in c for c in calls)


def test_repair_is_rate_limited(tmp_path):
    res, _, muts = _run(tmp_path, _wedged_scenario(last=str(int(datetime.now(timezone.utc).timestamp()) - 60)))
    assert res.returncode == 1 and "rate_limited" in res.stdout and not muts


def test_crash_recovery_restores_replicas_from_the_marker(tmp_path):
    res, calls, _ = _run(tmp_path, _wedged_scenario(restore="1", ready=""))
    assert res.returncode == 0 and "result=restored" in res.stdout
    assert any("scale deployment/fuzeinfra-prometheus --replicas=1" in c for c in calls)
    assert not any("create job" in c for c in calls)


def test_crash_recovery_waits_for_an_active_repair_job(tmp_path):
    res, calls, muts = _run(tmp_path, _wedged_scenario(restore="1", active="1"))
    assert "result=repair_in_progress" in res.stdout and not muts


def test_crash_recovery_in_dry_run_changes_nothing(tmp_path):
    res, _, muts = _run(tmp_path, _wedged_scenario(restore="1"), dry_run="true")
    assert "result=would_restore" in res.stdout and not muts


def test_watchdog_never_reads_secrets(tmp_path):
    _, calls, _ = _run(tmp_path, _wedged_scenario())
    assert not any(re.search(r"\bsecrets?\b", c) for c in calls)
    assert "secret" not in WATCHDOG.read_text(encoding="utf-8").lower().replace("never reads a secret", "")
