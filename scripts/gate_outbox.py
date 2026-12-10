#!/usr/bin/env python3
"""gate-outbox — no direct producer call for a domain topic outside the relay.

Enforces data-consistency-standard.md §3 ("Calling the producer directly for a domain topic
is forbidden"), one row of the §11 table. Status: RATCHET.

WHAT THIS CATCHES, AND WHY NOTHING ELSE DOES
--------------------------------------------
"Write the row, then publish" loses the event if the process dies between the two; "publish,
then write" announces something that may roll back. That is the dual-write bug and it is
silent: the system looks healthy while consumers drift, nothing fails at deploy time and no
test that runs against a live broker notices. The only place the rule can be enforced
mechanically is at the call site, so this is a static scan.

WHAT COUNTS AS A DIRECT PUBLISH
-------------------------------
A call whose receiver names a producer and whose method sends, in either language family:

  * kafkajs / any TS-JS producer      `producer.send(`, `this.kafkaProducer.sendBatch(`
  * the family `TypedProducer`        `typedProducer.send(` / `.publish(`. A receiver NOT named
                                      like a producer is still caught when the file binds it:
                                      `const emitter = new TypedProducer(kafka)` makes
                                      `emitter.send(` / `emitter.publish(` a finding. A bare
                                      `.publish(` in a file that merely mentions TypedProducer
                                      is also counted, because `.publish(` alone is an
                                      EventEmitter / pub-sub call and counting it everywhere
                                      would cry wolf
  * aiokafka                          `producer.send(`, `producer.send_and_wait(`

Comments and (Python) docstrings are blanked first, so prose naming `producer.send(` is not a
finding. Tests are excluded by default (see event_gate_lib.DEFAULT_EXCLUDE_GLOBS).

THE ALLOWED PATHS ARE DATA, NOT CODE
------------------------------------
`allowedPaths` in the policy lists the relay module and the producer package — the only places
a producer may legitimately be called. Which files those are is a per-repo fact (FuzeFront's
relay is backend/core/src/events/outbox.ts), so it is declared by the repo, greppable and
reviewable, never baked in here.

POLICY (governance/outbox-policy.json, owned by the consuming repo)
-------------------------------------------------------------------
  owner, $comment[]      who answers for the ratchet, and why each entry exists
  minFilesScanned        non-vacuity floor: fewer source files scanned => FAIL
  allowedPaths[]         globs for the relay / producer package (a call there is fine)
  knownUnhandled[]       repo-relative FILE paths with a direct publish today; SHRINK-ONLY —
                         a listed file that is now clean (or gone) FAILS until removed
  exempt[{name,reason}]  `name` is a path glob; reason >= 40 chars; a glob matching no
                         offending file FAILS (stale exemption)
  mode                   `baseline-pending` (report + warn, exit 0 on ratchet findings) |
                         `ratchet` (enforce). Required. Fail-closed rules apply in both.
  exclude[]              path globs never scanned (vendored trees this repo does not own)
  scan{}                 optional: roots, extensions, excludeGlobs, skipDirs

MODES
-----
  (default)   verdict: exit 1 on any finding outside knownUnhandled/exempt/allowedPaths, any
              stale ratchet entry, a below-floor scan, a malformed policy or unreadable input
  --report    list every offending file and a suggested knownUnhandled; exit 0 (1 if a file
              was unreadable). Works without a policy so a repo can be baselined.
"""
from __future__ import annotations

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import event_gate_lib as lib
except ImportError:  # pragma: no cover - exercised only on a broken install
    print("::error title=gate-outbox::scripts/event_gate_lib.py is missing. It is installed with "
          "this gate by sdlc-bootstrap — do NOT 'fix' this by skipping.")
    sys.exit(1)

GATE = "gate-outbox"
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_POLICY = os.path.join("governance", "outbox-policy.json")

# Receiver must name a producer. `\w*` on both sides catches `kafkaProducer`, `producer`,
# `this.producerClient`, `typedProducer`, `aio_producer`.
_RECV = r"\b\w*[Pp]roducer\w*\s*\.\s*"
TS_DIRECT = re.compile(_RECV + r"(?:send|sendBatch)\s*\(")
TS_PUBLISH = re.compile(_RECV + r"publish\s*\(")
TYPED_PRODUCER = re.compile(r"\bTypedProducer\b|\btypedProducer\b")
PY_DIRECT = re.compile(_RECV + r"(?:send|send_and_wait|send_batch)\s*\(")
# A variable bound to a TypedProducer / kafkajs producer / aiokafka producer under ANY name.
TS_BOUND = re.compile(
    r"\b(?:this\s*\.\s*)?(\w+)\s*(?::[^=;\n]+)?=\s*(?:await\s+)?"
    r"(?:new\s+TypedProducer\b|\w+\s*\.\s*producer\s*\(\s*\))")
PY_BOUND = re.compile(r"\b(?:self\s*\.\s*)?(\w+)\s*=\s*(?:await\s+)?AIOKafkaProducer\s*\(")


def _bound_calls(text: str, binder: re.Pattern[str], methods: str) -> int:
    names = {m for m in binder.findall(text) if not re.search(r"[Pp]roducer", m)}
    return sum(len(re.findall(r"\b" + re.escape(n) + r"\s*\.\s*(?:" + methods + r")\s*\(", text))
               for n in names)


def find(rel: str, text: str, ext: str) -> list[str]:
    hits: list[str] = []
    if ext == ".py":
        n = len(PY_DIRECT.findall(text)) + _bound_calls(text, PY_BOUND, "send|send_and_wait|send_batch")
        if n:
            hits.append(f"{n} aiokafka producer send/send_and_wait call(s)")
        return hits
    n = len(TS_DIRECT.findall(text)) + _bound_calls(text, TS_BOUND, "send|sendBatch|publish")
    if n:
        hits.append(f"{n} direct producer.send/sendBatch call(s)")
    if TYPED_PRODUCER.search(text):
        m = len(TS_PUBLISH.findall(text)) or len(re.findall(r"\.\s*publish\s*\(", text))
        if m:
            hits.append(f"{m} TypedProducer .publish() call(s)")
    return hits


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=REPO_ROOT)
    ap.add_argument("--policy", default=None, help=f"default: <repo>/{DEFAULT_POLICY}")
    ap.add_argument("--report", action="store_true", help="list offending files; exit 0")
    args = ap.parse_args(argv)
    policy_path = args.policy or os.path.join(args.repo, DEFAULT_POLICY)
    return lib.run_scan_gate(
        gate=GATE, repo=args.repo, policy_path=policy_path, report=args.report,
        subject="publisher", find=find,
        doc="governance/data-consistency-standard.md §3 (transactional outbox)",
    )


if __name__ == "__main__":
    sys.exit(main())
