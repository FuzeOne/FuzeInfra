"""Self-test for scripts/event_gate_lib.py — the shared glob/comment/ratchet primitives."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import event_gate_lib as lib  # noqa: E402


class Glob(unittest.TestCase):
    def test_double_star_crosses_dirs_single_does_not(self):
        self.assertTrue(lib.matches_any(["a/**"], "a/b/c.ts"))
        self.assertTrue(lib.matches_any(["**/relay/**"], "x/y/relay/z.ts"))
        self.assertTrue(lib.matches_any(["**/relay/**"], "relay/z.ts"))
        self.assertFalse(lib.matches_any(["a/*.ts"], "a/b/c.ts"))
        self.assertTrue(lib.matches_any(["**/*.test.*"], "src/x.test.ts"))
        self.assertFalse(lib.matches_any(["packages/events/**"], "packages/eventsX/a.ts"))


class Comments(unittest.TestCase):
    def test_ts_comments_blanked_urls_kept(self):
        t = "const u = 'http://x.y/z'; // producer.send(\n/* producer.send( */ a()\n"
        out = lib.strip_comments(t, ".ts")
        self.assertIn("http://x.y/z", out)
        self.assertNotIn("producer.send", out)
        self.assertEqual(out.count("\n"), t.count("\n"))

    def test_py_docstring_and_hash(self):
        out = lib.strip_comments('"""producer.send("""\nx = 1  # producer.send(\n', ".py")
        self.assertNotIn("producer.send", out)


class Ratchet(unittest.TestCase):
    def test_partition(self):
        f, w = lib.apply_ratchet({"a": "x", "b": "y"}, ["b", "gone"], [], policy_rel="p.json", subject="s")
        self.assertEqual(len(f), 2)  # a (new) + gone (stale known)
        self.assertEqual(len(w), 1)
        self.assertTrue(any(s.startswith("gone:") for s in f))


class PolicyValidation(unittest.TestCase):
    def base(self, **o):
        p = {"owner": "@o", "mode": "ratchet", "$comment": ["c"], "minX": 1, "knownUnhandled": [], "exempt": []}
        p.update(o)
        return p

    def test_valid(self):
        self.assertEqual(lib.validate_policy(self.base(), floor_key="minX"), [])

    def test_each_defect_is_reported(self):
        for bad in (self.base(owner=""), self.base(mode="enforce"), self.base(mode=None), self.base(**{"$comment": []}), self.base(minX=0),
                    self.base(minX=True), self.base(knownUnhandled=[1]), self.base(knownUnhandled=["a", "a"]),
                    self.base(exempt=[{"name": "a", "reason": "short"}]), self.base(exempt=[{"reason": "x" * 50}]),
                    self.base(knownUnhandled=["a"], exempt=[{"name": "a", "reason": "x" * 50}])):
            self.assertTrue(lib.validate_policy(bad, floor_key="minX"), bad)


class GatesDoNotFlagThemselves(unittest.TestCase):
    """The gate scripts are installed into every repo's scripts/ and scanned with it. A message
    string like 'raw AIOKafkaConsumer( ...' inside a gate would turn the whole fleet red."""

    def test_installed_gate_files_are_clean_under_both_scan_gates(self):
        import shutil
        import subprocess
        import tempfile
        scripts = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with tempfile.TemporaryDirectory() as r:
            os.makedirs(os.path.join(r, "scripts"))
            os.makedirs(os.path.join(r, "governance"))
            for f in ("event_gate_lib.py", "gate_outbox.py", "gate_idempotent_consumer.py", "gate_event_envelope.py"):
                shutil.copy(os.path.join(scripts, f), os.path.join(r, "scripts", f))
            with open(os.path.join(r, "governance", "p.json"), "w") as fh:
                fh.write('{"owner":"@o","mode":"ratchet","$comment":["c"],"minFilesScanned":1,"allowedPaths":[],"knownUnhandled":[],"exempt":[]}')
            for g in ("gate_outbox.py", "gate_idempotent_consumer.py"):
                res = subprocess.run([sys.executable, os.path.join(scripts, g), "--repo", r, "--policy",
                                      os.path.join(r, "governance", "p.json")], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)


if __name__ == "__main__":
    unittest.main()
