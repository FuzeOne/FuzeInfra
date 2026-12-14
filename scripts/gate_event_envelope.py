#!/usr/bin/env python3
"""gate-event-envelope — every registered topic is on envelope v2, and TS/Python registries agree.

Enforces data-consistency-standard.md §3 ("Envelope v2") and the registry-parity row of §11.
Status: RATCHET — new topics must be v2 immediately, existing v1 topics are tracked debt.

WHAT THIS CATCHES, AND WHY NOTHING ELSE DOES
--------------------------------------------
A topic whose schema is still on the v1 envelope carries no `eventId` (so a consumer cannot
dedupe — standard §4.1) and no `aggregateId`/`aggregateVersion` (so it cannot order-guard —
§4.2). Nothing breaks when such a topic is added; the first symptom is a duplicate applied in
production. And when the TypeScript registry and its Python mirror disagree on the topic list,
a reference minted/validated by one language is rejected or unvalidated by the other — silently,
because "a topic with no entry is published without validation".

THE INPUTS (all configurable — nothing here is FuzeFront-specific)
------------------------------------------------------------------
policy.registry:
  path        TS registry file mapping topic -> schema identifier (FuzeFront:
              shared/src/kafka/registry.ts). Entries of the form `[TOPICS.X]: ident` or
              `'a.b.c': ident`.
  topicsPath  file defining the TOPICS constant (`X: 'a.b.c'`), to resolve `TOPICS.X`.
              Optional when the registry uses string literals only.
  schemasDir  directory searched (recursively, *.ts) for `export const <ident>`.
policy.envelope:
  v2Markers[]       regexes (default `\\bEnvelopeV2Schema\\b`, `\\bparseEnvelope\\b`); a schema
                    declaration whose source matches ANY is on v2
  requiredFields[]  alternatively, a declaration naming ALL of these identifiers is on v2
policy.parity:
  pythonMirror      path to the Python registry file or package directory, or null/absent file

HOW "ON v2" IS DECIDED
----------------------
The gate reads the schema's own declaration (from `export const <ident>` to the next top-level
`export`), following a bare alias (`= otherSchema;`) up to three hops, and checks it for a v2
marker or for every required field name. This is a STATIC, source-level decision: it cannot see
a schema constructed at run time. A schema that is on v2 but declared in a way the markers do
not recognise is a false failure, which is why the markers are policy data — widen them in the
repo's policy rather than weakening the gate.

PARITY
------
The Python mirror's topic list is every string literal shaped like a topic (`a.b[.c]`) whose
first segment is a domain that also appears in the TS registry (so `os.path`-style strings are
ignored). `.dlq` topics are ignored. A topic in TS but not Python is `parity:<topic>`; a topic in
Python but not TS is `parity-extra:<topic>`. If the mirror path does not exist the single
finding is `parity:python-mirror-missing`. It is NOT silently ignored and NOT silently green:
it needs a knownUnhandled entry (inherited debt) or an exempt entry with a reason (a repo that
will never have a Python side). Parity items live in the same knownUnhandled list as topics.

NON-VACUITY
-----------
`minTopics` is the expected topic count: a registry that parses to fewer topics than the floor
fails (a moved file or a changed registry shape would otherwise parse to nothing and pass).

POLICY (governance/event-envelope-policy.json, owned by the consuming repo)
---------------------------------------------------------------------------
  owner, $comment[], mode (`baseline-pending` | `ratchet`, required), minTopics, knownUnhandled[] (topics and `parity:*` items, SHRINK-ONLY),
  exempt[{name, reason>=40}] (a topic or a parity item; a name matching nothing FAILS),
  registry{}, envelope{}, parity{}, optional notApplicable{reason>=40}.

`notApplicable` is for a repo that has no event registry at all (it publishes no domain events).
It is reported loudly on every run, requires a substantive reason, and is mutually exclusive
with a configured registry — it is a declared decision, not a missing file.

MODES
-----
  (default)   verdict (exit 1 on a failing topic/parity item, stale ratchet entry, below-floor
              registry, malformed policy or unreadable input)
  --parity    verdict for the parity items only
  --report    list every topic with its envelope verdict + parity state + suggested
              knownUnhandled; exit 0 (1 if the registry itself is unreadable)
"""
from __future__ import annotations

import argparse
import ast
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import event_gate_lib as lib
except ImportError:  # pragma: no cover - exercised only on a broken install
    print("::error title=gate-event-envelope::scripts/event_gate_lib.py is missing. It is installed "
          "with this gate by sdlc-bootstrap — do NOT 'fix' this by skipping.")
    sys.exit(1)

GATE = "gate-event-envelope"
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_POLICY = os.path.join("governance", "event-envelope-policy.json")

TOPIC_LITERAL = re.compile(r"['\"]([a-z][a-z0-9-]*(?:\.[a-z0-9_-]+){1,3})['\"]")
REG_CONST = re.compile(r"\[\s*TOPICS\s*\.\s*([A-Z0-9_]+)\s*\]\s*:\s*([A-Za-z_$][\w$.]*)")
REG_LITERAL = re.compile(r"\[?\s*['\"]([a-z][a-z0-9-]*(?:\.[a-z0-9_-]+){1,3})['\"]\s*\]?\s*:\s*([A-Za-z_$][\w$.]*)")
TOPICS_ENTRY = re.compile(r"\b([A-Z][A-Z0-9_]*)\s*:\s*['\"]([^'\"]+)['\"]")

DEFAULT_REQUIRED_FIELDS = ("eventId", "aggregateType", "aggregateId", "aggregateVersion")
#: The real envelope-v2 contract names (FuzeFront PR #1290, @izzywdev/fuzefront-events). Still
#: policy data: a repo overrides `envelope.v2Markers` rather than weakening the gate.
DEFAULT_V2_MARKERS = (r"\bEnvelopeV2Schema\b", r"\bparseEnvelope\b")


def _read(path: str, what: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError) as e:
        raise lib.GateInputError(f"{what} {path} is missing or unreadable: {e}") from None


def parse_registry(repo: str, reg: dict) -> dict[str, str]:
    """topic -> schema identifier, from the TS registry. Raises GateInputError on any gap."""
    path = reg.get("path")
    if not isinstance(path, str) or not path:
        raise lib.GateInputError("policy.registry.path must be a path to the TS registry file.")
    text = lib.strip_comments(_read(os.path.join(repo, path), "event registry"), ".ts")
    consts: dict[str, str] = {}
    tp = reg.get("topicsPath")
    if tp:
        ttext = lib.strip_comments(_read(os.path.join(repo, tp), "TOPICS file"), ".ts")
        consts = {k: v for k, v in TOPICS_ENTRY.findall(ttext)}
    out: dict[str, str] = {}
    for const, ident in REG_CONST.findall(text):
        if const not in consts:
            raise lib.GateInputError(
                f"registry entry TOPICS.{const} cannot be resolved: not found in "
                f"policy.registry.topicsPath ({tp!r}). An unresolvable topic would silently drop "
                f"out of the gate."
            )
        out[consts[const]] = ident
    for topic, ident in REG_LITERAL.findall(text):
        out.setdefault(topic, ident)
    return out


def _schema_files(repo: str, schemas_dir: str) -> list[tuple[str, str]]:
    base = os.path.join(repo, schemas_dir)
    if not os.path.isdir(base):
        raise lib.GateInputError(f"policy.registry.schemasDir {schemas_dir!r} is not a directory.")
    files = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in lib.SKIP_DIR_NAMES)
        for fn in sorted(filenames):
            if fn.endswith(".ts") and not fn.endswith(".d.ts"):
                p = os.path.join(dirpath, fn)
                files.append((os.path.relpath(p, repo).replace(os.sep, "/"),
                              lib.strip_comments(_read(p, "schema file"), ".ts")))
    return files


def declaration(files: list[tuple[str, str]], ident: str) -> tuple[str, str] | None:
    """(file, source of `export const ident ...` up to the next top-level export)."""
    head = re.compile(r"^export\s+const\s+" + re.escape(ident) + r"\b", re.MULTILINE)
    for rel, text in files:
        m = head.search(text)
        if not m:
            continue
        nxt = re.compile(r"^export\s", re.MULTILINE).search(text, m.end())
        return rel, text[m.start(): nxt.start() if nxt else len(text)]
    return None


def on_v2(files: list[tuple[str, str]], ident: str, markers: list[re.Pattern[str]],
          required: tuple[str, ...]) -> tuple[bool, str]:
    """Follow bare aliases up to 3 hops, then test the declaration. Returns (ok, why)."""
    seen = []
    for _ in range(4):
        d = declaration(files, ident)
        if d is None:
            return False, f"schema `{ident}` not found under schemasDir" + (
                f" (via {' -> '.join(seen)})" if seen else "")
        rel, src = d
        if any(m.search(src) for m in markers):
            return True, rel
        if required and all(re.search(r"\b" + re.escape(f) + r"\b", src) for f in required):
            return True, rel
        alias = re.match(r"^export\s+const\s+\w+\s*(?::[^=]+)?=\s*([A-Za-z_$][\w$]*)\s*;?\s*$",
                         src.strip(), re.DOTALL)
        if not alias:
            return False, f"{rel}: `{ident}` declares no v2 marker/required fields"
        seen.append(ident)
        ident = alias.group(1)
    return False, f"alias chain from `{seen[0]}` too deep (> 3 hops)"


def _python_sources(repo: str, path: str) -> list[tuple[str, str]] | None:
    """Return Python source files in a mirror file/package, excluding tests and generated dirs."""
    full = os.path.join(repo, path)
    if os.path.isfile(full):
        paths = [full]
    elif os.path.isdir(full):
        paths = []
        for dp, dn, fns in os.walk(full):
            dn[:] = sorted(d for d in dn if d not in lib.SKIP_DIR_NAMES and d not in ("tests", "test"))
            paths += [os.path.join(dp, f) for f in sorted(fns)
                      if f.endswith(".py") and not f.startswith("test_")]
    else:
        return None
    return [(p, _read(p, "Python mirror file")) for p in paths]


def _dict_expr(node):
    """Unwrap a literal dict or MappingProxyType(literal_dict) without executing Python."""
    if isinstance(node, ast.Dict):
        return node
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "MappingProxyType" and len(node.args) == 1):
        return _dict_expr(node.args[0])
    return None


def _assignment_value(tree, name):
    """Find module-level assignments to name, including annotated assignments."""
    found = []
    for node in tree.body:
        is_assignment = isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name for target in node.targets)
        is_annotated_assignment = (isinstance(node, ast.AnnAssign)
                                   and isinstance(node.target, ast.Name)
                                   and node.target.id == name)
        if is_assignment or is_annotated_assignment:
            found.append(node.value)
    return found


def _literal_string_mapping(node, label):
    """Read a literal string-to-string mapping; dynamic expressions fail closed."""
    mapping = _dict_expr(node)
    if mapping is None:
        raise lib.GateInputError(f"Python {label} is not a literal mapping.")
    out = {}
    for key, value in zip(mapping.keys, mapping.values):
        if (not isinstance(key, ast.Constant) or not isinstance(key.value, str)
                or not isinstance(value, ast.Constant) or not isinstance(value.value, str)):
            raise lib.GateInputError(f"Python {label} contains a non-literal key or value.")
        if key.value in out:
            raise lib.GateInputError(f"Python {label} contains duplicate key {key.value!r}.")
        out[key.value] = value.value
    return out


def python_topics(repo: str, path: str, domains: set[str] | None = None) -> set[str] | None:
    """Exact registered Python topics from SCHEMA_BY_TOPIC, not arbitrary topic-like strings.

    The registry may be a file or a package directory. Keys can be literal topic strings or
    ``TOPICS["CONSTANT"]`` references resolved from a literal TOPICS mapping in the same mirror.
    Parsing is static and never imports/executes consumer code. Unsupported dynamic registry
    shapes fail closed so a parser limitation cannot make parity appear green.
    """
    sources = _python_sources(repo, path)
    if sources is None:
        return None

    registries = []
    topic_maps = []
    for filename, text in sources:
        try:
            tree = ast.parse(text, filename=filename)
        except SyntaxError as exc:
            raise lib.GateInputError(f"cannot parse Python mirror {filename}: {exc}") from None
        registries.extend((filename, value) for value in _assignment_value(tree, "SCHEMA_BY_TOPIC"))
        topic_maps.extend((filename, value) for value in _assignment_value(tree, "TOPICS"))

    if len(registries) != 1:
        raise lib.GateInputError(
            f"Python mirror must define exactly one SCHEMA_BY_TOPIC registry; found {len(registries)}.")

    registry_node = _dict_expr(registries[0][1])
    if registry_node is None:
        raise lib.GateInputError("Python SCHEMA_BY_TOPIC is not a literal dict or MappingProxyType dict.")

    keys = []
    topic_refs = set()
    for key in registry_node.keys:
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            keys.append(("literal", key.value))
        elif (isinstance(key, ast.Subscript) and isinstance(key.value, ast.Name)
              and key.value.id == "TOPICS" and isinstance(key.slice, ast.Constant)
              and isinstance(key.slice.value, str)):
            topic_refs.add(key.slice.value)
            keys.append(("ref", key.slice.value))
        else:
            raise lib.GateInputError(
                "Python SCHEMA_BY_TOPIC contains a dynamic key; parity cannot be checked safely.")

    topic_map = {}
    if topic_refs:
        if len(topic_maps) != 1:
            raise lib.GateInputError(
                f"Python mirror must define exactly one literal TOPICS mapping; found {len(topic_maps)}.")
        topic_map = _literal_string_mapping(topic_maps[0][1], "TOPICS")
    missing = sorted(topic_refs - set(topic_map))
    if missing:
        raise lib.GateInputError("Python SCHEMA_BY_TOPIC references unknown TOPICS keys: "
                                 + ", ".join(missing))
    topics = {topic_map[key] if kind == "ref" else key for kind, key in keys}
    if domains is not None:
        topics = {topic for topic in topics
                  if topic.split(".", 1)[0] in domains and not topic.endswith(".dlq")}
    return topics


def _validate(policy: dict) -> list[str]:
    errs = lib.validate_policy(policy, floor_key="minTopics")
    na = policy.get("notApplicable")
    if na is not None:
        if not isinstance(na, dict) or len(str(na.get("reason", "")).strip()) < lib.MIN_REASON_LEN:
            errs.append(f"policy.notApplicable needs a `reason` of >= {lib.MIN_REASON_LEN} chars.")
        return errs
    reg = policy.get("registry")
    if not isinstance(reg, dict) or not isinstance(reg.get("path"), str) or not isinstance(reg.get("schemasDir"), str):
        errs.append("policy.registry must be an object with string `path` and `schemasDir`.")
    env = policy.get("envelope", {})
    if not isinstance(env, dict) or not isinstance(env.get("v2Markers", []), list):
        errs.append("policy.envelope.v2Markers must be an array of regex strings.")
    else:
        for m in env.get("v2Markers", []):
            try:
                re.compile(m)
            except (re.error, TypeError):
                errs.append(f"policy.envelope.v2Markers entry {m!r} is not a valid regex.")
    par = policy.get("parity")
    if not isinstance(par, dict) or not isinstance(par.get("pythonMirror"), str) or not par["pythonMirror"]:
        errs.append("policy.parity.pythonMirror must be a path string (it need not exist yet — "
                    "its absence is the `parity:python-mirror-missing` finding).")
    return errs


def evaluate(repo: str, policy: dict) -> tuple[dict[str, str], dict[str, str], dict]:
    """(topic findings, parity findings, facts). Raises GateInputError on unreadable input."""
    reg = policy["registry"]
    topics = parse_registry(repo, reg)
    files = _schema_files(repo, reg["schemasDir"])
    env = policy.get("envelope", {})
    markers = [re.compile(m) for m in env.get("v2Markers", DEFAULT_V2_MARKERS)]
    required = tuple(env.get("requiredFields", DEFAULT_REQUIRED_FIELDS))
    topic_findings: dict[str, str] = {}
    verdicts: dict[str, str] = {}
    for topic, ident in sorted(topics.items()):
        ok, why = on_v2(files, ident, markers, required)
        verdicts[topic] = ("v2  " if ok else "v1? ") + why
        if not ok:
            topic_findings[topic] = f"schema is not on envelope v2 ({why})."
    domains = {t.split(".")[0] for t in topics}
    py = python_topics(repo, policy["parity"]["pythonMirror"], domains)
    parity: dict[str, str] = {}
    if py is None:
        parity["parity:python-mirror-missing"] = (
            f"Python mirror {policy['parity']['pythonMirror']!r} does not exist, so TS<->Python "
            f"parity cannot be checked.")
    else:
        for t in sorted(set(topics) - py):
            parity[f"parity:{t}"] = "registered in the TS registry but absent from the Python mirror."
        for t in sorted(py - set(topics)):
            parity[f"parity-extra:{t}"] = "in the Python mirror but not in the TS registry."
    return topic_findings, parity, {"topics": topics, "verdicts": verdicts, "python": py}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=REPO_ROOT)
    ap.add_argument("--policy", default=None, help=f"default: <repo>/{DEFAULT_POLICY}")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--parity", action="store_true", help="verdict on TS<->Python parity items only")
    args = ap.parse_args(argv)
    repo = args.repo
    policy_path = args.policy or os.path.join(repo, DEFAULT_POLICY)
    policy_rel = os.path.relpath(policy_path, repo).replace(os.sep, "/")

    try:
        policy = lib.load_policy(policy_path)
    except lib.GateInputError as e:
        return lib.fail_input(GATE, str(e))
    errs = _validate(policy)
    if errs:
        for e in errs:
            print(f"::error title={GATE}::{e}")
        print(f"\n{GATE}: FAILING — policy is malformed (see above).")
        return 1

    if "notApplicable" in policy:
        print(f"::notice title={GATE}::NOT APPLICABLE (declared): {policy['notApplicable']['reason']}")
        if args.report:
            return 0
        if "registry" in policy and os.path.isfile(os.path.join(repo, policy["registry"].get("path", ""))):
            return lib.fail_input(GATE, "policy declares notApplicable but a registry file exists at "
                                  f"{policy['registry']['path']} — either it is applicable or it is not.")
        print(f"{GATE}: OK (declared not-applicable; owner {policy['owner']})")
        return 0

    try:
        topic_f, parity_f, facts = evaluate(repo, policy)
    except lib.GateInputError as e:
        return lib.fail_input(GATE, str(e))

    known = policy["knownUnhandled"]
    exempt = {e["name"] for e in policy["exempt"]}

    if args.report:
        print(f"{GATE} --report — registry {policy['registry']['path']}: {len(facts['topics'])} topic(s) "
              f"(policy floor minTopics={policy['minTopics']})")
        for t in sorted(facts["topics"]):
            tag = "known" if t in known else ("exempt" if t in exempt else ("OK" if t not in topic_f else "NEW"))
            print(f"  {t:<48} {facts['verdicts'][t]:<60} [{tag}]")
        print(f"\n  PARITY vs {policy['parity']['pythonMirror']}: "
              + ("mirror MISSING" if facts["python"] is None else f"{len(facts['python'])} topic(s) in mirror"))
        for k in sorted(parity_f):
            print(f"    {k}: {parity_f[k]}")
        print("\n  suggested knownUnhandled (replace, do not append, when seeding a repo):")
        print("  " + lib.suggested_known([*topic_f, *parity_f]).replace("\n", "\n  "))
        return 0

    findings = dict(parity_f) if args.parity else {**topic_f, **parity_f}
    scope_known = [k for k in known if k.startswith("parity")] if args.parity else known
    failures: list[str] = []  # hard: fail in every mode
    n = len(facts["topics"])
    if n < policy["minTopics"]:
        failures.append(
            f"registry parsed to {n} topic(s); policy floor minTopics is {policy['minTopics']}. "
            f"The registry moved or changed shape and the parser now sees nothing — a gate that "
            f"checked nothing did not pass. If topics were genuinely removed, lower the floor in "
            f"the same PR so the drop is reviewed.")
    # Exempt entries must name something real (topic or parity item) — stale ones fail.
    real_names = set(facts["topics"]) | set(parity_f)
    for e in sorted(exempt):
        if e not in real_names:
            failures.append(f"exempt[{e}]: names no topic or parity item in the registry — a stale "
                            f"exemption cannot outlive its subject. Remove it from {policy_rel}.")
    rf, rw = lib.apply_ratchet(findings, scope_known, exempt, policy_rel=policy_rel, subject="topic")
    return lib.emit(GATE, failures, rf, rw, policy_rel=policy_rel, owner=policy["owner"],
                    mode=policy["mode"], suggested=findings,
                    summary=f"{n} topic(s) in registry, {len(exempt)} exempt")


if __name__ == "__main__":
    sys.exit(main())
