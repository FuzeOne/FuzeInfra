#!/usr/bin/env python3
"""Read-only GitHub Actions and ARC runner metrics for Prometheus."""

from __future__ import annotations

import json
import logging
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt

API = "https://api.github.com"
APP_ID = os.environ.get("GITHUB_APP_ID", "")
INSTALLATION_ID = os.environ.get("GITHUB_APP_INSTALLATION_ID", "")
PRIVATE_KEY_FILE = os.environ.get("GITHUB_APP_PRIVATE_KEY_FILE", "/var/run/github-app/private-key.pem")
ORG = os.environ.get("GITHUB_ORG", "FuzeOne")
ARC_NAMESPACE = os.environ.get("ARC_NAMESPACE", "arc-runners")
POLL_SECONDS = max(60, int(os.environ.get("POLL_INTERVAL_SECONDS", "600")))
PORT = int(os.environ.get("LISTEN_PORT", "9120"))
USER_AGENT = "fuzeinfra-runner-observability-exporter"
LOG = logging.getLogger("runner-observability")


class PollError(RuntimeError):
    """A poll failed; keep the previous complete snapshot."""


def _https_opener(context: ssl.SSLContext | None = None) -> urllib.request.OpenerDirector:
    # Register only HTTP(S) handlers. This deliberately excludes file:// and
    # other local schemes from every URL built from API data.
    opener = urllib.request.OpenerDirector()
    class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    for handler in (
        urllib.request.ProxyHandler(),
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(context=context),
        urllib.request.HTTPDefaultErrorHandler(),
        NoRedirectHandler(),
        urllib.request.HTTPErrorProcessor(),
        urllib.request.UnknownHandler(),
    ):
        opener.add_handler(handler)
    return opener


GITHUB_OPENER = _https_opener()


def _json_request(url: str, *, token: str | None = None, method: str = "GET", body: dict | None = None,
                  opener: urllib.request.OpenerDirector = GITHUB_OPENER) -> tuple[object, dict[str, str]]:
    if not (url.startswith(API + "/") or url.startswith("https://kubernetes.default.svc/")):
        raise PollError("refusing request to an unexpected API host")
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": USER_AGENT,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = json.dumps(body).encode() if body is not None else None
    if payload is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=payload, headers=headers, method=method)
    try:
        with opener.open(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8")), dict(response.headers.items())
    except urllib.error.HTTPError as exc:
        # Never include response bodies or credentials in logs/metrics.
        if exc.code == 404:
            raise
        raise PollError(f"API returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise PollError(f"API request failed ({type(exc).__name__})") from exc


def _github_token() -> str:
    if not (APP_ID and INSTALLATION_ID):
        raise PollError("GitHub App identity is not configured")
    try:
        with open(PRIVATE_KEY_FILE, "rb") as key_file:
            private_key = key_file.read()
    except OSError as exc:
        raise PollError("GitHub App private key is unavailable") from exc
    now = int(time.time())
    encoded = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": APP_ID}, private_key, algorithm="RS256")
    url = f"{API}/app/installations/{urllib.parse.quote(INSTALLATION_ID, safe='')}/access_tokens"
    data, _ = _json_request(url, token=encoded, method="POST", body={})
    token = data.get("token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token:
        raise PollError("GitHub did not return an installation token")
    return token


def _github_pages(path: str, token: str, key: str) -> list[dict]:
    rows: list[dict] = []
    page = 1
    while True:
        url = f"{API}{path}{'&' if '?' in path else '?'}per_page=100&page={page}"
        data, _ = _json_request(url, token=token)
        batch = data.get(key, []) if isinstance(data, dict) else []
        if not isinstance(batch, list):
            raise PollError("GitHub returned an invalid paginated response")
        rows.extend(item for item in batch if isinstance(item, dict))
        if len(batch) < 100:
            return rows
        page += 1


def _kube_api() -> tuple[urllib.request.OpenerDirector, str, str]:
    host = os.environ.get("KUBERNETES_SERVICE_HOST", "")
    port = os.environ.get("KUBERNETES_SERVICE_PORT_HTTPS", "443")
    if not host:
        raise PollError("in-cluster Kubernetes API is unavailable")
    root = "/var/run/secrets/kubernetes.io/serviceaccount"
    try:
        with open(f"{root}/token", encoding="utf-8") as token_file:
            token = token_file.read().strip()
        context = ssl.create_default_context(cafile=f"{root}/ca.crt")
    except OSError as exc:
        raise PollError("Kubernetes service-account credentials are unavailable") from exc
    return _https_opener(context), f"https://kubernetes.default.svc:{port}", token


def _kube_get(path: str, token: str, opener: urllib.request.OpenerDirector, api_root: str) -> dict:
    request = urllib.request.Request(
        api_root + path,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": USER_AGENT},
    )
    try:
        with opener.open(request, timeout=15) as response:
            value = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError) as exc:
        status = getattr(exc, "code", None)
        raise PollError(f"Kubernetes API request failed ({status or type(exc).__name__})") from exc
    if not isinstance(value, dict) or not isinstance(value.get("items"), list):
        raise PollError("Kubernetes API returned an invalid list")
    return value


def _pool(labels: list[str]) -> str:
    normalized = {label.lower() for label in labels}
    if "high-priority-runner" in normalized:
        return "high"
    if "low-priority-runner" in normalized:
        return "low"
    if any(label.startswith(("ubuntu-", "windows-", "macos-")) for label in normalized):
        return "hosted"
    if not labels:
        return "unknown"
    return "other"


def _age_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
    except (ValueError, TypeError):
        return None
    return max(0.0, time.time() - timestamp)


def _snapshot() -> dict[str, object]:
    token = _github_token()
    groups = _github_pages(f"/orgs/{ORG}/actions/runner-groups", token, "runner_groups")
    runner_counts: dict[tuple[str, str], int] = {}
    for group_row in groups:
        group_id = group_row.get("id")
        if not isinstance(group_id, int):
            raise PollError("GitHub returned a runner group without an id")
        group = str(group_row.get("name", "unknown"))
        runners = _github_pages(
            f"/orgs/{ORG}/actions/runner-groups/{group_id}/runners", token, "runners"
        )
        for runner in runners:
            online = runner.get("status") == "online"
            busy = bool(runner.get("busy"))
            states = ["online" if online else "offline"]
            if online:
                states.append("busy" if busy else "idle")
            for state in states:
                runner_counts[(group, state)] = runner_counts.get((group, state), 0) + 1
    for group_row in groups:
        group = str(group_row.get("name", "unknown"))
        for state in ("online", "offline", "busy", "idle"):
            runner_counts.setdefault((group, state), 0)

    queue_jobs: dict[tuple[str, str, str], int] = {}
    queue_runs: dict[tuple[str, str], set[int]] = {}
    queue_oldest_age: dict[tuple[str, str], float] = {}
    # The organization repository endpoint returns a bare list.
    repo_rows: list[dict] = []
    page = 1
    while True:
        url = f"{API}/orgs/{ORG}/repos?type=all&per_page=100&page={page}"
        data, _ = _json_request(url, token=token)
        batch = data if isinstance(data, list) else []
        repo_rows.extend(item for item in batch if isinstance(item, dict))
        if len(batch) < 100:
            break
        page += 1

    for repo in repo_rows:
        full_name = repo.get("full_name")
        if not isinstance(full_name, str):
            continue
        runs_by_id: dict[int, dict] = {}
        actions_disabled = False
        for run_status in ("queued", "in_progress"):
            page = 1
            while True:
                url = f"{API}/repos/{urllib.parse.quote(full_name, safe='/')}/actions/runs?status={run_status}&per_page=100&page={page}"
                try:
                    data, _ = _json_request(url, token=token)
                except urllib.error.HTTPError as exc:
                    if exc.code == 404:  # Actions are disabled for this repository.
                        actions_disabled = True
                        break
                    raise
                batch = data.get("workflow_runs", []) if isinstance(data, dict) else []
                if not isinstance(batch, list):
                    raise PollError("GitHub returned an invalid workflow-run response")
                for run in batch:
                    if isinstance(run, dict) and isinstance(run.get("id"), int):
                        runs_by_id[run["id"]] = run
                if len(batch) < 100:
                    break
                page += 1
            if actions_disabled:
                break
        runs = list(runs_by_id.values())
        for run in runs:
            run_id = run.get("id")
            if not isinstance(run_id, int):
                continue
            page = 1
            while True:
                url = f"{API}/repos/{urllib.parse.quote(full_name, safe='/')}/actions/runs/{run_id}/jobs?per_page=100&page={page}"
                try:
                    data, _ = _json_request(url, token=token)
                except urllib.error.HTTPError as exc:
                    if exc.code == 404:
                        # GitHub can expose a queued run before its job list is
                        # materialized. Keep the run visible, but don't invent
                        # a queued job count or guess its runner pool.
                        repo_name = full_name.split("/", 1)[-1]
                        queue_runs.setdefault((repo_name, "unknown"), set()).add(run_id)
                        break
                    raise
                jobs = data.get("jobs", []) if isinstance(data, dict) else []
                if not isinstance(jobs, list):
                    raise PollError("GitHub returned an invalid workflow-job response")
                for job in jobs:
                    if not isinstance(job, dict) or job.get("status") != "queued":
                        continue
                    labels = job.get("labels", [])
                    labels = [str(label) for label in labels] if isinstance(labels, list) else []
                    pool = _pool(labels)
                    repo_name = full_name.split("/", 1)[-1]
                    workflow = str(run.get("name") or "unknown")[:100]
                    queue_jobs[(repo_name, workflow, pool)] = queue_jobs.get((repo_name, workflow, pool), 0) + 1
                    queue_runs.setdefault((repo_name, pool), set()).add(run_id)
                    age = _age_seconds(run.get("created_at"))
                    if age is not None:
                        queue_oldest_age[(repo_name, pool)] = max(queue_oldest_age.get((repo_name, pool), 0.0), age)
                if len(jobs) < 100:
                    break
                page += 1

    kube_opener, kube_root, kube_token = _kube_api()
    namespace = urllib.parse.quote(ARC_NAMESPACE, safe="")
    ars = _kube_get(f"/apis/actions.github.com/v1alpha1/namespaces/{namespace}/autoscalingrunnersets", kube_token, kube_opener, kube_root)
    pods = _kube_get(f"/api/v1/namespaces/{namespace}/pods", kube_token, kube_opener, kube_root)
    capacity: dict[tuple[str, str], int] = {}
    scale_sets: set[str] = set()
    for item in ars["items"]:
        metadata = item.get("metadata", {})
        spec = item.get("spec", {})
        status = item.get("status", {})
        name = str(metadata.get("name", "unknown"))
        scale_sets.add(name)
        for key, field in (("min", "minRunners"), ("max", "maxRunners")):
            value = spec.get(field, 0)
            capacity[(name, key)] = int(value) if isinstance(value, (int, float)) else 0
        for key, field in (("current", "currentRunners"), ("pending", "pendingEphemeralRunners"), ("running", "runningEphemeralRunners")):
            value = status.get(field, 0)
            capacity[(name, key)] = int(value) if isinstance(value, (int, float)) else 0
    pod_counts: dict[tuple[str, str, str], int] = {}
    for pod in pods["items"]:
        metadata = pod.get("metadata", {})
        labels = metadata.get("labels", {}) or {}
        scale_set = labels.get("actions.github.com/scale-set-name")
        if scale_set not in scale_sets:
            continue
        phase = str((pod.get("status", {}) or {}).get("phase", "unknown")).lower()
        node = str((pod.get("spec", {}) or {}).get("nodeName") or "unscheduled")
        key = (str(scale_set), phase, node)
        pod_counts[key] = pod_counts.get(key, 0) + 1

    return {
        "runner_counts": runner_counts,
        "queue_jobs": queue_jobs,
        "queue_runs": queue_runs,
        "queue_oldest_age": queue_oldest_age,
        "capacity": capacity,
        "pod_counts": pod_counts,
    }


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


class Collector:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.data: dict[str, object] = {}
        self.last_success = 0.0
        self.errors = 0
        self.last_error = "not_started"

    def poll_once(self) -> None:
        try:
            fresh = _snapshot()
        except Exception as exc:  # keep scrape available and expose sanitized status
            with self.lock:
                self.errors += 1
                self.last_error = type(exc).__name__
            LOG.warning("runner metrics poll failed (%s)", type(exc).__name__)
            return
        with self.lock:
            self.data = fresh
            self.last_success = time.time()
            self.last_error = ""

    def render(self) -> str:
        with self.lock:
            data = self.data
            last_success = self.last_success
            errors = self.errors
            last_error = self.last_error
        lines = [
            "# HELP fuze_runner_group_runners Registered GitHub runners by group and online/busy state.",
            "# TYPE fuze_runner_group_runners gauge",
        ]
        for (group, state), value in sorted((data.get("runner_counts") or {}).items()):
            lines.append(f'fuze_runner_group_runners{{group="{_escape(group)}",state="{_escape(state)}"}} {value}')
        lines.extend([
            "# HELP fuze_arc_scale_set_capacity ARC scale-set configured and observed runner counts.",
            "# TYPE fuze_arc_scale_set_capacity gauge",
        ])
        for (scale_set, state), value in sorted((data.get("capacity") or {}).items()):
            lines.append(f'fuze_arc_scale_set_capacity{{scale_set="{_escape(scale_set)}",state="{_escape(state)}"}} {value}')
        lines.extend([
            "# HELP fuze_arc_runner_pods ARC runner pods by scale set, Kubernetes phase, and node.",
            "# TYPE fuze_arc_runner_pods gauge",
        ])
        for (scale_set, phase, node), value in sorted((data.get("pod_counts") or {}).items()):
            lines.append(f'fuze_arc_runner_pods{{scale_set="{_escape(scale_set)}",phase="{_escape(phase)}",node="{_escape(node)}"}} {value}')
        lines.extend([
            "# HELP fuze_runner_queued_jobs Queued GitHub Actions jobs by repository, workflow, and runner pool.",
            "# TYPE fuze_runner_queued_jobs gauge",
        ])
        for (repo, workflow, pool), value in sorted((data.get("queue_jobs") or {}).items()):
            lines.append(f'fuze_runner_queued_jobs{{repository="{_escape(repo)}",workflow="{_escape(workflow)}",pool="{_escape(pool)}"}} {value}')
        lines.extend([
            "# HELP fuze_runner_queued_workflows Distinct queued workflow runs with queued jobs by repository and pool.",
            "# TYPE fuze_runner_queued_workflows gauge",
        ])
        for (repo, pool), run_ids in sorted((data.get("queue_runs") or {}).items()):
            lines.append(f'fuze_runner_queued_workflows{{repository="{_escape(repo)}",pool="{_escape(pool)}"}} {len(run_ids)}')
        lines.extend([
            "# HELP fuze_runner_oldest_queued_workflow_age_seconds Age of the oldest queued run with queued jobs.",
            "# TYPE fuze_runner_oldest_queued_workflow_age_seconds gauge",
        ])
        for (repo, pool), age in sorted((data.get("queue_oldest_age") or {}).items()):
            lines.append(f'fuze_runner_oldest_queued_workflow_age_seconds{{repository="{_escape(repo)}",pool="{_escape(pool)}"}} {age:.3f}')
        lines.extend([
            "# HELP fuze_runner_observability_last_success_timestamp_seconds Unix timestamp of the last complete poll.",
            "# TYPE fuze_runner_observability_last_success_timestamp_seconds gauge",
            f"fuze_runner_observability_last_success_timestamp_seconds {last_success}",
            "# HELP fuze_runner_observability_poll_errors_total Number of failed complete polls.",
            "# TYPE fuze_runner_observability_poll_errors_total counter",
            f"fuze_runner_observability_poll_errors_total {errors}",
            "# HELP fuze_runner_observability_poll_ok Whether the most recent complete poll succeeded.",
            "# TYPE fuze_runner_observability_poll_ok gauge",
            f"fuze_runner_observability_poll_ok {0 if last_error else int(last_success > 0)}",
            "",
        ])
        return "\n".join(lines)


COLLECTOR = Collector()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/healthz":
            body = b"ok\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
        elif self.path == "/readyz":
            ready = COLLECTOR.last_success > 0 and time.time() - COLLECTOR.last_success < POLL_SECONDS * 3
            body = b"ready\n" if ready else b"waiting for a complete metrics poll\n"
            self.send_response(200 if ready else 503)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
        elif self.path == "/metrics":
            body = COLLECTOR.render().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        else:
            body = b"not found\n"
            self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args: object) -> None:
        LOG.info("http %s", fmt % args)


def _poll_loop() -> None:
    while True:
        COLLECTOR.poll_once()
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    threading.Thread(target=_poll_loop, name="collector", daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
