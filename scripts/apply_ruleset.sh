#!/usr/bin/env bash
# Create, ADOPT, or update the canonical "Protect default branch" ruleset.
#
# Usage: apply_ruleset.sh <repo> [require_signatures:true|false] [ctx1,ctx2,...]
#        DRY_RUN=1 apply_ruleset.sh <repo>     # report what would change, write nothing
#
# FOUR HAZARDS THIS EXISTS TO AVOID. All four were live in the fleet; none is
# hypothetical (#4 confirmed live 2026-08-31 — see below).
#
# 1. NAME DRIFT CREATES A RIVAL RULESET. The previous version matched only on an
#    exact name. FuzeFront's ruleset is called "Protect Master", so a run against
#    it found nothing named "Protect default branch" and would have CREATED one,
#    leaving two active rulesets on the same branch and neither obviously
#    authoritative. The same drift made FuzeFront invisible to every
#    name-filtered audit. A ruleset already targeting the default branch is now
#    ADOPTED — renamed in place by PUTting onto its id — never duplicated.
#
# 2. PROPAGATION THAT WEAKENS THE STRICTEST REPO. The check list is an argument
#    with a 6-context default. FuzeFront requires 11, including
#    gate-frontend-build, gate-ds-conformance and gate-sealed-keys. A fleet-wide
#    sync passing the default would have silently REMOVED five real gates from
#    the highest-blast-radius repo and reported success doing it. Contexts are
#    therefore UNIONED with what the repo already requires: the canonical set is
#    a FLOOR, never a ceiling. Dropping a check must be a deliberate per-repo
#    act, not a side effect of standardisation.
#
# 3. CHANGING REVIEW POLICY AS A SIDE EFFECT. The pull_request rule decides
#    whether an agent-opened PR can ever merge. By default it is read from the
#    repo's CURRENT ruleset and carried forward untouched; only a repo with no
#    ruleset at all gets the canonical no-human-reviewer rule below. Standardising
#    a NAME must not quietly retune who may approve a merge.
#    The ONE sanctioned exception is EXPLICIT and loud: LOWER_REVIEW_POLICY=1
#    writes the canonical pull_request rule (required_approving_review_count: 0,
#    human-review booleans false — the no-human-reviewer policy, hardening §1/§1.2),
#    printing the old->new review count and each gate it disables. It still only
#    touches the pull_request rule — signatures, the check set and bypass_actors
#    are untouched — so lowering review can never, as a side effect, drop a gate.
#    The weekly fleet sync (ruleset_sync.py) stays strengthen-only and will NEVER
#    perform this downgrade; it is this explicit single-repo path only.
#
# 4. BYPASS_ACTORS WAS A REPLACE, NOT A MERGE. Every PUT/POST from this script used
#    to hardcode "bypass_actors" to exactly [RepositoryRole:5, Integration:1236702],
#    unconditionally overwriting whatever the repo already had. That silently
#    stripped any DeployKey bypass entry added by
#    scripts/register-design-approval-key.sh (§5a of hardening-convention.md — the
#    design-first frames pipeline's write path) and any additional Integration
#    (GitHub App) entry a repo had gained since. Confirmed live 2026-08-31: 14+
#    fleet repos already carry a `{"actor_type":"DeployKey","actor_id":null}` entry
#    plus `Integration:4150637` alongside the two canonical actors — a hardcoded
#    replace here would have deleted all of them the next time this script ran.
#    Fixed the same way required_status_checks is handled above: bypass_actors is
#    now READ from the repo's current ruleset and UNIONED with the two canonical
#    entries (deduped by actor_type+actor_id) — this script can only ever ADD a
#    bypass actor, never remove one. See governance/ruleset-ratchet.json for the
#    now-stale 2026-08-25 audit this superseded (bypass_actors is written now, and
#    verified non-null fleet-wide) and register-design-approval-key.sh for the
#    read-modify-write pattern this mirrors.
#
# 5. REPO LOOKUP WAS CASE-SENSITIVE, SILENTLY. governance/required-checks.json's
#    `repos` keys are inconsistently cased (FuzeSDLC/FuzeFront vs
#    fuzecall/fuzeplan/...), while GitHub repo names are case-insensitive and this
#    script's own `apply-ruleset.yml` caller documents `repo` as e.g.
#    `FuzeOne/FuzeFinance` — the natural capitalized form. An exact-key miss used
#    to fall straight through to `fleet.required_now` with NO signal, silently
#    applying the WEAKER fleet-default policy to a repo that has its own
#    required_now. Confirmed live: dispatching with `repo: FuzeOne/FuzeCall`
#    applied only the 6 fleet-default gates, omitting a repo-specific context that
#    same run was meant to add. Fixed below: case-insensitive match first, loud
#    `::warning::` fallback only when truly no entry exists (exact or
#    case-insensitive) — a genuine typo still surfaces, a case difference no
#    longer silently degrades the applied policy.
set -euo pipefail

OWNER=izzywdev
REPO="$1"
SIGN="${2:-true}"
NAME="Protect default branch"
AGENT_NAME="Restrict agent branch creation"   # a different ruleset; see the candidate filter below
DRY_RUN="${DRY_RUN:-0}"
POLICY="$(dirname "$0")/../governance/required-checks.json"

# THE CONTEXT LIST COMES FROM THE POLICY FILE, NOT FROM A DEFAULT IN THIS SCRIPT.
#
# It used to be a hardcoded six-context default here, while governance/ruleset.json
# declared seven (including gate-actionlint, which exists in exactly ONE repo's Harden
# Gate). So the canonical JSON was a shape template no repo was ever configured from,
# and the operative list lived in a shell default that nobody reads as policy — and
# applying ruleset.json literally to any repo but FuzeSDLC would have required a job
# 18 of 19 repos do not have, deadlocking every one of them.
#
# governance/required-checks.json is now the single source: per-repo `required_now`,
# falling back to `fleet.required_now`. See governance/required-checks.md. The
# resolved set here is a FLOOR — it is UNIONED below with whatever the repo already
# requires, never used to shrink it.
if [ -n "${3:-}" ]; then
  CTXS="$3"
  echo "  $REPO: contexts overridden on the command line — policy file NOT consulted"
else
  CTXS=$(python3 - "$POLICY" "$REPO" <<'PY_CTX'
import json, sys
policy, repo = json.load(open(sys.argv[1])), sys.argv[2]
repos = policy.get("repos", {})
cfg = repos.get(repo)
if cfg is None:
    # See hazard 5 above: case-insensitive fallback before giving up on a
    # repo-specific policy entry.
    match = next((k for k in repos if k.lower() == repo.lower()), None)
    if match is not None:
        print(f"::notice::{repo}: matched policy entry '{match}' case-insensitively — pass the exact key to silence this.", file=sys.stderr)
        cfg = repos[match]
    else:
        print(f"::warning::{repo}: no repos[] entry (exact or case-insensitive) in the policy — using fleet.required_now. If this repo has its own required_now, this call used the wrong name.", file=sys.stderr)
        cfg = {}
ctxs = cfg.get("required_now") or policy["fleet"]["required_now"]
never = policy.get("never_require", {})
for c in ctxs:
    if c in never:
        sys.exit(f"never_require context '{c}' is listed for {repo}: {never[c]}")
print(",".join(ctxs))
PY_CTX
) || { echo "  $REPO: could not read $POLICY — refusing to apply"; exit 1; }
fi

rulesets_json=$(gh api "repos/$OWNER/$REPO/rulesets" 2>/dev/null || echo '[]')

# --- discover: canonical name first, else adopt the default-branch ruleset ----
existing=$(printf '%s' "$rulesets_json" | jq -r ".[] | select(.name==\"$NAME\") | .id" | head -1)
adopted_from=""

if [ -z "$existing" ]; then
  # The agent-branch ruleset (governance/agent-branch-ruleset.md) is a SECOND, independent branch
  # ruleset on every repo, managed by scripts/agent_branch_ruleset_sync.py. It targets
  # refs/heads/claude/** + fuze/**, not the default branch, so it must never be counted as a
  # candidate for adoption — without this exclusion every repo whose default-branch ruleset is not
  # named exactly '$NAME' (FuzeFront: "Protect Master") would hit the "refusing to guess" exit below
  # the moment the agent-branch ruleset exists.
  mapfile -t candidates < <(printf '%s' "$rulesets_json" \
    | jq -r --arg skip "$AGENT_NAME" '.[] | select(.target=="branch" and .name != $skip) | "\(.id)\t\(.name)"')
  if [ "${#candidates[@]}" -gt 1 ]; then
    echo "::error::$REPO has ${#candidates[@]} branch rulesets and none named '$NAME':" >&2
    printf '    %s\n' "${candidates[@]}" >&2
    echo "    Refusing to guess which is authoritative. Rename the right one, then re-run." >&2
    exit 1
  fi
  if [ "${#candidates[@]}" -eq 1 ]; then
    existing="${candidates[0]%%$'\t'*}"
    adopted_from="${candidates[0]#*$'\t'}"
  fi
fi

# --- carry forward what the repo already enforces -----------------------------
current_json='{}'
if [ -n "$existing" ]; then
  current_json=$(gh api "repos/$OWNER/$REPO/rulesets/$existing" 2>/dev/null || echo '{}')
fi

current_ctxs=$(printf '%s' "$current_json" \
  | jq -r '[.rules[]?|select(.type=="required_status_checks")|.parameters.required_status_checks[].context]|join(",")')

merged=$(printf '%s\n%s\n' "${CTXS//,/$'\n'}" "${current_ctxs//,/$'\n'}" \
  | grep -v '^$' | sort -u | paste -sd, -)

# Announce a preserved superset explicitly. In a log a silent superset looks
# exactly like a silent subset, and only one of them is safe.
kept=$(comm -13 <(printf '%s\n' "${CTXS//,/$'\n'}" | grep -v '^$' | sort -u) \
                <(printf '%s\n' "${current_ctxs//,/$'\n'}" | grep -v '^$' | sort -u) | paste -sd, -)
[ -n "$kept" ] && echo "  $REPO: preserving repo-specific checks: $kept"

checks=""
IFS=',' read -ra arr <<< "$merged"
for c in "${arr[@]}"; do
  [ -z "$c" ] && continue
  checks+="{\"context\":\"$c\",\"integration_id\":15368},"
done
checks="${checks%,}"

# Canonical no-human-reviewer pull_request rule (governance/ruleset.json; hardening §1).
# required_approving_review_count: 0 + every human-review boolean false. Assurance is the
# required_status_checks matrix + required_signatures, NOT a person approving. A brand-new
# repo (no existing ruleset) gets this by default.
canonical_pr_rule='{ "type": "pull_request", "parameters": {
        "required_approving_review_count": 0,
        "dismiss_stale_reviews_on_push": false,
        "require_code_owner_review": false,
        "require_last_push_approval": false,
        "required_review_thread_resolution": false,
        "require_extra_approval_for_unattributed_changes": false,
        "required_reviewers": [],
        "allowed_merge_methods": ["merge","squash","rebase"] } }'

# Hazard 3: reuse the repo's existing pull_request rule verbatim when it has one — a review
# policy change is NOT a side effect of standardising a name. The ONE sanctioned downgrade is
# explicit: LOWER_REVIEW_POLICY=1 writes the canonical no-human-reviewer rule above instead of
# carrying the existing one forward (hardening §1.2), logging exactly what it changes. This
# only ever touches the pull_request rule; signatures / checks / bypass_actors are unaffected.
pr_rule=$(printf '%s' "$current_json" | jq -c '.rules[]?|select(.type=="pull_request")')
if [ -z "$pr_rule" ]; then
  pr_rule="$canonical_pr_rule"
elif [ "${LOWER_REVIEW_POLICY:-0}" = "1" ]; then
  old_count=$(printf '%s' "$pr_rule" | jq -r '.parameters.required_approving_review_count // 0')
  old_bools=$(printf '%s' "$pr_rule" | jq -r '.parameters|to_entries|map(select(.value==true and (.key|test("require|dismiss"))))|map(.key)|join(",")')
  echo "::warning::$REPO: LOWER_REVIEW_POLICY — applying no-human-reviewer pull_request rule (hardening §1.2)."
  echo "  $REPO: required_approving_review_count: $old_count -> 0"
  [ -n "$old_bools" ] && echo "  $REPO: disabling human-review gates: $old_bools -> false"
  echo "  $REPO: UNCHANGED by this downgrade: required_signatures, the required-check set, bypass_actors."
  pr_rule="$canonical_pr_rule"
else
  # Existing rule preserved verbatim. If it still requires review, say so and name the fix,
  # so a stuck auto-merge is diagnosable rather than mysterious.
  cur_count=$(printf '%s' "$pr_rule" | jq -r '.parameters.required_approving_review_count // 0')
  if [ "$cur_count" != "0" ]; then
    echo "  $REPO: pull_request rule preserved verbatim (review count=$cur_count). To enact the"
    echo "  $REPO: no-human-reviewer policy, re-run with LOWER_REVIEW_POLICY=1 (hardening §1.2)."
  fi
fi

# Turning on required_signatures is not a formatting change: it makes the next
# unsigned push to the default branch FAIL. Several release workflows in this
# fleet push directly to master, and at least one demonstrably pushes UNSIGNED —
# FuzeFront's master carries 0c66c636 by `fuzefront-release` with
# verification.reason == "unsigned". Enabling signatures there would have broken
# the deploy pipeline on the next release, and the failure would have surfaced
# as a mysterious rejected push rather than as this change.
#
# So the precondition is CHECKED, not documented: if the current default-branch
# HEAD is unsigned, refuse to switch signatures on and name the commit. Set
# ALLOW_UNSIGNED_HEAD=1 to override once the release path is fixed.
sig_currently_on=$(printf '%s' "$current_json" | jq -r '[.rules[]?|select(.type=="required_signatures")]|length>0')
if [ "$SIGN" = "true" ] && [ "$sig_currently_on" != "true" ] && [ "${ALLOW_UNSIGNED_HEAD:-0}" != "1" ]; then
  head_state=$(gh api "repos/$OWNER/$REPO/commits/HEAD" \
    --jq '"\(.commit.verification.verified)\t\(.commit.verification.reason)\t\(.sha[0:12])"' 2>/dev/null || echo "")
  if [ -n "$head_state" ] && [ "${head_state%%$'\t'*}" = "false" ]; then
    reason=$(printf '%s' "$head_state" | cut -f2); sha=$(printf '%s' "$head_state" | cut -f3)
    echo "::error::$REPO: refusing to enable required_signatures — the current default-branch HEAD ($sha) is UNSIGNED (reason: $reason)." >&2
    echo "    Enabling it now would reject the next push from whatever produced that commit, most likely the release workflow." >&2
    echo "    Fix the signing path first (commit via the GitHub API, or run under a GitHub App identity), then re-run with ALLOW_UNSIGNED_HEAD=1." >&2
    exit 1
  fi
fi

sig_rule=""
[ "$SIGN" = "true" ] && sig_rule='{ "type": "required_signatures" },'

# --- bypass_actors: READ-MODIFY-WRITE, never a bare replace (hazard 4) --------
canonical_bypass_json='[{"actor_id":5,"actor_type":"RepositoryRole","bypass_mode":"always"},{"actor_id":1236702,"actor_type":"Integration","bypass_mode":"always"}]'
existing_bypass_json=$(printf '%s' "$current_json" | jq -c '.bypass_actors // []')
bypass_actors_json=$(jq -c -n --argjson existing "$existing_bypass_json" --argjson canonical "$canonical_bypass_json" \
  '($existing + $canonical) | unique_by([.actor_type, (.actor_id // -1)])')
added_bypass=$(jq -r -n --argjson before "$existing_bypass_json" --argjson after "$bypass_actors_json" \
  '($after - $before) | map("\(.actor_type):\(.actor_id // "null")") | join(",")')
[ -n "$added_bypass" ] && echo "  $REPO: bypass_actors gaining canonical entries not yet present: $added_bypass"
kept_bypass=$(jq -r -n --argjson e "$existing_bypass_json" '$e | map("\(.actor_type):\(.actor_id // "null")") | join(",")')
[ -n "$kept_bypass" ] && echo "  $REPO: preserving existing bypass_actors verbatim: $kept_bypass"

read -r -d '' BODY <<JSON || true
{
  "name": "$NAME",
  "target": "branch",
  "enforcement": "active",
  "conditions": { "ref_name": { "include": ["~DEFAULT_BRANCH"], "exclude": [] } },
  "rules": [
    { "type": "deletion" },
    { "type": "non_fast_forward" },
    $sig_rule
    $pr_rule,
    { "type": "required_status_checks", "parameters": {
        "strict_required_status_checks_policy": true,
        "do_not_enforce_on_create": true,
        "required_status_checks": [ $checks ] } }
  ],
  "bypass_actors": $bypass_actors_json
}
JSON

# Fail before writing rather than sending GitHub something malformed.
printf '%s' "$BODY" | jq -e . >/dev/null || {
  echo "::error::$REPO: composed ruleset body is not valid JSON — refusing to apply." >&2
  exit 1
}

if [ "$DRY_RUN" = "1" ]; then
  if   [ -n "$adopted_from" ]; then echo "  $REPO: WOULD ADOPT ruleset $existing ('$adopted_from' -> '$NAME')"
  elif [ -n "$existing" ];     then echo "  $REPO: WOULD UPDATE ruleset $existing"
  else                              echo "  $REPO: WOULD CREATE ruleset '$NAME'"
  fi
  echo "  $REPO: sign=$SIGN checks=[$merged] bypass_actors=$bypass_actors_json"
  exit 0
fi

tmp=$(mktemp); printf '%s' "$BODY" > "$tmp"
apply() { # method path
  gh api -X "$1" "$2" --input "$tmp" \
    --jq '"\(.enforcement) id=\(.id) checks=[\([.rules[]|select(.type=="required_status_checks").parameters.required_status_checks[]?.context]|join(","))] sign=\([.rules[]|select(.type=="required_signatures")]|length>0)"' 2>&1
}

if [ -n "$adopted_from" ]; then
  echo "  $REPO: adopting ruleset $existing — renaming '$adopted_from' -> '$NAME'"
  apply PUT "repos/$OWNER/$REPO/rulesets/$existing"
elif [ -n "$existing" ]; then
  echo "  $REPO: updating ruleset $existing"
  apply PUT "repos/$OWNER/$REPO/rulesets/$existing"
else
  echo "  $REPO: creating ruleset"
  apply POST "repos/$OWNER/$REPO/rulesets"
fi
rm -f "$tmp"
