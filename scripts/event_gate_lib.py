#!/usr/bin/env python3
"""Shared plumbing for the three data-consistency event gates.

Used by `gate_event_envelope.py`, `gate_outbox.py` and `gate_idempotent_consumer.py`
(governance/data-consistency-standard.md §3, §4, §11). It is a library, not a gate: it has
no verdict of its own, which is why it is not named `gate_*.py` (the gate-script partition in
test_bootstrap_gate_scripts.py is over gate scripts only). It is installed beside them by
the same capability (scripts/bootstrap/caps/workflows.py EVENT_GATE_SCRIPTS); a gate that
cannot import it fails CLOSED with a message naming this file.

WHAT IS SHARED, AND WHY IT IS SHARED RATHER THAN COPIED
-------------------------------------------------------
All three gates are the same shape — a ratchet over a set of named findings:

    policy = { owner, $comment[], min<Floor>, knownUnhandled[], exempt[{name, reason}] }
    finding NOT in knownUnhandled/exempt      -> FAIL   (new debt is never accepted)
    finding in knownUnhandled                 -> warn   (inherited debt, tracked)
    knownUnhandled entry with NO finding      -> FAIL   (the ratchet only shrinks)
    exempt entry that matches nothing         -> FAIL   (a stale exemption cannot outlive its subject)
    name in BOTH lists                        -> FAIL   (mutually exclusive decisions)
    exempt reason < 40 chars                  -> FAIL   (a label is not a reason; standard §13)
    scanned fewer things than the floor       -> FAIL   (a gate that checked nothing did not pass)
    policy / input unreadable                 -> FAIL   (fail closed; absence is not permission)

Three copies of that logic is three places for the ratchet to quietly stop being one — the
exact way FuzeFront's gate-microservice-events header says a gate becomes decorative. One
implementation, one self-test (test_event_gate_lib.py), three thin callers.

Stdlib only, Python 3.12.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
from collections.abc import Iterable, Iterator

#: `baseline-pending` (the SEEDED template): ratchet findings are reported + warned, exit 0, until
#: the repo commits its baseline and flips to `ratchet`. Fail-closed rules (missing/malformed
#: policy, unreadable input, below-floor scan, stale exempt) FAIL in BOTH modes.
MODES = ("baseline-pending", "ratchet")

#: A reason shorter than this is a label, not a reason (standard §13).
MIN_REASON_LEN = 40

SKIP_DIR_NAMES = frozenset({
    "node_modules", "dist", "build", "coverage", ".git", ".venv", "venv", "env", "__pycache__",
    ".next", ".turbo", ".cache", "vendor", "site-packages", ".tox", ".mypy_cache",
    ".pytest_cache", ".fuzesdlc-canonical",
})

#: Non-production code never counts as a violation: a test that drives a producer or a
#: consumer directly is how the runtime itself is tested. Overridable per repo through the
#: policy's `excludeGlobs` (replaces) — see `scan_config`.
DEFAULT_EXCLUDE_GLOBS = (
    "**/*.test.*", "**/*.spec.*", "**/*.d.ts", "**/__tests__/**", "**/__mocks__/**",
    "**/tests/**", "**/test/**", "**/e2e/**", "**/test_*.py", "**/*_test.py", "**/conftest.py",
)

DEFAULT_EXTENSIONS = (".ts", ".tsx", ".js", ".mjs", ".cjs", ".jsx", ".py")


class GateInputError(Exception):
    """Unreadable / malformed input. The gate turns this into exit 1 — never a skip."""


# ── glob matching ────────────────────────────────────────────────────────────

def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """`**` crosses directories, `*` and `?` do not. `**/x` also matches a top-level `x`."""
    out, i, n = [], 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern[i:i + 3] == "**/":
                out.append("(?:.*/)?")
                i += 3
                continue
            if pattern[i:i + 2] == "**":
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$")


def matches_any(patterns: Iterable[str], rel: str) -> bool:
    return any(glob_to_regex(p).match(rel) for p in patterns)


# ── policy ───────────────────────────────────────────────────────────────────

def load_policy(path: str) -> dict:
    """Read the policy. Missing, unreadable, non-JSON or non-object => GateInputError."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        raise GateInputError(
            f"policy file {path} is missing. A missing policy is the strictest posture, not "
            f"'no policy': copy the template from FuzeSDLC governance/ (sdlc-bootstrap seeds it) "
            f"and set the repo's own values."
        ) from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise GateInputError(f"policy file {path} is unreadable or not valid JSON: {e}") from None
    if not isinstance(data, dict):
        raise GateInputError(f"policy file {path} must be a JSON object.")
    return data


def validate_policy(policy: dict, *, floor_key: str) -> list[str]:
    """Structural validation shared by every gate. Returns error strings (empty == valid)."""
    errors: list[str] = []
    owner = policy.get("owner")
    if not isinstance(owner, str) or not owner.strip():
        errors.append("policy.owner must be a non-empty string (who answers for this ratchet).")
    if not isinstance(policy.get("$comment"), list) or not policy.get("$comment"):
        errors.append("policy.$comment must be a non-empty array of lines explaining the entries.")

    if policy.get("mode") not in MODES:
        errors.append(
            f"policy.mode must be one of {list(MODES)} (got {policy.get('mode')!r}). `baseline-pending` "
            f"is the seeded template's value: the gate runs the full scan and reports, but a ratchet "
            f"finding does not fail it. `ratchet` enforces. There is no third, silent state."
        )

    floor = policy.get(floor_key)
    if not isinstance(floor, int) or isinstance(floor, bool) or floor < 1:
        errors.append(
            f"policy.{floor_key} must be an integer >= 1 — the non-vacuity floor. A floor of 0 "
            f"(or none) lets a broken discovery pass by checking nothing."
        )

    known = policy.get("knownUnhandled")
    if not isinstance(known, list) or not all(isinstance(k, str) and k for k in known):
        errors.append("policy.knownUnhandled must be an array of non-empty strings.")
        known = []
    elif len(set(known)) != len(known):
        errors.append("policy.knownUnhandled contains duplicates.")

    exempt = policy.get("exempt")
    names: list[str] = []
    if not isinstance(exempt, list):
        errors.append("policy.exempt must be an array of {name, reason}.")
    else:
        for i, e in enumerate(exempt):
            if not isinstance(e, dict) or not isinstance(e.get("name"), str) or not e["name"]:
                errors.append(f"policy.exempt[{i}] needs a non-empty string `name`.")
                continue
            reason = e.get("reason")
            if not isinstance(reason, str) or len(reason.strip()) < MIN_REASON_LEN:
                errors.append(
                    f"policy.exempt[{e['name']}]: reason must be a substantive string "
                    f"(>= {MIN_REASON_LEN} chars). A label is not a reason — state why the rule "
                    f"does not apply (standard §13)."
                )
            names.append(e["name"])
    both = sorted(set(names) & set(known))
    for b in both:
        errors.append(f"{b}: in BOTH exempt and knownUnhandled — mutually exclusive decisions.")
    return errors


# ── the ratchet ──────────────────────────────────────────────────────────────

def apply_ratchet(
    findings: dict[str, str],
    known: Iterable[str],
    exempt: Iterable[str],
    *,
    policy_rel: str,
    subject: str,
) -> tuple[list[str], list[str]]:
    """Turn raw findings into (failures, warnings).

    `findings` maps a finding NAME (a file path / a topic / `parity:<topic>`) to its message.
    Exempt names have already been removed by the caller; `exempt` is only used so a name that
    is listed as exempt but ALSO still yields a finding is not double-reported here.
    """
    known_set, exempt_set = set(known), set(exempt)
    failures: list[str] = []
    warnings: list[str] = []
    for name in sorted(findings):
        if name in exempt_set:
            continue
        (warnings if name in known_set else failures).append(f"{name}: {findings[name]}")
    for name in sorted(known_set - set(findings)):
        failures.append(
            f"{name}: now compliant (or no longer exists) but still listed in knownUnhandled. "
            f"Remove it from {policy_rel} — the ratchet only shrinks, and a fixed {subject} "
            f"must not stay exempted."
        )
    return failures, warnings


def emit(gate: str, hard: list[str], ratchet_failures: list[str], warnings: list[str], *,
         policy_rel: str, owner: str, summary: str, mode: str = "ratchet",
         suggested: Iterable[str] | None = None) -> int:
    """Print annotations and return the exit code.

    `hard` failures (floor, unreadable input, stale exemption) fail in EVERY mode.
    `ratchet_failures` (a new offender, a stale knownUnhandled entry) fail only in `ratchet`;
    in `baseline-pending` they are reported as warnings together with a suggested baseline.
    """
    pending = mode == "baseline-pending"
    for w in warnings:
        print(f"::warning title={gate}::{w}")
    for f in hard:
        print(f"::error title={gate}::{f}")
    for f in ratchet_failures:
        print(f"::{'warning' if pending else 'error'} title={gate}::{f}")
    failing = len(hard) + (0 if pending else len(ratchet_failures))
    print()
    print(f"{gate}: {summary}, {failing} failing, {len(warnings)} known-unhandled (warn), mode={mode}.")
    if pending:
        print(f"::warning title={gate}::mode is baseline-pending: {len(ratchet_failures)} finding(s) NOT "
              f"enforced. Commit this repo's baseline ({policy_rel}: replace knownUnhandled with the list "
              f"below, set the real paths/floor) and set \"mode\": \"ratchet\". Until then this gate does "
              f"not block a new offender.")
        print("\nsuggested knownUnhandled (replace, do not append):")
        print(suggested_known(suggested if suggested is not None else []))
    elif warnings:
        print(
            f"\nThe {len(warnings)} warning(s) above are pre-existing debt tracked in {policy_rel} "
            f"(owner {owner}). They do NOT fail this gate today, but the list is a ratchet: an "
            f"entry is only ever removed, never added. A NEW offender fails immediately."
        )
    if failing:
        print(f"\n{gate}: FAILING — see the ::error annotations above.")
        return 1
    print(f"{gate}: OK" + (" (baseline-pending)" if pending else ""))
    return 0


def fail_input(gate: str, message: str) -> int:
    print(f"::error title={gate}::{message}")
    print(f"\n{gate}: FAILING — unreadable/invalid input (fail closed).")
    return 1


def suggested_known(names: Iterable[str]) -> str:
    return json.dumps(sorted(set(names)), indent=2)


# ── source scanning ──────────────────────────────────────────────────────────

_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT = re.compile(r"(?<![:\\\"'`])//[^\n]*")
_HASH_COMMENT = re.compile(r"(?m)^[ \t]*#[^\n]*|(?<=[ \t])#[^\n'\"]*$")


def strip_comments(text: str, ext: str) -> str:
    """Blank out comments (keeping line structure) so prose naming `producer.send(` is not a hit.

    Deliberately simple and conservative: it does not parse strings. A `//` inside a URL is
    protected by the preceding-colon guard; a pattern inside a string literal is still seen,
    which errs toward reporting — the safe direction for a gate.
    """
    def blank(m: re.Match[str]) -> str:
        return re.sub(r"[^\n]", " ", m.group(0))

    if ext == ".py":
        # Docstrings are string literals, not comments; strip triple-quoted blocks too — prose
        # in a module docstring naming `producer.send(` is the commonest false positive.
        text = re.sub(r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'', blank, text)
        return _HASH_COMMENT.sub(blank, text)
    return _LINE_COMMENT.sub(blank, _BLOCK_COMMENT.sub(blank, text))


def scan_config(policy: dict) -> dict:
    """Normalised scan settings from a policy, with validation errors raised, not skipped."""
    scan = policy.get("scan", {})
    if not isinstance(scan, dict):
        raise GateInputError("policy.scan must be an object.")
    roots = scan.get("roots", ["."])
    if not isinstance(roots, list) or not roots or not all(isinstance(r, str) for r in roots):
        raise GateInputError("policy.scan.roots must be a non-empty array of directory paths.")
    exts = scan.get("extensions", list(DEFAULT_EXTENSIONS))
    excl = scan.get("excludeGlobs", list(DEFAULT_EXCLUDE_GLOBS))
    skip = scan.get("skipDirs", sorted(SKIP_DIR_NAMES))
    for key, val in (("extensions", exts), ("excludeGlobs", excl), ("skipDirs", skip)):
        if not isinstance(val, list) or not all(isinstance(v, str) for v in val):
            raise GateInputError(f"policy.scan.{key} must be an array of strings.")
    extra = policy.get("exclude", [])
    if not isinstance(extra, list) or not all(isinstance(g, str) and g for g in extra):
        raise GateInputError("policy.exclude must be an array of path globs (e.g. vendored trees).")
    return {"roots": roots, "extensions": tuple(exts), "excludeGlobs": list(excl) + extra,
            "skipDirs": set(skip)}


def walk_source(repo: str, cfg: dict) -> Iterator[tuple[str, str | None, str | None]]:
    """Yield (relpath, text, error). `error` is set (text None) for an unreadable file."""
    exclude = [glob_to_regex(g) for g in cfg["excludeGlobs"]]
    seen: set[str] = set()
    for root in cfg["roots"]:
        base = os.path.join(repo, root)
        if not os.path.isdir(base):
            raise GateInputError(f"policy.scan.roots entry {root!r} is not a directory under {repo}.")
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in cfg["skipDirs"])
            for fn in sorted(filenames):
                if not fn.endswith(cfg["extensions"]):
                    continue
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, repo).replace(os.sep, "/")
                if rel in seen or any(rx.match(rel) for rx in exclude):
                    continue
                seen.add(rel)
                try:
                    with open(full, encoding="utf-8") as fh:
                        yield rel, fh.read(), None
                except (OSError, UnicodeDecodeError) as e:
                    yield rel, None, str(e)


def run_scan_gate(
    *,
    gate: str,
    repo: str,
    policy_path: str,
    report: bool,
    subject: str,
    find: "callable",
    doc: str,
) -> int:
    """The whole of a file-scanning gate (outbox, idempotent-consumer) around `find`.

    `find(rel, stripped_text, ext) -> list[str]` returns the human descriptions of each
    offending call in one file; an empty list means the file is clean.
    """
    policy_rel = os.path.relpath(policy_path, repo).replace(os.sep, "/")
    try:
        policy = load_policy(policy_path)
    except GateInputError as e:
        if not report:
            return fail_input(gate, str(e))
        print(f"NOTE: {e}\n      (--report continues with an empty policy so the current debt can be listed)\n")
        policy = {}
    if not report:
        errs = validate_policy(policy, floor_key="minFilesScanned")
        errs += _validate_scan_policy(policy)
        if errs:
            for e in errs:
                print(f"::error title={gate}::{e}")
            print(f"\n{gate}: FAILING — policy is malformed (see above).")
            return 1
    try:
        cfg = scan_config(policy)
        allowed = _str_list(policy, "allowedPaths")
    except GateInputError as e:
        return fail_input(gate, str(e))

    exempt_globs = [e["name"] for e in policy.get("exempt", []) if isinstance(e, dict) and "name" in e]
    known = [k for k in policy.get("knownUnhandled", []) if isinstance(k, str)]

    scanned = 0
    findings: dict[str, str] = {}
    unreadable: list[str] = []
    allowed_hits = 0
    exempt_hit = {g: False for g in exempt_globs}
    for rel, text, err in walk_source(repo, cfg):
        if err is not None:
            unreadable.append(f"{rel}: {err}")
            continue
        scanned += 1
        ext = os.path.splitext(rel)[1]
        hits = find(rel, strip_comments(text or "", ext), ext)
        if not hits:
            continue
        if matches_any(allowed, rel):
            allowed_hits += 1
            continue
        matched = [g for g in exempt_globs if matches_any([g], rel)]
        if matched:
            for g in matched:
                exempt_hit[g] = True
            continue
        findings[rel] = "; ".join(hits)

    if report:
        print(f"{gate} --report — scanned {scanned} source file(s) under {', '.join(cfg['roots'])}")
        print(f"  allowed paths : {', '.join(allowed) or '(none)'}  ({allowed_hits} file(s) with a call, tolerated)")
        print(f"  exempt        : {', '.join(exempt_globs) or '(none)'}")
        print(f"  OFFENDING FILES ({len(findings)}):")
        for rel in sorted(findings):
            tag = "known " if rel in known else "NEW   "
            print(f"    {tag} {rel}\n           {findings[rel]}")
        for u in unreadable:
            print(f"  UNREADABLE: {u}")
        print("\n  suggested knownUnhandled (replace, do not append, when seeding a repo):")
        print("  " + suggested_known(findings).replace("\n", "\n  "))
        print(f"\n  doc: {doc}")
        return 1 if unreadable else 0

    hard: list[str] = [f"unreadable source file {u} — a file the gate cannot read is a file it cannot clear." for u in unreadable]
    floor = policy["minFilesScanned"]
    if scanned < floor:
        hard.append(
            f"scanned only {scanned} source file(s); policy floor minFilesScanned is {floor}. "
            f"Discovery is probably broken (a moved source tree, a wrong scan.roots, an "
            f"over-broad exclude/excludeGlobs). If files were genuinely removed, lower the floor in the "
            f"same PR so the drop is reviewed — a gate that checked nothing did not pass."
        )
    for g, hit in exempt_hit.items():
        if not hit:
            hard.append(
                f"exempt[{g}]: matches no offending file — a stale exemption cannot outlive its "
                f"subject. Remove it from {policy_rel}."
            )
    rf, rw = apply_ratchet(findings, known, set(), policy_rel=policy_rel, subject=subject)
    return emit(gate, hard, rf, rw, policy_rel=policy_rel, owner=policy["owner"], mode=policy["mode"],
                suggested=findings,
                summary=f"{scanned} file(s) scanned, {allowed_hits} allowed-path call site(s), "
                        f"{len(exempt_globs)} exempt glob(s)")


def _str_list(policy: dict, key: str) -> list[str]:
    val = policy.get(key, [])
    if not isinstance(val, list) or not all(isinstance(v, str) for v in val):
        raise GateInputError(f"policy.{key} must be an array of strings.")
    return val


def _validate_scan_policy(policy: dict) -> list[str]:
    errs = []
    try:
        _str_list(policy, "allowedPaths")
    except GateInputError as e:
        errs.append(str(e))
    if "allowedPaths" not in policy:
        errs.append("policy.allowedPaths is required (use [] if no path is allowed) — it is the "
                    "declared relay/runtime location; leaving it implicit hides the decision.")
    return errs
