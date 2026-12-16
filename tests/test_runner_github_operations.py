"""Regression checks for GitHub operations history aggregation."""
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def exporter(monkeypatch):
    # These tests exercise aggregation without authenticating to GitHub.
    monkeypatch.setitem(sys.modules, "jwt", ModuleType("jwt"))
    path = Path(__file__).resolve().parents[1] / "tools/runner-observability-exporter/exporter.py"
    spec = importlib.util.spec_from_file_location("runner_exporter_test", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def test_issue_estimate_excludes_prs_and_tracks_drafts(exporter, monkeypatch):
    monkeypatch.setattr(exporter, "_github_pages", lambda *args, **kwargs: [])
    monkeypatch.setattr(exporter, "_json_request", lambda *args, **kwargs: (
        [{"draft": True}, {"draft": False}, {"draft": False}], {}
    ))
    repo = {"full_name": "FuzeOne/example", "has_issues": True, "open_issues_count": 8}
    result = exporter._history_repo_snapshot(repo, "test", "2026-01-01")
    assert (result.draft_prs, result.ready_prs, result.estimated_open_issues) == (1, 2, 5)

    repo["open_issues_count"] = 2
    assert exporter._history_repo_snapshot(repo, "test", "2026-01-01").estimated_open_issues is None
    repo["has_issues"] = False
    repo["open_issues_count"] = 8
    assert exporter._history_repo_snapshot(repo, "test", "2026-01-01").estimated_open_issues is None


def test_render_exposes_repository_operations(exporter):
    exporter.COLLECTOR.history = {
        "repositories": {
            "example": exporter.RepositoryHistory(
                name="example", workflow_samples={}, conclusions={"success": 4},
                actions_sample_limit_reached=False, pr_samples=[], merged_prs=0,
                closed_prs=0, ready_prs=2, draft_prs=1, estimated_open_issues=5,
            )
        },
        "pr_samples": {}, "pr_merged": {}, "pr_closed": {},
    }
    metrics = exporter.COLLECTOR.render()
    assert 'repository="example",state="draft"} 1' in metrics
    assert 'repository="example",conclusion="success"} 4' in metrics
    assert 'fuze_runner_github_estimated_open_issues{' in metrics
