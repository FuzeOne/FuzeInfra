"""Self-test for scripts/gate_idempotent_consumer.py — proves it FAILS on planted violations."""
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

G = "gate_idempotent_consumer.py"
RAW_RUN = "const consumer = kafka.consumer({ groupId: 'g' })\nawait consumer.run({ eachMessage: h })\n"
CLEAN = "export const x = 1\n"


class IdempotentConsumerGate(unittest.TestCase):
    def test_raw_consumer_run_fails(self):
        with TmpRepo() as r:
            write(r, "svc/src/c.ts", "await consumer.run({ eachMessage: h })\n")
            code, out = run_gate(G, r, scan_policy())
            self.assertEqual(code, 1, out)
            self.assertIn("svc/src/c.ts", out)

    def test_kafka_consumer_construction_alone_fails(self):
        with TmpRepo() as r:
            write(r, "c.ts", "const c = kafka.consumer({ groupId: 'g' })\n")
            self.assertEqual(run_gate(G, r, scan_policy())[0], 1)

    def test_aiokafka_consumer_fails(self):
        with TmpRepo() as r:
            write(r, "app/c.py", "c = AIOKafkaConsumer('t', bootstrap_servers='x')\n")
            code, out = run_gate(G, r, scan_policy())
            self.assertEqual(code, 1, out)
            self.assertIn("AIOKafkaConsumer", out)

    def test_clean_tree_passes(self):
        with TmpRepo() as r:
            write(r, "a.ts", CLEAN)
            write(r, "b.py", "x = 1\n")
            code, out = run_gate(G, r, scan_policy())
            self.assertEqual(code, 0, out)
            self.assertIn("gate-idempotent-consumer: OK", out)

    def test_runtime_path_is_allowed(self):
        with TmpRepo() as r:
            write(r, "packages/events/src/runtime.ts", RAW_RUN)
            write(r, "svc/ok.ts", CLEAN)
            code, out = run_gate(G, r, scan_policy(allowedPaths=["packages/events/**"]))
            self.assertEqual(code, 0, out)

    def test_runtime_path_does_not_excuse_a_service(self):
        with TmpRepo() as r:
            write(r, "packages/events/src/runtime.ts", RAW_RUN)
            write(r, "svc/c.ts", RAW_RUN)
            code, out = run_gate(G, r, scan_policy(allowedPaths=["packages/events/**"]))
            self.assertEqual(code, 1, out)
            self.assertIn("svc/c.ts", out)

    def test_comments_ignored_tests_excluded(self):
        with TmpRepo() as r:
            write(r, "a.ts", "// consumer.run( is forbidden\nexport const x = 1\n")
            write(r, "b.py", '"""AIOKafkaConsumer( is forbidden"""\nx = 1\n')
            write(r, "t/test_x.py", "c = AIOKafkaConsumer('t')\n")
            write(r, "t/x.spec.ts", RAW_RUN)
            self.assertEqual(run_gate(G, r, scan_policy())[0], 0)

    def test_ratchet_known_warns_and_fixed_entry_fails(self):
        with TmpRepo() as r:
            write(r, "old.ts", RAW_RUN)
            code, out = run_gate(G, r, scan_policy(knownUnhandled=["old.ts"]))
            self.assertEqual(code, 0, out)
            self.assertIn("::warning", out)
        with TmpRepo() as r:
            write(r, "old.ts", CLEAN)
            code, out = run_gate(G, r, scan_policy(knownUnhandled=["old.ts"]))
            self.assertEqual(code, 1, out)

    def test_exempt_rules(self):
        with TmpRepo() as r:
            write(r, "sink/c.ts", RAW_RUN)
            self.assertEqual(run_gate(G, r, scan_policy(exempt=[{"name": "sink/**", "reason": REASON}]))[0], 0)
            self.assertEqual(run_gate(G, r, scan_policy(exempt=[{"name": "sink/**", "reason": "no"}]))[0], 1)
            self.assertEqual(run_gate(G, r, scan_policy(exempt=[{"name": "zzz/**", "reason": REASON}]))[0], 1)

    def test_floor_and_fail_closed(self):
        with TmpRepo() as r:
            write(r, "a.ts", CLEAN)
            self.assertEqual(run_gate(G, r, scan_policy(minFilesScanned=99))[0], 1)
            self.assertEqual(run_gate(G, r, None, raw_policy="nope")[0], 1)
        with TmpRepo() as r:
            self.assertEqual(run_gate(G, r, None)[0], 1)  # no policy at all

    def test_empty_repo_fails_floor_not_vacuously_green(self):
        with TmpRepo() as r:
            code, out = run_gate(G, r, scan_policy())
            self.assertEqual(code, 1, out)

    def test_report_mode(self):
        with TmpRepo() as r:
            write(r, "svc/c.ts", RAW_RUN)
            code, out = run_gate(G, r, None, "--report")
            self.assertEqual(code, 0, out)
            self.assertIn("svc/c.ts", out)


    # ── baseline-pending vs ratchet ─────────────────────────────────────────
    def test_baseline_pending_with_offenders_exits_zero_with_warning_and_suggestion(self):
        with TmpRepo() as r:
            write(r, "svc/pub.ts", RAW_RUN)
            code, out = run_gate(G, r, scan_policy(mode="baseline-pending"))
            self.assertEqual(code, 0, out)
            self.assertIn("baseline-pending", out)
            self.assertIn("::warning", out)
            self.assertIn("suggested knownUnhandled", out)
            self.assertIn("svc/pub.ts", out)

    def test_ratchet_with_same_offenders_exits_one(self):
        with TmpRepo() as r:
            write(r, "svc/pub.ts", RAW_RUN)
            self.assertEqual(run_gate(G, r, scan_policy(mode="ratchet"))[0], 1)

    def test_baseline_pending_with_malformed_policy_still_fails(self):
        with TmpRepo() as r:
            write(r, "svc/pub.ts", RAW_RUN)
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
            write(r, "Vendored/svc/pub.ts", RAW_RUN)
            write(r, "ok.ts", "export const x = 1\n")
            self.assertEqual(run_gate(G, r, scan_policy())[0], 1)
            self.assertEqual(run_gate(G, r, scan_policy(exclude=["Vendored/**"]))[0], 0)
            self.assertEqual(run_gate(G, r, scan_policy(exclude="Vendored/**"))[0], 1)  # malformed


if __name__ == "__main__":
    unittest.main()
