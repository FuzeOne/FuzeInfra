"""Shared helpers for the event-gate self-tests (not itself a test module)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

REASON = "A declared reason that is comfortably longer than the forty character floor."


def write(root: str, rel: str, text: str) -> None:
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(text)


def scan_policy(**over) -> dict:
    p = {
        "owner": "@owner",
        "mode": "ratchet",
        "$comment": ["test policy"],
        "minFilesScanned": 1,
        "allowedPaths": [],
        "knownUnhandled": [],
        "exempt": [],
    }
    p.update(over)
    return p


def run_gate(script: str, repo: str, policy: dict | None, *args: str, raw_policy: str | None = None):
    """Run a gate through its real CLI and return (exit code, combined output)."""
    pol = os.path.join(repo, "governance", "policy.json")
    if raw_policy is not None:
        write(repo, "governance/policy.json", raw_policy)
    elif policy is not None:
        write(repo, "governance/policy.json", json.dumps(policy))
    cmd = [sys.executable, os.path.join(SCRIPTS, script), "--repo", repo, "--policy", pol, *args]
    r = subprocess.run(cmd, check=False, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


class TmpRepo:
    def __enter__(self) -> str:
        self._d = tempfile.TemporaryDirectory()
        return self._d.name

    def __exit__(self, *exc) -> None:
        self._d.cleanup()
