"""Self-test for scripts/gate_outbox.py — proves it FAILS on planted violations.

Every case builds a throwaway repo and drives the real CLI, so the exit code under test is the
one the harden-gate job sees.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _event_gate_testutil import (
    REASON,
    TmpRepo,
    run_gate,
    scan_policy,
    write,
)

G = "gate_outbox.py"

TS_DIRECT = "export async function f(producer) {\n  await producer.send({ topic: 'a.b', messages: [] })\n}\n"
CLEAN = "export const x = 1\n"


class OutboxGate(unittest.TestCase):
    def test_direct_producer_send_fails(self):
        with TmpRepo() as r:
            write(r, "svc/src/pub.ts", TS_DIRECT)
            code, out = run_gate(G, r, scan_policy())
            self.assertEqual(code, 1, out)
            self.assertIn("svc/src/pub.ts", out)

    def test_clean_tree_passes(self):
        with TmpRepo() as r:
            write(r, "svc/src/ok.ts", CLEAN)
            code, out = run_gate(G, r, scan_policy())
            self.assertEqual(code, 0, out)
            self.assertIn("gate-outbox: OK", out)

    def test_kafkajs_sendbatch_this_receiver_fails(self):
        with TmpRepo() as r:
            write(r, "a.ts", "class A { async go() { await this.kafkaProducer.sendBatch({}) } }\n")
            self.assertEqual(run_gate(G, r, scan_policy())[0], 1)

    def test_typed_producer_publish_fails(self):
        with TmpRepo() as r:
            write(r, "a.ts", "import { TypedProducer } from 'x'\nconst bus = new TypedProducer(k)\nawait bus.publish('t', e)\n")
            code, out = run_gate(G, r, scan_policy())
            self.assertEqual(code, 1, out)

    def test_typed_producer_bound_under_any_name_send_fails(self):
        with TmpRepo() as r:
            write(r, "a.ts", "const emitter = new TypedProducer(kafka)\nawait emitter.send('t', e, s)\n")
            self.assertEqual(run_gate(G, r, scan_policy())[0], 1)

    def test_publish_without_typed_producer_is_not_a_hit(self):
        with TmpRepo() as r:
            write(r, "a.ts", "bus.publish('x')\nemitter.publish(y)\n")
            self.assertEqual(run_gate(G, r, scan_policy())[0], 0)

    def test_aiokafka_send_and_wait_fails(self):
        with TmpRepo() as r:
            write(r, "app/pub.py", "async def f(producer):\n    await producer.send_and_wait('t', b'x')\n")
            code, out = run_gate(G, r, scan_policy())
            self.assertEqual(code, 1, out)

    def test_aiokafka_bound_producer_fails(self):
        with TmpRepo() as r:
            write(r, "app/pub.py", "p = AIOKafkaProducer(bootstrap_servers='x')\nasync def f():\n    await p.send('t', b'x')\n")
            self.assertEqual(run_gate(G, r, scan_policy())[0], 1)

    def test_comment_and_docstring_mentions_are_ignored(self):
        with TmpRepo() as r:
            write(r, "a.ts", "// never call producer.send( directly\n/* producer.send( */\nexport const x = 1\n")
            write(r, "b.py", '"""Do not producer.send( here."""\n# producer.send(\nx = 1\n')
            self.assertEqual(run_gate(G, r, scan_policy())[0], 0)

    def test_tests_are_excluded(self):
        with TmpRepo() as r:
            write(r, "a/foo.test.ts", TS_DIRECT)
            write(r, "a/__tests__/x.ts", TS_DIRECT)
            write(r, "a/src/real.ts", CLEAN)
            self.assertEqual(run_gate(G, r, scan_policy())[0], 0)

    def test_allowed_path_is_tolerated(self):
        with TmpRepo() as r:
            write(r, "svc/src/events/relay/relay.ts", TS_DIRECT)
            write(r, "svc/src/ok.ts", CLEAN)
            code, out = run_gate(G, r, scan_policy(allowedPaths=["**/relay/**"]))
            self.assertEqual(code, 0, out)

    def test_known_unhandled_warns_not_fails(self):
        with TmpRepo() as r:
            write(r, "svc/pub.ts", TS_DIRECT)
            code, out = run_gate(G, r, scan_policy(knownUnhandled=["svc/pub.ts"]))
            self.assertEqual(code, 0, out)
            self.assertIn("::warning", out)

    def test_known_unhandled_now_clean_fails_until_removed(self):
        with TmpRepo() as r:
            write(r, "svc/pub.ts", CLEAN)
            code, out = run_gate(G, r, scan_policy(knownUnhandled=["svc/pub.ts"]))
            self.assertEqual(code, 1, out)
            self.assertIn("now compliant", out)

    def test_known_unhandled_file_deleted_fails(self):
        with TmpRepo() as r:
            write(r, "svc/ok.ts", CLEAN)
            self.assertEqual(run_gate(G, r, scan_policy(knownUnhandled=["gone.ts"]))[0], 1)

    def test_new_offender_beside_known_still_fails(self):
        with TmpRepo() as r:
            write(r, "old.ts", TS_DIRECT)
            write(r, "new.ts", TS_DIRECT)
            code, out = run_gate(G, r, scan_policy(knownUnhandled=["old.ts"]))
            self.assertEqual(code, 1, out)
            self.assertIn("new.ts", out)

    def test_exempt_with_reason_passes_and_short_reason_fails(self):
        with TmpRepo() as r:
            write(r, "stateless/pub.ts", TS_DIRECT)
            ok = scan_policy(exempt=[{"name": "stateless/**", "reason": REASON}])
            self.assertEqual(run_gate(G, r, ok)[0], 0)
            bad = scan_policy(exempt=[{"name": "stateless/**", "reason": "too short"}])
            code, out = run_gate(G, r, bad)
            self.assertEqual(code, 1, out)
            self.assertIn("reason must be a substantive", out)

    def test_stale_exempt_glob_fails(self):
        with TmpRepo() as r:
            write(r, "a.ts", CLEAN)
            code, out = run_gate(G, r, scan_policy(exempt=[{"name": "nothing/**", "reason": REASON}]))
            self.assertEqual(code, 1, out)
            self.assertIn("stale exemption", out)

    def test_name_in_both_lists_fails(self):
        with TmpRepo() as r:
            write(r, "a.ts", TS_DIRECT)
            p = scan_policy(knownUnhandled=["a.ts"], exempt=[{"name": "a.ts", "reason": REASON}])
            code, out = run_gate(G, r, p)
            self.assertEqual(code, 1, out)
            self.assertIn("mutually exclusive", out)

    def test_below_floor_fails_vacuously_green_guard(self):
        with TmpRepo() as r:
            write(r, "a.ts", CLEAN)
            code, out = run_gate(G, r, scan_policy(minFilesScanned=50))
            self.assertEqual(code, 1, out)
            self.assertIn("floor", out)

    def test_zero_floor_is_rejected(self):
        with TmpRepo() as r:
            write(r, "a.ts", CLEAN)
            self.assertEqual(run_gate(G, r, scan_policy(minFilesScanned=0))[0], 1)

    def test_missing_policy_fails_closed(self):
        with TmpRepo() as r:
            write(r, "a.ts", CLEAN)
            code, out = run_gate(G, r, None)
            self.assertEqual(code, 1, out)
            self.assertIn("missing", out)

    def test_malformed_policy_fails_closed(self):
        with TmpRepo() as r:
            write(r, "a.ts", CLEAN)
            self.assertEqual(run_gate(G, r, None, raw_policy="{not json")[0], 1)
            self.assertEqual(run_gate(G, r, None, raw_policy="[]")[0], 1)

    def test_unreadable_source_file_fails_closed(self):
        with TmpRepo() as r:
            write(r, "ok.ts", CLEAN)
            with open(os.path.join(r, "bad.ts"), "wb") as fh:
                fh.write(b"\xff\xfe\x00bad")
            code, out = run_gate(G, r, scan_policy())
            self.assertEqual(code, 1, out)
            self.assertIn("unreadable", out)

    def test_missing_allowed_paths_key_fails(self):
        with TmpRepo() as r:
            write(r, "a.ts", CLEAN)
            p = scan_policy()
            del p["allowedPaths"]
            self.assertEqual(run_gate(G, r, p)[0], 1)

    def test_report_lists_offenders_exit_zero_even_without_policy(self):
        with TmpRepo() as r:
            write(r, "svc/pub.ts", TS_DIRECT)
            code, out = run_gate(G, r, None, "--report")
            self.assertEqual(code, 0, out)
            self.assertIn("svc/pub.ts", out)
            self.assertIn("suggested knownUnhandled", out)

    def test_node_modules_and_dist_are_skipped(self):
        with TmpRepo() as r:
            write(r, "node_modules/x/a.ts", TS_DIRECT)
            write(r, "dist/a.js", TS_DIRECT)
            write(r, "ok.ts", CLEAN)
            self.assertEqual(run_gate(G, r, scan_policy())[0], 0)


    # ── baseline-pending vs ratchet ─────────────────────────────────────────
    def test_baseline_pending_with_offenders_exits_zero_with_warning_and_suggestion(self):
        with TmpRepo() as r:
            write(r, "svc/pub.ts", TS_DIRECT)
            code, out = run_gate(G, r, scan_policy(mode="baseline-pending"))
            self.assertEqual(code, 0, out)
            self.assertIn("baseline-pending", out)
            self.assertIn("::warning", out)
            self.assertIn("suggested knownUnhandled", out)
            self.assertIn("svc/pub.ts", out)

    def test_ratchet_with_same_offenders_exits_one(self):
        with TmpRepo() as r:
            write(r, "svc/pub.ts", TS_DIRECT)
            self.assertEqual(run_gate(G, r, scan_policy(mode="ratchet"))[0], 1)

    def test_baseline_pending_with_malformed_policy_still_fails(self):
        with TmpRepo() as r:
            write(r, "svc/pub.ts", TS_DIRECT)
            self.assertEqual(run_gate(G, r, None, raw_policy="{nope")[0], 1)
            bad = scan_policy(mode="baseline-pending", minFilesScanned=0)
            self.assertEqual(run_gate(G, r, bad)[0], 1)

    def test_baseline_pending_still_fails_below_floor_and_stale_exempt_and_unreadable(self):
        with TmpRepo() as r:
            write(r, "a.ts", "export const x = 1\n")
            self.assertEqual(run_gate(G, r, scan_policy(mode="baseline-pending", minFilesScanned=99))[0], 1)
            stale = scan_policy(mode="baseline-pending", exempt=[{"name": "zzz/**", "reason": REASON}])
            self.assertEqual(run_gate(G, r, stale)[0], 1)
            with open(os.path.join(r, "bad.ts"), "wb") as fh:
                fh.write(b"\xff\xfe\x00bad")
            self.assertEqual(run_gate(G, r, scan_policy(mode="baseline-pending"))[0], 1)

    def test_missing_or_unknown_mode_fails(self):
        with TmpRepo() as r:
            write(r, "a.ts", "export const x = 1\n")
            p = scan_policy()
            del p["mode"]
            self.assertEqual(run_gate(G, r, p)[0], 1)
            self.assertEqual(run_gate(G, r, scan_policy(mode="warn"))[0], 1)

    def test_exclude_globs_skip_vendored_trees(self):
        with TmpRepo() as r:
            write(r, "Vendored/svc/pub.ts", TS_DIRECT)
            write(r, "ok.ts", "export const x = 1\n")
            self.assertEqual(run_gate(G, r, scan_policy())[0], 1)
            self.assertEqual(run_gate(G, r, scan_policy(exclude=["Vendored/**"]))[0], 0)
            self.assertEqual(run_gate(G, r, scan_policy(exclude="Vendored/**"))[0], 1)  # malformed


if __name__ == "__main__":
    unittest.main()
