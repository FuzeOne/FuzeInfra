#!/bin/bash
# Volume fsck watchdog (helm/fuzeinfra/templates/volume-fsck.yaml).
#
# Detects a pod wedged on a failed mount-time fsck of a NAMED claim, then runs the
# chart-owned repair Job against that claim's Longhorn volume and restores the
# workload. One pass per CronJob run; every step is idempotent and crash-safe.
#
# Input (env):
#   TARGETS         newline list: name|namespace|deployment|claim|longhornVolume|podLabel
#   DRY_RUN         "true" => detect + log would_repair, mutate NOTHING
#   MIN_PENDING_SECONDS    pod must have existed this long (default 300)
#   EVENT_MAX_AGE_SECONDS  only FailedMount events newer than this count (default 1800)
#   MIN_INTERVAL_SECONDS   at most one repair per target per this window (default 86400)
#   JOB_TIMEOUT_SECONDS    how long to wait for the repair Job (default 1800)
#   SIGNATURE       ERE matched against FailedMount messages
# Output: one machine-readable line per target, matched by the Loki rule
#   VolumeFsckWatchdogFailed:  FSCK_WATCHDOG target=<n> result=<r> ...
# It never reads a Secret: job logs are public.
set -u

DRY_RUN="${DRY_RUN:-true}"
MIN_PENDING_SECONDS="${MIN_PENDING_SECONDS:-300}"
EVENT_MAX_AGE_SECONDS="${EVENT_MAX_AGE_SECONDS:-1800}"
MIN_INTERVAL_SECONDS="${MIN_INTERVAL_SECONDS:-86400}"
JOB_TIMEOUT_SECONDS="${JOB_TIMEOUT_SECONDS:-1800}"
SIGNATURE="${SIGNATURE:-UNEXPECTED INCONSISTENCY|RUN fsck MANUALLY|found errors on device|checksum does not match|fsck.*exit status 4}"
RESTORE_ANN='fuzeinfra.io/fsck-restore-replicas'
LAST_ANN='fuzeinfra.io/fsck-last-repair'
RESTORE_JP='{.metadata.annotations.fuzeinfra\.io/fsck-restore-replicas}'
LAST_JP='{.metadata.annotations.fuzeinfra\.io/fsck-last-repair}'
FAILED=0

log() { echo "FSCK_WATCHDOG $*"; }
now() { date +%s; }
epoch() { date -d "$1" +%s 2>/dev/null || echo 0; }

restore_replicas() { # ns deploy replicas
  kubectl -n "$1" scale "deployment/$2" --replicas="$3" >/dev/null &&
    kubectl -n "$1" annotate "deployment/$2" "${RESTORE_ANN}-" >/dev/null
}

handle_target() {
  local name ns deploy claim lhvol label
  IFS='|' read -r name ns deploy claim lhvol label <<<"$1"
  [ -n "$name" ] || return 0

  # 1. Crash recovery: a previous run scaled the workload to 0 and died.
  local marker active
  marker="$(kubectl -n "$ns" get "deployment/$deploy" -o "jsonpath=${RESTORE_JP}" 2>/dev/null)"
  if [ -n "$marker" ]; then
    active="$(kubectl -n "$ns" get jobs -l "fuzeinfra.io/fsck-target=$name" \
      -o 'jsonpath={range .items[*]}{.status.active}{"\n"}{end}' 2>/dev/null | tr -d '[:space:]')"
    if [ -n "$active" ] && [ "$active" != "0" ]; then
      log "target=$name result=repair_in_progress replicas_marker=$marker"
      return 0
    fi
    if [ "$DRY_RUN" = "true" ]; then
      log "target=$name result=would_restore replicas=$marker"
      return 0
    fi
    if restore_replicas "$ns" "$deploy" "$marker"; then
      log "target=$name result=restored replicas=$marker"
    else
      log "target=$name result=failed reason=restore_replicas_failed"; FAILED=1
    fi
    return 0
  fi

  # 2. Mapping guard: Longhorn names a dynamically provisioned volume after its PV,
  #    so the claim must still be bound to the volume Git says it is. A stale entry
  #    (claim migrated to a new PVC) must never aim fsck at someone else's data.
  local bound
  bound="$(kubectl -n "$ns" get pvc "$claim" -o 'jsonpath={.spec.volumeName}' 2>/dev/null)"
  if [ "$bound" != "$lhvol" ]; then
    log "target=$name result=mapping_mismatch claim=$claim bound=${bound:-none} expected=$lhvol"; FAILED=1
    return 0
  fi

  # 3. Detection: workload not ready AND a recent FailedMount event on THIS volume
  #    carries an fsck signature. A healthy pod never reaches the mutating path.
  local ready
  ready="$(kubectl -n "$ns" get "deployment/$deploy" -o 'jsonpath={.status.readyReplicas}' 2>/dev/null)"
  if [ -n "$ready" ] && [ "$ready" != "0" ]; then
    log "target=$name result=healthy"; return 0
  fi
  local pods oldest="" t p evmsgs hit=0 ts msg
  pods="$(kubectl -n "$ns" get pods -l "$label" \
    -o 'jsonpath={range .items[*]}{.metadata.name}{" "}{.metadata.creationTimestamp}{"\n"}{end}' 2>/dev/null)"
  while read -r p t; do
    [ -n "$p" ] || continue
    t="$(epoch "$t")"
    if [ -z "$oldest" ] || [ "$t" -lt "$oldest" ]; then oldest="$t"; fi
  done <<<"$pods"
  if [ -z "$oldest" ]; then log "target=$name result=no_pod"; return 0; fi
  if [ $(( $(now) - oldest )) -lt "$MIN_PENDING_SECONDS" ]; then
    log "target=$name result=pending_too_young"; return 0
  fi
  evmsgs="$(kubectl -n "$ns" get events --field-selector type=Warning,reason=FailedMount \
    -o 'jsonpath={range .items[*]}{.lastTimestamp}{"|"}{.message}{"\n"}{end}' 2>/dev/null)"
  while IFS='|' read -r ts msg; do
    [ -n "$ts" ] || continue
    [ $(( $(now) - $(epoch "$ts") )) -le "$EVENT_MAX_AGE_SECONDS" ] || continue
    case "$msg" in *"$lhvol"*) ;; *) continue ;; esac
    if printf '%s' "$msg" | grep -Eq "$SIGNATURE"; then hit=1; fi
  done <<<"$evmsgs"
  if [ "$hit" != 1 ]; then
    log "target=$name result=not_fsck_related"; return 0
  fi

  # 4. Rate limit: never loop on a volume fsck cannot fix.
  local last
  last="$(kubectl -n "$ns" get "deployment/$deploy" -o "jsonpath=${LAST_JP}" 2>/dev/null)"
  if [ -n "$last" ] && [ $(( $(now) - last )) -lt "$MIN_INTERVAL_SECONDS" ]; then
    log "target=$name result=failed reason=rate_limited_repair_did_not_hold last=$last"; FAILED=1
    return 0
  fi

  if [ "$DRY_RUN" = "true" ]; then
    log "target=$name result=would_repair claim=$claim volume=$lhvol"
    return 0
  fi

  # 5. Repair. Marker FIRST, so a crash at any later point is recovered by step 1.
  local replicas jobname rc=1 waited=0
  replicas="$(kubectl -n "$ns" get "deployment/$deploy" -o 'jsonpath={.spec.replicas}' 2>/dev/null)"
  replicas="${replicas:-1}"; [ "$replicas" = "0" ] && replicas=1
  kubectl -n "$ns" annotate "deployment/$deploy" --overwrite "${RESTORE_ANN}=${replicas}" >/dev/null || {
    log "target=$name result=failed reason=marker_failed"; FAILED=1; return 0; }
  kubectl -n "$ns" scale "deployment/$deploy" --replicas=0 >/dev/null || {
    log "target=$name result=failed reason=scale_down_failed"; FAILED=1
    kubectl -n "$ns" annotate "deployment/$deploy" "${RESTORE_ANN}-" >/dev/null; return 0; }
  kubectl -n "$ns" wait --for=delete pod -l "$label" --timeout=300s >/dev/null 2>&1
  jobname="fsck-${name}-$(now)"
  if kubectl -n "$ns" create job "$jobname" --from="cronjob/fuzeinfra-fsck-${name}" >/dev/null; then
    while [ "$waited" -lt "$JOB_TIMEOUT_SECONDS" ]; do
      if [ "$(kubectl -n "$ns" get "job/$jobname" -o 'jsonpath={.status.succeeded}' 2>/dev/null)" = "1" ]; then rc=0; break; fi
      if [ -n "$(kubectl -n "$ns" get "job/$jobname" -o 'jsonpath={.status.failed}' 2>/dev/null)" ]; then break; fi
      sleep "${POLL_SECONDS:-10}"; waited=$((waited + ${POLL_SECONDS:-10}))
    done
  fi
  # Always restore, success or not: leaving the workload at 0 is strictly worse.
  kubectl -n "$ns" annotate "deployment/$deploy" --overwrite "${LAST_ANN}=$(now)" >/dev/null 2>&1
  restore_replicas "$ns" "$deploy" "$replicas" || { log "target=$name result=failed reason=restore_replicas_failed"; FAILED=1; return 0; }
  if [ "$rc" = 0 ]; then
    log "target=$name result=repaired job=$jobname replicas=$replicas"
  else
    log "target=$name result=failed reason=fsck_job_not_successful job=$jobname"; FAILED=1
  fi
}

while IFS= read -r line; do
  handle_target "$line"
done <<<"${TARGETS:-}"

exit "$FAILED"
