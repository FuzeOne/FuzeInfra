#!/usr/bin/env bash
# pick_runner.sh — the ONE implementation of the fleet's hosted-default runner chooser.
#
# Every `pick-runner` job in workflow-templates/ (and the hub's own copies) calls this through
# .github/actions/pick-runner. Do not re-inline it into a workflow: the inlined copies are how
# the literal `fuze-runner` label and the online-runner probe were copy-pasted into every
# template and then broke every repo except FuzeSDLC (governance/ci-runners.md).
#
# Inputs (environment):
#   FORCE_RUNNER     vars.HARDEN_GATE_RUNNER — force override, wins over everything.
#   CI_RUNNER_POOL   vars.CI_RUNNER_POOL     — per-repo override of the pool NAME.
#   IS_PRIVATE       github.event.repository.private ("true" / anything else).
#   OWNER            github.repository_owner.
#   BUDGET_TOKEN     secrets.CI_BUDGET_TOKEN — optional Actions-billing read token.
#   GITHUB_REPOSITORY, GITHUB_OUTPUT — set by the runner.
#
# Output: `runner=<label>` appended to $GITHUB_OUTPUT.
#
# Usage: pick_runner.sh            choose and emit
#        pick_runner.sh --pool     print the resolved pool name only (tests, debugging)
set -euo pipefail

# The repo's self-hosted ARC pool (scale-set name). Resolution order:
#   1. vars.CI_RUNNER_POOL, when set;
#   1b. `.fuze/manifest.json` ci.runner, when declared (mapped by declared_pool below);
#   2. a FuzeOne repo -> one of the two ORGANIZATION-scoped scale sets FuzeInfra registers
#      against https://github.com/FuzeOne (argocd/applications/arc-runners.yaml there):
#      `high-priority-runner` for the platform tier (FuzeSDLC, FuzeFront, FuzeInfra),
#      `low-priority-runner` for every other FuzeOne repo. The old per-repo sets
#      (`fuze-runner`, `fuzefinance`, ...) were registered against izzywdev/<repo>; since the
#      move to FuzeOne they serve nothing, and a job naming them queues forever;
#   3. any other owner (repos still under izzywdev) -> FuzeSDLC `fuze-runner`, otherwise the
#      lowercased repository name (MendysRobotics -> `mendysrobotics`).
# Keep in lockstep with scripts/bootstrap/lib/runner_pool.py (parity-tested).
derived_pool() {
  local slug="${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is not set}"
  local owner name
  owner="$(printf '%s' "${slug%%/*}" | tr '[:upper:]' '[:lower:]')"
  name="$(printf '%s' "${slug#*/}" | tr '[:upper:]' '[:lower:]')"
  if [ "${owner}" = "fuzeone" ]; then
    case "${name}" in
      fuzesdlc|fuzefront|fuzeinfra) printf '%s\n' "high-priority-runner" ;;
      *) printf '%s\n' "low-priority-runner" ;;
    esac
    return
  fi
  if [ "${name}" = "fuzesdlc" ]; then
    printf '%s\n' "fuze-runner"; return
  fi
  printf '%s\n' "${name}"
}

# The manifest's declared `ci.runner`, mapped onto a pool that exists exactly like
# runner_pool.resolve_declared: on a FuzeOne repo a retired per-repo name (`fuze-runner`,
# `fuzesdlc`, the repo's own lowercased name) becomes the org pool; elsewhere `fuze-runner` on
# any repo but FuzeSDLC becomes the repo's own pool; anything else is the repo's explicit
# choice and is kept. Empty when there is no manifest, no ci.runner, or a hosted label.
declared_pool() {
  local manifest="${FUZE_MANIFEST:-${GITHUB_WORKSPACE:+${GITHUB_WORKSPACE}/.fuze/manifest.json}}"
  [ -n "${manifest}" ] && [ -f "${manifest}" ] || return 0
  local declared
  declared="$(jq -r '.ci.runner // empty | strings' "${manifest}" 2>/dev/null || true)"
  [ -n "${declared}" ] || return 0
  # A GitHub-hosted label is not a self-hosted pool: the chooser's pool is the fallback for an
  # exhausted budget, where a hosted label never starts. Fall through to the derived pool.
  case "${declared}" in ubuntu-*|windows-*|macos-*) return 0 ;; esac
  local slug="${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is not set}"
  local owner name
  owner="$(printf '%s' "${slug%%/*}" | tr '[:upper:]' '[:lower:]')"
  name="$(printf '%s' "${slug#*/}" | tr '[:upper:]' '[:lower:]')"
  if [ "${owner}" = "fuzeone" ]; then
    case "${declared}" in
      fuze-runner|fuzesdlc|"${name}") derived_pool; return ;;
    esac
  elif [ "${declared}" = "fuze-runner" ]; then
    derived_pool; return
  fi
  printf '%s\n' "${declared}"
}

resolve_pool() {
  if [ -n "${CI_RUNNER_POOL:-}" ]; then
    printf '%s\n' "${CI_RUNNER_POOL}"; return
  fi
  local declared
  declared="$(declared_pool)"
  if [ -n "${declared}" ]; then
    printf '%s\n' "${declared}"; return
  fi
  derived_pool
}

if [ "${1:-}" = "--pool" ]; then
  resolve_pool; exit 0
fi

emit() { echo "runner=$1" >> "${GITHUB_OUTPUT:?GITHUB_OUTPUT is not set}"; echo "selected runner: $1"; }

if [ -n "${FORCE_RUNNER:-}" ]; then
  emit "${FORCE_RUNNER}"; exit 0
fi
# Public repos: Actions is free and unmetered — always hosted.
if [ "${IS_PRIVATE:-}" != "true" ]; then
  emit ubuntu-latest; exit 0
fi

pool="$(resolve_pool)"

# NO ONLINE-RUNNER PROBE, DELIBERATELY. The ARC scale sets run `minRunners: 0` and scale up
# from zero when a job names them, so an idle, healthy pool reports 0 runners online. The old
# probe read that as "down" and routed to ubuntu-latest, which on a budget-exhausted private
# repo never starts. A pool at 0 runners is available.
if [ -z "${BUDGET_TOKEN:-}" ]; then
  echo "::notice title=pick-runner::no CI_BUDGET_TOKEN; using the self-hosted pool '${pool}' (free, not budget-gated)"
  emit "${pool}"; exit 0
fi

resp="$(curl -sS -H "Authorization: Bearer ${BUDGET_TOKEN}" -H "Accept: application/vnd.github+json" "https://api.github.com/orgs/${OWNER}/settings/billing/actions" || true)"
used="$(printf '%s' "${resp}" | jq -r '.total_minutes_used // empty' 2>/dev/null || true)"
incl="$(printf '%s' "${resp}" | jq -r '.included_minutes // empty' 2>/dev/null || true)"
if printf '%s' "${used}" | grep -qE '^[0-9]+$' && printf '%s' "${incl}" | grep -qE '^[0-9]+$' && [ "${used}" -lt "${incl}" ]; then
  emit ubuntu-latest
else
  echo "::notice title=pick-runner::Actions budget exhausted or unreadable (used=${used:-?} incl=${incl:-?}) — using the self-hosted pool '${pool}'"
  emit "${pool}"
fi
