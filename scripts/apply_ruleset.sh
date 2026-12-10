#!/usr/bin/env bash
# Reads governance/required-checks.json for REPO and applies the required-status-checks
# policy to its GitHub ruleset named "Protect default branch", preserving every existing
# live context, bypass actor, and signatures rule.
#
# Usage:  apply_ruleset.sh REPO [required_signatures]
# DRY_RUN=1 to preview without writing.
set -euo pipefail

REPO="${1:?apply_ruleset.sh: REPO is required as the first argument}"
ORG="izzywdev"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
POLICY="$REPO_ROOT/governance/required-checks.json"

# 1. Discover the "Protect default branch" ruleset
rulesets_json="$(gh api "repos/$ORG/$REPO/rulesets")"
ruleset_id="$(printf '%s' "$rulesets_json" \
    | jq -r '.[] | select(.name == "Protect default branch") | .id')"
if [ -z "$ruleset_id" ]; then
    printf 'ERROR: no "Protect default branch" ruleset found for %s\n' "$REPO" >&2
    exit 1
fi

# 2. Fetch the full ruleset
full_json="$(gh api "repos/$ORG/$REPO/rulesets/$ruleset_id")"

# 3. Collect existing live contexts from the ruleset
live_checks="$(printf '%s' "$full_json" | jq -r '
    .rules[]
    | select(.type == "required_status_checks")
    | .parameters.required_status_checks[].context')"

# 4. Collect policy required_now for this repo (fleet defaults + repo-specific)
policy_checks="$(jq -r --arg r "$REPO" '
    [(.fleet.required_now // []),
     (.repos[$r].required_now // [])]
    | add | unique[]' "$POLICY")"

# 5. Union: all live contexts plus everything the policy requires
merged="$( (printf '%s\n' "$live_checks"; printf '%s\n' "$policy_checks") \
    | sort -u | grep -v '^[[:space:]]*$')"
checks_csv="$(printf '%s' "$merged" | tr '\n' ',' | sed 's/,$//')"

# 6. Carry forward required_signatures
sign="$(printf '%s' "$full_json" | jq -r '
    if (.rules | map(select(.type == "required_signatures")) | length) > 0
    then "true" else "false" end')"

# 7. Carry forward bypass actors
actors="$(printf '%s' "$full_json" | jq -r '
    .bypass_actors[] | "\(.actor_type):\(.actor_id // "null")"')"

if [ "${DRY_RUN:-}" = "1" ]; then
    printf 'WOULD UPDATE ruleset %s\n' "$ruleset_id"
    printf 'checks=[%s]\n' "$checks_csv"
    printf 'sign=%s\n' "$sign"
    printf '%s\n' "$actors"
else
    printf 'ERROR: live write mode is not yet implemented\n' >&2
    exit 1
fi
