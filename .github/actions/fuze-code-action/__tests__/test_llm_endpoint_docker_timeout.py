#!/usr/bin/env python3
"""The llm-endpoint runner-local fallback must not be able to hang on a docker CLI call.

WHY THIS EXISTS
---------------
fuze-code-review's `Run automated review` step was force-cancelled at exactly
job-timeout + 5 min across ephemeral ARC runner pods (see FuzeFront
docs/runbooks/fuze-code-review-runner-hang.md). The root cause is runner loss on the
scale set, which this repo does not own. But the investigation found one in-repo
amplifier: the runner-local LiteLLM fallback in `.github/actions/llm-endpoint/action.yml`
ran `docker run -d` (which includes a COLD image pull on every ephemeral pod),
`docker logs` and `docker rm -f` with no wall-clock bound. The 45s readiness loop only
starts AFTER `docker run` returns, so a stuck pull or a wedged dind daemon held the step
open for the caller's entire budget, with nothing below it ever firing.

WHAT IS PINNED
--------------
1. STATIC  Every `docker run|logs|rm` COMMAND in the resolve step is wrapped in
   `timeout`. Adding a new unbounded docker call fails here.
2. BEHAVIOURAL  The real run block is executed against a stub `docker` whose `run`
   never returns. With LOCAL_LITELLM_DOCKER_RUN_TIMEOUT=2 it must (a) finish in seconds,
   (b) report rc=124 and clean up the possibly-late container with a bounded `docker rm`,
   and (c) still DEGRADE to direct Anthropic and emit mode=fallback-anthropic -- i.e. the
   bound turns a hang into the existing degrade path and removes no availability path.

Against the pre-fix action the behavioural test fails (the step never returns; the harness
kills it at HANG_GUARD seconds and reports that), and passes in ~2s on the fix.

Run: python3 .github/actions/fuze-code-action/__tests__/test_llm_endpoint_docker_timeout.py
"""
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

try:
    import yaml
except ImportError:  # pragma: no cover - reported, never silently skipped
    print("SKIP-BLOCKED: PyYAML is not installed, so llm-endpoint's docker calls were NOT checked.")
    print("This is a gap, not a pass. Install PyYAML in this job.")
    sys.exit(1)

HERE = os.path.dirname(os.path.abspath(__file__))
ACTION = os.path.normpath(
    os.path.join(HERE, os.pardir, os.pardir, "llm-endpoint", "action.yml")
)

DOCKER_TIMEOUT = 2          # LOCAL_LITELLM_DOCKER_RUN_TIMEOUT used by the hang test
HANG_GUARD = 45             # the stub never returns; fail the test, not the CI job, after this
MUST_FINISH_WITHIN = 30     # generous: fix path is ~2-4s (timeout + bounded rm + stub curl)


def _resolve_step():
    with open(ACTION, encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    for step in doc["runs"]["steps"]:
        if step.get("id") == "resolve":
            return step
    raise AssertionError("llm-endpoint/action.yml has no step with id: resolve")


class TestDockerCallsAreBounded(unittest.TestCase):
    def test_every_docker_command_is_wrapped_in_timeout(self):
        run = _resolve_step()["run"]
        offenders, seen = [], 0
        for raw in run.splitlines():
            line = raw.strip()
            # Comments and echo/printf messages merely MENTION docker commands.
            if not line or line.startswith("#") or re.match(r"(echo|printf)\b", line):
                continue
            if re.search(r"\bdocker\s+(run|logs|rm)\b", line):
                seen += 1
                if not re.search(r"\btimeout\b.*\bdocker\s+(run|logs|rm)\b", line):
                    offenders.append(line)
        self.assertGreaterEqual(
            seen, 4, "expected the docker run/logs/rm call sites; did the step move?"
        )
        self.assertEqual(
            offenders,
            [],
            "unbounded docker CLI call(s) in llm-endpoint's resolve step -- wrap in `timeout` "
            "(a stuck pull / wedged daemon would hold the caller's whole step budget):\n  "
            + "\n  ".join(offenders),
        )


class TestDockerRunHangDegrades(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="llm-endpoint-hang-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.stub_log = os.path.join(self.tmp, "docker-calls.log")
        # `exec sleep`: TERM from `timeout` must hit the sleeper itself, not an
        # intermediate bash that would leave it orphaned.
        self._write_stub(
            "docker",
            "#!/bin/bash\n"
            'echo "$*" >> "$STUB_LOG"\n'
            'case "$1" in\n'
            "  run) exec sleep 300 ;;\n"
            "  *)   exit 0 ;;\n"
            "esac\n",
        )
        # Every curl (the authenticated serve probe on the degrade path) answers 200.
        self._write_stub("curl", '#!/bin/bash\nprintf "200"\nexit 0\n')

    def _write_stub(self, name, body):
        path = os.path.join(self.bin, name)
        with open(path, "w") as fh:
            fh.write(body)
        os.chmod(path, 0o700)

    def _env(self):
        step = _resolve_step()
        # The runner defines every step `env:` key (as "" when its input is unset);
        # the script runs under `set -u`, so define them all.
        env = {k: "" for k in step["env"]}
        env.update(
            PATH=self.bin + os.pathsep + os.environ["PATH"],
            HOME=self.tmp,
            STUB_LOG=self.stub_log,
            RUNNER_TEMP=os.path.join(self.tmp, "runner-temp"),
            GITHUB_OUTPUT=os.path.join(self.tmp, "github-output"),
            FALLBACK_CHAIN="anthropic,openai",
            FALLBACK_ANTHROPIC_KEY="sk-ant-test-not-a-real-key",
            FALLBACK_OPENAI_KEY="sk-test-not-a-real-key",
            FALLBACK_ANTHROPIC_MODEL="anthropic/claude-test",
            FALLBACK_OPENAI_MODEL="openai/gpt-test",
            FALLBACK_GEMINI_MODEL="gemini/gemini-test",
            LOCAL_LITELLM_IMAGE="example.invalid/litellm:test",
            LOCAL_LITELLM_STARTUP_TIMEOUT="1",
            LOCAL_LITELLM_DOCKER_RUN_TIMEOUT=str(DOCKER_TIMEOUT),
        )
        open(env["GITHUB_OUTPUT"], "w").close()
        os.makedirs(env["RUNNER_TEMP"], exist_ok=True)
        return env

    def test_hung_docker_run_is_killed_and_degrades_to_anthropic(self):
        self.assertIsNotNone(
            shutil.which("timeout"), "coreutils `timeout` is required to run this test"
        )
        script = os.path.join(self.tmp, "resolve.sh")
        with open(script, "w") as fh:
            # GitHub runs `shell: bash` as `bash --noprofile --norc -e -o pipefail {0}`.
            fh.write(_resolve_step()["run"])
        env = self._env()

        t0 = time.monotonic()
        proc = subprocess.Popen(
            ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", script],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        out = ""
        try:
            out, _ = proc.communicate(timeout=HANG_GUARD)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            self.fail(
                f"llm-endpoint's resolve step was still running after {HANG_GUARD}s against a "
                "docker whose `run` never returns -- the docker CLI call is unbounded again."
            )
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                # The process group can exit between communicate() and cleanup.
                pass
        elapsed = time.monotonic() - t0

        self.assertEqual(proc.returncode, 0, f"step failed instead of degrading:\n{out}")
        self.assertLess(
            elapsed,
            MUST_FINISH_WITHIN,
            f"took {elapsed:.1f}s with a {DOCKER_TIMEOUT}s docker bound:\n{out}",
        )
        self.assertIn(
            f"did not finish within {DOCKER_TIMEOUT}s (rc=124)",
            out,
            "the timeout was not reported as rc=124",
        )
        with open(self.stub_log) as fh:
            calls = fh.read().splitlines()
        self.assertTrue(any(c.startswith("run ") for c in calls), f"docker run never invoked: {calls}")
        self.assertIn(
            "rm -f fuze-llm-fallback",
            calls,
            f"a killed `docker run` must be followed by a bounded `docker rm -f`: {calls}",
        )
        with open(env["GITHUB_OUTPUT"]) as fh:
            outputs = fh.read()
        self.assertIn(
            "mode=fallback-anthropic",
            outputs,
            "a hung local container must DEGRADE to direct Anthropic, not strand the run",
        )
        self.assertNotIn("sk-ant-test-not-a-real-key", out.replace("::add-mask::sk-ant-test-not-a-real-key", ""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
