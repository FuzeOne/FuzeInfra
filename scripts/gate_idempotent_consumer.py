#!/usr/bin/env python3
"""gate-idempotent-consumer — every consumer is built on the shared runtime.

Enforces data-consistency-standard.md §4 ("hand-rolled idempotency is not accepted, because it
is the part every hand-rolled consumer gets subtly wrong"), one row of the §11 table.
Status: RATCHET.

WHAT THIS CATCHES, AND WHY NOTHING ELSE DOES
--------------------------------------------
Brokers deliver at least once and give no ordering across partitions. A consumer that binds a
raw `consumer.run(` / `kafka.consumer(` / `AIOKafkaConsumer(` has no inbox dedupe, no
aggregate-version guard and no DLQ unless its author remembered to write all three — and the
failure is silent: a redelivery double-applies, an out-of-order `updated` overwrites a newer
one, a late `created` resurrects a tombstone. No test against a quiet local broker shows it.
The shared consumer runtime (`@izzywdev/fuzefront-events` / `fuzefront-events`, standard §12)
supplies all three, so the enforceable rule is structural: raw consumer construction may only
appear inside the runtime package paths the policy declares.

WHAT COUNTS
-----------
  * kafkajs                `<x>consumer.run(`  and  `<kafka>.consumer(`
  * aiokafka               `AIOKafkaConsumer(`
Comments / Python docstrings are blanked first; tests are excluded by default.

POLICY (governance/idempotent-consumer-policy.json, owned by the consuming repo)
-------------------------------------------------------------------------------
Identical shape to gate-outbox (see that module): owner, $comment[], mode, exclude[], minFilesScanned,
allowedPaths[] (the shared runtime package path(s)), shrink-only knownUnhandled[] of FILE paths,
exempt[{name (path glob), reason >= 40 chars}], optional scan{}.

MODES
-----
  (default)   verdict — exit 1 on a new offender, stale ratchet/exempt entry, below-floor scan,
              malformed policy, or unreadable input
  --report    list offending files + a suggested knownUnhandled; exit 0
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
    print("::error title=gate-idempotent-consumer::scripts/event_gate_lib.py is missing. It is "
          "installed with this gate by sdlc-bootstrap — do NOT 'fix' this by skipping.")
    sys.exit(1)

GATE = "gate-idempotent-consumer"
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_POLICY = os.path.join("governance", "idempotent-consumer-policy.json")

CONSUMER_RUN = re.compile(r"\b\w*[Cc]onsumer\w*\s*\.\s*run\s*\(")
KAFKA_CONSUMER = re.compile(r"\.\s*consumer\s*\(")
AIOKAFKA = re.compile(r"\bAIOKafkaConsumer\s*\(")


def find(rel: str, text: str, ext: str) -> list[str]:
    hits: list[str] = []
    if ext == ".py":
        n = len(AIOKAFKA.findall(text))
        if n:
            hits.append(f"{n} raw AIOKafkaConsumer constructor call(s)")
        return hits
    for rx, label in ((CONSUMER_RUN, "raw consumer.run("), (KAFKA_CONSUMER, "raw kafka.consumer(")):
        n = len(rx.findall(text))
        if n:
            hits.append(f"{n} {label} call(s)")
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
        subject="consumer", find=find,
        doc="governance/data-consistency-standard.md §4 (idempotent, order-guarded consumers)",
    )


if __name__ == "__main__":
    sys.exit(main())
