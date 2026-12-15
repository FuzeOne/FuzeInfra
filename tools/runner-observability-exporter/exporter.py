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
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt

API = "https://api.github.com"
APP_ID = os.environ.get("GITHUB_APP_ID", "")
INSTALLATION_ID = os.environ.get("GITHUB_APP_INSTALLATION_ID", "")
PRIVATE_KEY_FILE = os.environ.get("GITHUB_APP_PRIVATE_KEY_FILE", "/var/run/github-app/private-key.pem")
ORG = os.environ.get("GITHUB_ORG", "FuzeOne")
ARC_NAMESPACE = os.environ.get("ARC_NAMESPACE", "arc-runners")
POLL_SECONDS = max(15, int(os.environ.get("POLL_INTERVAL_SECONDS", "60")))
HISTORY_POLL_SECONDS = max(300, int(os.environ.get("HISTORY_POLL_INTERVAL_SECONDS", "900")))
HISTORY_RETRY_SECONDS = max(30, int(os.environ.get("HISTORY_RETRY_INTERVAL_SECONDS", "60")))
HISTORY_DAYS = max(1, int(os.environ.get("HISTORY_DAYS", "30")))
HISTORY_MAX_PAGES = max(1, int(os.environ.get("HISTORY_MAX_PAGES", "10")))
HISTORY_API_WORKERS = min(12, max(1, int(os.environ.get("HISTORY_API_WORKERS", "8"))))
HISTORY_QUEUE_RUNS_PER_REPO = min(20, max(1, int(os.environ.get("HISTORY_QUEUE_RUNS_PER_REPO", "5"))))
STALE_RUN_AGE_HOURS = max(1, int(os.environ.get("STALE_RUN_AGE_HOURS", "24")))
JOB_DETAIL_REFRESH_SECONDS = max(30, int(os.environ.get("JOB_DETAIL_REFRESH_SECONDS", str(POLL_SECONDS))))
JOB_API_WORKERS = min(16, max(1, int(os.environ.get("JOB_API_WORKERS", "12"))))
PORT = int(os.environ.get("LISTEN_PORT", "9120"))
USER_AGENT = "fuzeinfra-runner-observability-exporter"
LOG = logging.getLogger("runner-observability")


def _load_pool_config() -> dict[str, object]:
    raw = os.environ.get("RUNNER_POOL_CONFIG", "{}")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("RUNNER_POOL_CONFIG must be valid JSON") from exc
    if not isinstance(value, dict):
        raise RuntimeError("RUNNER_POOL_CONFIG must be a JSON object")
    return value


POOL_CONFIG = _load_pool_config()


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
THREAD_OPENERS = threading.local()
JOB_DETAILS_CACHE: dict[int, tuple[str, str, float, list[dict] | None]] = {}
API_CACHE_MAX_AGE_SECONDS = max(60, int(os.environ.get("API_CACHE_MAX_AGE_SECONDS", "86400")))
API_CACHE_RATE_LIMIT_MAX_AGE_SECONDS = max(60, int(os.environ.get("API_CACHE_RATE_LIMIT_MAX_AGE_SECONDS", "600")))
API_CACHE_MAX_ENTRIES = max(1, int(os.environ.get("API_CACHE_MAX_ENTRIES", "64")))
API_CACHE_MAX_ENTRY_BYTES = max(1024, int(os.environ.get("API_CACHE_MAX_ENTRY_BYTES", str(256 * 1024))))
API_CACHE_MAX_BYTES = max(API_CACHE_MAX_ENTRY_BYTES, int(os.environ.get("API_CACHE_MAX_BYTES", str(8 * 1024 * 1024))))
HTTP_RESPONSE_CACHE: OrderedDict[str, tuple[object, dict[str, str], float, int]] = OrderedDict()
HTTP_RESPONSE_CACHE_BYTES = 0
HTTP_RESPONSE_CACHE_LOCK = threading.Lock()
API_RATE_LIMIT_FALLBACKS = 0


def _thread_opener() -> urllib.request.OpenerDirector:
    opener = getattr(THREAD_OPENERS, "opener", None)
    if opener is None:
        opener = _https_opener()
        THREAD_OPENERS.opener = opener
    return opener


def _cache_response(url: str, data: object, headers: dict[str, str], now: float, size: int) -> None:
    """Cache bounded GitHub responses for conditional/rate-limit reuse."""
    global HTTP_RESPONSE_CACHE_BYTES
    if size > API_CACHE_MAX_ENTRY_BYTES:
        return
    with HTTP_RESPONSE_CACHE_LOCK:
        old = HTTP_RESPONSE_CACHE.pop(url, None)
        if old:
            HTTP_RESPONSE_CACHE_BYTES -= old[3]
        HTTP_RESPONSE_CACHE[url] = (data, headers, now, size)
        HTTP_RESPONSE_CACHE_BYTES += size
        while (len(HTTP_RESPONSE_CACHE) > API_CACHE_MAX_ENTRIES or
               HTTP_RESPONSE_CACHE_BYTES > API_CACHE_MAX_BYTES):
            _, evicted = HTTP_RESPONSE_CACHE.popitem(last=False)
            HTTP_RESPONSE_CACHE_BYTES -= evicted[3]


def _json_request(url: str, *, token: str | None = None, method: str = "GET", body: dict | None = None,
                  opener: urllib.request.OpenerDirector = GITHUB_OPENER) -> tuple[object, dict[str, str]]:
    if not (url.startswith(API + "/") or url.startswith("https://kubernetes.default.svc/")):
        raise PollError("refusing request to an unexpected API host")
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": USER_AGENT,
    }
    cached: tuple[object, dict[str, str], float, int] | None = None
    cacheable = method == "GET" and url.startswith(API + "/")
    if cacheable:
        with HTTP_RESPONSE_CACHE_LOCK:
            cached = HTTP_RESPONSE_CACHE.get(url)
            if cached:
                HTTP_RESPONSE_CACHE.move_to_end(url)
        if cached and time.monotonic() - cached[2] <= API_CACHE_MAX_AGE_SECONDS:
            etag = cached[1].get("ETag") or cached[1].get("Etag")
            if etag:
                headers["If-None-Match"] = etag
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = json.dumps(body).encode() if body is not None else None
    if payload is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=payload, headers=headers, method=method)
    try:
        with opener.open(request, timeout=20) as response:
            raw_data = response.read()
            data = json.loads(raw_data.decode("utf-8"))
            response_headers = dict(response.headers.items())
            if cacheable:
                _cache_response(url, data, response_headers, time.monotonic(), len(raw_data))
            return data, response_headers
    except urllib.error.HTTPError as exc:
        # GitHub conditional requests do not consume the installation's primary
        # rate limit when the response is unchanged. Reuse only this exact URL's
        # previously successful response; never turn an authorization failure
        # into success.
        if cacheable and exc.code == 304 and cached and time.monotonic() - cached[2] <= API_CACHE_MAX_AGE_SECONDS:
            _cache_response(url, cached[0], cached[1], time.monotonic(), cached[3])
            return cached[0], cached[1]
        # On a primary rate-limit response, keep the last good sample briefly so
        # dashboards remain available until GitHub resets the quota. This is
        # deliberately narrower than generic 403 handling and is bounded to ten
        # minutes by default; permissions failures still fail closed.
        if cacheable and exc.code == 403 and cached and time.monotonic() - cached[2] <= API_CACHE_RATE_LIMIT_MAX_AGE_SECONDS:
            try:
                error = json.loads(exc.read().decode("utf-8"))
            except Exception:
                error = {}
            if "rate limit exceeded" in str(error.get("message", "")).lower():
                global API_RATE_LIMIT_FALLBACKS
                with HTTP_RESPONSE_CACHE_LOCK:
                    API_RATE_LIMIT_FALLBACKS += 1
                return cached[0], {**cached[1], "X-Fuze-Rate-Limit-Cache": "1"}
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


def _github_pages(path: str, token: str, key: str, *, max_pages: int | None = None,
                  opener: urllib.request.OpenerDirector = GITHUB_OPENER) -> list[dict]:
    rows: list[dict] = []
    page = 1
    while True:
        url = f"{API}{path}{'&' if '?' in path else '?'}per_page=100&page={page}"
        data, _ = _json_request(url, token=token, opener=opener)
        batch = data.get(key, []) if isinstance(data, dict) else []
        if not isinstance(batch, list):
            raise PollError("GitHub returned an invalid paginated response")
        rows.extend(item for item in batch if isinstance(item, dict))
        if len(batch) < 100 or (max_pages is not None and page >= max_pages):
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


def _configured_map(key: str) -> dict[str, dict[str, str]]:
    value = POOL_CONFIG.get(key, {})
    if not isinstance(value, dict):
        return {}
    return {
        str(name): {str(field): str(field_value) for field, field_value in config.items()}
        for name, config in value.items()
        if isinstance(config, dict)
    }


def _job_pool(labels: list[str]) -> tuple[str, str]:
    label_config = _configured_map("jobLabels")
    for label in labels:
        config = label_config.get(label)
        if config:
            return config.get("pool", "unmapped"), config.get("runnerGroup", "unmapped")

    # GitHub-hosted labels are recognizable independently of the configurable
    # self-hosted pools. All other labels remain visible as unmapped demand.
    if any(label.lower().startswith(("ubuntu-", "windows-", "macos-")) for label in labels):
        return "github-hosted", "github-hosted"
    return "unmapped", "unmapped"


def _runner_group_config(group: str) -> dict[str, str]:
    return _configured_map("runnerGroups").get(group, {
        "pool": "unmapped",
        "org": ORG,
    })


def _scale_set_config(scale_set: str) -> dict[str, str]:
    return _configured_map("scaleSets").get(scale_set, {
        "pool": "unmapped",
        "runnerGroup": "unmapped",
        "nodeType": "unknown",
        "capacityType": "unknown",
        "org": "unmapped",
    })


def _configured_pools() -> set[str]:
    pools = {"github-hosted", "unmapped"}
    for key in ("runnerGroups", "jobLabels", "scaleSets"):
        for config in _configured_map(key).values():
            pool = config.get("pool")
            if pool:
                pools.add(pool)
    return pools


def _configured_pool_groups() -> set[tuple[str, str]]:
    pairs = {("github-hosted", "github-hosted"), ("unmapped", "unmapped")}
    for key, fallback_group in (("runnerGroups", "unmapped"), ("jobLabels", "unmapped"), ("scaleSets", "unmapped")):
        for name, config in _configured_map(key).items():
            pool = config.get("pool", "unmapped")
            group = config.get("runnerGroup", name if key != "jobLabels" else fallback_group)
            pairs.add((pool, group))
    return pairs


def _age_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
    except (ValueError, TypeError):
        return None
    return max(0.0, time.time() - timestamp)


def _run_job_details(task: tuple[str, dict, str]) -> list[dict] | None:
    """Fetch a run's jobs with a bounded cache for stable queued runs.

    A queued workflow run cannot have a runner-assigned job until its run status changes,
    so its job labels/status are stable enough to reuse. In-progress runs refresh on the
    configured short interval. This avoids repeating hundreds of identical detail calls
    every current-state poll while keeping runner registration and workflow-run counts
    on the normal poll cadence.
    """
    full_name, run, token = task
    run_id = run.get("id")
    if not isinstance(run_id, int):
        return []
    status = str(run.get("status") or "")
    now = time.monotonic()
    cached = JOB_DETAILS_CACHE.get(run_id)
    if cached and cached[0] == full_name and cached[1] == status:
        if status == "queued":
            if cached[3] is not None or now - cached[2] < 15:
                return cached[3]
        elif now - cached[2] < JOB_DETAIL_REFRESH_SECONDS:
            return cached[3]

    jobs: list[dict] = []
    page = 1
    opener = _thread_opener()
    while True:
        url = f"{API}/repos/{urllib.parse.quote(full_name, safe='/')}/actions/runs/{run_id}/jobs?per_page=100&page={page}"
        try:
            data, _ = _json_request(url, token=token, opener=opener)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                JOB_DETAILS_CACHE[run_id] = (full_name, status, now, None)
                return None
            raise
        batch = data.get("jobs", []) if isinstance(data, dict) else []
        if not isinstance(batch, list):
            raise PollError("GitHub returned an invalid workflow-job response")
        jobs.extend(job for job in batch if isinstance(job, dict))
        if len(batch) < 100:
            break
        page += 1
    JOB_DETAILS_CACHE[run_id] = (full_name, status, time.monotonic(), jobs)
    return jobs


def _snapshot() -> dict[str, object]:
    token = _github_token()
    groups = _github_pages(f"/orgs/{ORG}/actions/runner-groups", token, "runner_groups")
    runner_counts: dict[tuple[str, str, str], int] = {}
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
            pool = _runner_group_config(group).get("pool", "unmapped")
            states = ["online" if online else "offline"]
            if online:
                states.append("busy" if busy else "idle")
            for state in states:
                key = (group, pool, state)
                runner_counts[key] = runner_counts.get(key, 0) + 1
    for group_row in groups:
        group = str(group_row.get("name", "unknown"))
        pool = _runner_group_config(group).get("pool", "unmapped")
        for state in ("online", "offline", "busy", "idle"):
            runner_counts.setdefault((group, pool, state), 0)

    queue_jobs: dict[tuple[str, str, str, str, str], int] = {}
    running_jobs: dict[tuple[str, str, str, str, str], int] = {}
    queue_jobs_by_pool: dict[tuple[str, str, str], int] = {
        (ORG, pool, group): 0 for pool, group in _configured_pool_groups()
    }
    running_jobs_by_pool: dict[tuple[str, str, str], int] = dict(queue_jobs_by_pool)
    queue_runs: dict[tuple[str, str, str, str, str], set[int]] = {}
    running_runs: dict[tuple[str, str, str, str, str], set[int]] = {}
    queued_workflow_runs: dict[tuple[str, str, str], set[int]] = {}
    stale_queued_workflow_runs: dict[tuple[str, str, str], set[int]] = {}
    running_workflow_runs: dict[tuple[str, str, str], set[int]] = {}
    queue_oldest_age: dict[tuple[str, str, str, str, str], float] = {}
    repositories: set[str] = set()
    workflows: set[tuple[str, str]] = set()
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

    run_tasks: list[tuple[str, str, dict]] = []
    seen_run_ids: set[int] = set()
    for repo in repo_rows:
        full_name = repo.get("full_name")
        if not isinstance(full_name, str):
            continue
        repo_name = full_name.split("/", 1)[-1]
        repositories.add(repo_name)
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
            seen_run_ids.add(run_id)
            workflow = str(run.get("name") or "unknown")[:100]
            workflows.add((repo_name, workflow))
            run_status = str(run.get("status") or "")
            if run_status == "queued":
                age = _age_seconds(run.get("created_at"))
                if age is not None and age > STALE_RUN_AGE_HOURS * 3600:
                    stale_key = (ORG, repo_name, workflow)
                    stale_queued_workflow_runs.setdefault(stale_key, set()).add(run_id)
                    # These old records cannot represent prompt work. Track
                    # them separately and avoid one API request per stale run.
                    continue
                queued_workflow_runs.setdefault((ORG, repo_name, workflow), set()).add(run_id)
            elif run_status == "in_progress":
                running_workflow_runs.setdefault((ORG, repo_name, workflow), set()).add(run_id)
            run_tasks.append((full_name, repo_name, run))

    # Jobs are a separate endpoint per run. Fetch those details concurrently on the
    # initial pass, then reuse stable queued-run details until the run itself starts.
    # This keeps the configured one-minute poll from repeating hundreds of identical
    # job-detail requests while preserving frequent refresh for in-progress runs.
    tasks = [(full_name, run, token) for full_name, _repo_name, run in run_tasks]
    with ThreadPoolExecutor(max_workers=JOB_API_WORKERS) as executor:
        job_results = executor.map(_run_job_details, tasks)
        for (full_name, repo_name, run), jobs in zip(run_tasks, job_results):
            run_id = run["id"]
            workflow = str(run.get("name") or "unknown")[:100]
            if jobs is None:
                # GitHub can expose a queued run before its job list is materialized.
                # Keep it visible, but don't invent a queued-job count or pool.
                if run.get("status") == "queued":
                    queue_runs.setdefault((ORG, repo_name, workflow, "unmapped", "unmapped"), set()).add(run_id)
                continue
            for job in jobs:
                if job.get("status") not in ("queued", "in_progress"):
                    continue
                labels = job.get("labels", [])
                labels = [str(label) for label in labels] if isinstance(labels, list) else []
                pool, runner_group = _job_pool(labels)
                key = (ORG, repo_name, workflow, pool, runner_group)
                aggregate_key = key
                if job.get("status") == "queued":
                    queue_jobs[key] = queue_jobs.get(key, 0) + 1
                    pool_key = (ORG, pool, runner_group)
                    queue_jobs_by_pool[pool_key] = queue_jobs_by_pool.get(pool_key, 0) + 1
                    queue_runs.setdefault(aggregate_key, set()).add(run_id)
                    age = _age_seconds(run.get("created_at"))
                    if age is not None:
                        queue_oldest_age[aggregate_key] = max(queue_oldest_age.get(aggregate_key, 0.0), age)
                else:
                    running_jobs[key] = running_jobs.get(key, 0) + 1
                    pool_key = (ORG, pool, runner_group)
                    running_jobs_by_pool[pool_key] = running_jobs_by_pool.get(pool_key, 0) + 1
                    running_runs.setdefault(aggregate_key, set()).add(run_id)
    now_mono = time.monotonic()
    for run_id, cached in list(JOB_DETAILS_CACHE.items()):
        if run_id not in seen_run_ids and now_mono - cached[2] > 86400:
            JOB_DETAILS_CACHE.pop(run_id, None)

    kube_opener, kube_root, kube_token = _kube_api()
    namespace = urllib.parse.quote(ARC_NAMESPACE, safe="")
    ars = _kube_get(f"/apis/actions.github.com/v1alpha1/namespaces/{namespace}/autoscalingrunnersets", kube_token, kube_opener, kube_root)
    pods = _kube_get(f"/api/v1/namespaces/{namespace}/pods", kube_token, kube_opener, kube_root)
    capacity: dict[tuple[str, str, str, str, str, str, str], int] = {}
    scale_sets: set[str] = set()
    for item in ars["items"]:
        metadata = item.get("metadata", {})
        spec = item.get("spec", {})
        status = item.get("status", {})
        name = str(metadata.get("name", "unknown"))
        scale_sets.add(name)
        for key, field in (("min", "minRunners"), ("max", "maxRunners")):
            value = spec.get(field, 0)
            attrs = _scale_set_config(name)
            capacity[(name, attrs["org"], attrs["pool"], attrs["runnerGroup"], attrs["nodeType"], attrs["capacityType"], key)] = int(value) if isinstance(value, (int, float)) else 0
        for key, field in (("current", "currentRunners"), ("pending", "pendingEphemeralRunners"), ("running", "runningEphemeralRunners")):
            value = status.get(field, 0)
            attrs = _scale_set_config(name)
            capacity[(name, attrs["org"], attrs["pool"], attrs["runnerGroup"], attrs["nodeType"], attrs["capacityType"], key)] = int(value) if isinstance(value, (int, float)) else 0
    pod_counts: dict[tuple[str, str, str, str, str, str, str, str], int] = {}
    pending_pods: dict[tuple[str, str, str, str, str, str, str, str], tuple[float, bool]] = {}
    for pod in pods["items"]:
        metadata = pod.get("metadata", {})
        labels = metadata.get("labels", {}) or {}
        scale_set = labels.get("actions.github.com/scale-set-name")
        if scale_set not in scale_sets:
            continue
        phase = str((pod.get("status", {}) or {}).get("phase", "unknown")).lower()
        node = str((pod.get("spec", {}) or {}).get("nodeName") or "unscheduled")
        attrs = _scale_set_config(str(scale_set))
        key = (str(scale_set), attrs["org"], attrs["pool"], attrs["runnerGroup"], attrs["nodeType"], attrs["capacityType"], phase, node)
        pod_counts[key] = pod_counts.get(key, 0) + 1
        if phase == "pending":
            age = _age_seconds(metadata.get("creationTimestamp"))
            pod_name = str(metadata.get("name", "unknown"))
            conditions = (pod.get("status", {}) or {}).get("conditions", [])
            unschedulable = any(
                isinstance(condition, dict)
                and condition.get("type") == "PodScheduled"
                and condition.get("status") == "False"
                and condition.get("reason") == "Unschedulable"
                for condition in conditions
            ) if isinstance(conditions, list) else False
            if age is not None:
                pending_key = (str(scale_set), attrs["org"], attrs["pool"], attrs["runnerGroup"], attrs["nodeType"], attrs["capacityType"], pod_name, node)
                pending_pods[pending_key] = (age, unschedulable)

    running_workflows_by_pool: dict[tuple[str, str, str], int] = {
        (ORG, pool, group): 0 for pool, group in _configured_pool_groups()
    }
    for (_, _, _, pool, runner_group), run_ids in running_runs.items():
        key = (ORG, pool, runner_group)
        running_workflows_by_pool[key] = running_workflows_by_pool.get(key, 0) + len(run_ids)

    return {
        "runner_counts": runner_counts,
        "queue_jobs": queue_jobs,
        "queue_runs": queue_runs,
        "running_jobs": running_jobs,
        "queued_workflow_runs": queued_workflow_runs,
        "stale_queued_workflow_runs": stale_queued_workflow_runs,
        "running_workflow_runs": running_workflow_runs,
        "queue_jobs_by_pool": queue_jobs_by_pool,
        "running_jobs_by_pool": running_jobs_by_pool,
        "running_workflows_by_pool": running_workflows_by_pool,
        "running_runs": running_runs,
        "queue_oldest_age": queue_oldest_age,
        "repositories": repositories,
        "workflows": workflows,
        "capacity": capacity,
        "pod_counts": pod_counts,
        "pending_pods": pending_pods,
        "pools": _configured_pools(),
    }


@dataclass
class RepositoryHistory:
    name: str
    workflow_samples: dict[tuple[str, str], list[tuple[float | None, float]]]
    conclusions: Counter[str]
    actions_sample_limit_reached: bool
    pr_samples: list[float]
    merged_prs: int
    closed_prs: int
    ready_prs: int
    draft_prs: int
    estimated_open_issues: int | None


def _history_repo_snapshot(repo: dict, token: str, cutoff: str) -> RepositoryHistory | None:
    full_name = repo.get("full_name")
    if not isinstance(full_name, str):
        return None
    name = full_name.split("/", 1)[-1]
    opener = _thread_opener()
    try:
        runs = _github_pages(
            f"/repos/{urllib.parse.quote(full_name, safe='/')}/actions/runs?status=completed&created={cutoff}..*",
            token,
            "workflow_runs",
            max_pages=HISTORY_MAX_PAGES,
            opener=opener,
        )
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            # Actions may be disabled for a repository while its PR history
            # remains available. Keep collecting PR metrics.
            runs = []
        else:
            raise

    pulls: list[dict] = []
    for page in range(1, HISTORY_MAX_PAGES + 1):
        data, _ = _json_request(
            f"{API}/repos/{urllib.parse.quote(full_name, safe='/')}/pulls?state=closed&sort=updated&direction=desc&per_page=100&page={page}",
            token=token,
            opener=opener,
        )
        if not isinstance(data, list):
            raise PollError("GitHub returned an invalid pull-request response")
        pulls.extend(row for row in data if isinstance(row, dict))
        if len(data) < 100:
            break
        # The closed-PR list is sorted by most recently updated. Once its
        # oldest record is outside the requested window, older pages add
        # no useful samples and waste API budget.
        oldest_update = data[-1].get("updated_at") if isinstance(data[-1], dict) else None
        oldest_age = _age_seconds(oldest_update)
        if oldest_age is not None and oldest_age > HISTORY_DAYS * 86400:
            break

    ready_prs = 0
    draft_prs = 0
    for page in range(1, 1001):
        data, _ = _json_request(
            f"{API}/repos/{urllib.parse.quote(full_name, safe='/')}/pulls?state=open&per_page=100&page={page}",
            token=token,
            opener=opener,
        )
        if not isinstance(data, list):
            raise PollError("GitHub returned an invalid open pull-request response")
        if any(not isinstance(pull, dict) for pull in data):
            raise PollError("GitHub returned a malformed open pull request")
        draft_count = sum(bool(pull.get("draft")) for pull in data)
        draft_prs += draft_count
        ready_prs += len(data) - draft_count
        if len(data) < 100:
            break
    else:
        raise PollError("GitHub open pull-request pagination exceeded the safety limit")

    workflow_samples: dict[tuple[str, str], list[tuple[float | None, float]]] = {}
    conclusions: Counter[str] = Counter()
    for run_index, run in enumerate(runs):
        created = run.get("created_at")
        started = run.get("run_started_at")
        finished = run.get("updated_at")
        created_age = _age_seconds(created)
        if created_age is None or created_age > HISTORY_DAYS * 86400:
            continue
        conclusions[str(run.get("conclusion") or "unknown")] += 1
        if not started or not finished:
            continue
        duration = max(0.0, (datetime.fromisoformat(finished.replace("Z", "+00:00")) - datetime.fromisoformat(started.replace("Z", "+00:00"))).total_seconds())
        key = (name, str(run.get("name") or "unknown")[:100])
        # Workflow-level created_at/run_started_at are often identical, even
        # when its jobs waited for a runner. Use actual job timestamps for a
        # bounded recent sample instead of reporting misleading zero waits.
        if run_index < HISTORY_QUEUE_RUNS_PER_REPO and isinstance(run.get("id"), int):
            jobs = _github_pages(
                f"/repos/{urllib.parse.quote(full_name, safe='/')}/actions/runs/{run['id']}/jobs",
                token,
                "jobs",
                max_pages=HISTORY_MAX_PAGES,
                opener=opener,
            )
            job_queues: list[float] = []
            for job in jobs:
                job_created = job.get("created_at")
                job_started = job.get("started_at")
                if not job_created or not job_started:
                    continue
                job_queues.append(max(0.0, (datetime.fromisoformat(job_started.replace("Z", "+00:00")) - datetime.fromisoformat(job_created.replace("Z", "+00:00"))).total_seconds()))
            queue = sum(job_queues) / len(job_queues) if job_queues else None
        else:
            queue = None
        workflow_samples.setdefault(key, []).append((queue, duration))

    pr_samples: list[float] = []
    pr_closed = 0
    pr_merged = 0
    for pull in pulls:
        created = pull.get("created_at")
        merged = pull.get("merged_at")
        closed = pull.get("closed_at")
        if created and closed:
            closed_age = _age_seconds(closed)
            if closed_age is not None and closed_age <= HISTORY_DAYS * 86400:
                pr_closed += 1
        if not merged:
            continue
        age = _age_seconds(merged)
        if age is None or age > HISTORY_DAYS * 86400:
            continue
        merge_seconds = max(0.0, (datetime.fromisoformat(merged.replace("Z", "+00:00")) - datetime.fromisoformat(created.replace("Z", "+00:00"))).total_seconds())
        pr_samples.append(merge_seconds)
        pr_merged += 1
    # Repository metadata counts issues and PRs together. The existing
    # installation can read this field and list open PRs without Issues access.
    # Collection isn't atomic across endpoints, so omit inconsistent samples.
    combined_open_count = repo.get("open_issues_count")
    open_pr_count = ready_prs + draft_prs
    estimated_issues = None
    if repo.get("has_issues") and type(combined_open_count) is int and combined_open_count >= open_pr_count:
        estimated_issues = combined_open_count - open_pr_count
    return RepositoryHistory(
        name=name,
        workflow_samples=workflow_samples,
        conclusions=conclusions,
        actions_sample_limit_reached=len(runs) >= HISTORY_MAX_PAGES * 100,
        pr_samples=pr_samples,
        merged_prs=pr_merged,
        closed_prs=pr_closed,
        ready_prs=ready_prs,
        draft_prs=draft_prs,
        estimated_open_issues=estimated_issues,
    )


def _history_snapshot() -> dict[str, object]:
    """Rolling historical aggregates from completed Actions runs and merged PRs."""
    token = _github_token()
    cutoff_epoch = time.time() - HISTORY_DAYS * 86400
    cutoff = datetime.fromtimestamp(cutoff_epoch, timezone.utc).date().isoformat()
    repositories: list[dict] = []
    page = 1
    while True:
        data, _ = _json_request(f"{API}/orgs/{ORG}/repos?type=all&per_page=100&page={page}", token=token)
        batch = data if isinstance(data, list) else []
        repositories.extend(row for row in batch if isinstance(row, dict))
        if len(batch) < 100:
            break
        page += 1

    workflow_samples: dict[tuple[str, str], list[tuple[float | None, float]]] = {}
    pr_samples: dict[str, list[float]] = {}
    pr_merged: dict[str, int] = {}
    pr_closed: dict[str, int] = {}
    repo_history: dict[str, RepositoryHistory] = {}
    with ThreadPoolExecutor(max_workers=HISTORY_API_WORKERS) as executor:
        results = executor.map(
            lambda repo: _history_repo_snapshot(repo, token, cutoff),
            repositories,
        )
        for result in results:
            if result is None:
                continue
            repo_history[result.name] = result
            pr_samples[result.name] = result.pr_samples
            pr_merged[result.name] = result.merged_prs
            pr_closed[result.name] = result.closed_prs
            for key, samples in result.workflow_samples.items():
                workflow_samples.setdefault(key, []).extend(samples)

    return {
        "workflow_samples": workflow_samples,
        "pr_samples": pr_samples,
        "pr_merged": pr_merged,
        "pr_closed": pr_closed,
        "repositories": repo_history,
        "window_days": HISTORY_DAYS,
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
        self.poll_duration = 0.0
        self.poll_interval = POLL_SECONDS
        self.poll_in_progress = False
        self.history: dict[str, object] = {}
        self.history_last_success = 0.0
        self.history_errors = 0
        self.history_poll_duration = 0.0

    def poll_once(self) -> None:
        started = time.monotonic()
        with self.lock:
            self.poll_in_progress = True
        try:
            fresh = _snapshot()
        except Exception as exc:  # keep scrape available and expose sanitized status
            with self.lock:
                self.errors += 1
                self.last_error = type(exc).__name__
                self.poll_duration = time.monotonic() - started
                self.poll_in_progress = False
            LOG.warning("runner metrics poll failed (%s): %s", type(exc).__name__, str(exc)[:160])
            return
        with self.lock:
            self.data = fresh
            self.last_success = time.time()
            self.last_error = ""
            self.poll_duration = time.monotonic() - started
            self.poll_in_progress = False

    def poll_history(self) -> bool:
        started = time.monotonic()
        try:
            fresh = _history_snapshot()
        except Exception as exc:
            with self.lock:
                self.history_errors += 1
                self.history_poll_duration = time.monotonic() - started
            LOG.warning("runner history poll failed (%s): %s", type(exc).__name__, str(exc)[:160])
            return False
        with self.lock:
            self.history = fresh
            self.history_last_success = time.time()
            self.history_poll_duration = time.monotonic() - started
        return True

    def render(self) -> str:
        with self.lock:
            data = self.data
            last_success = self.last_success
            errors = self.errors
            last_error = self.last_error
            poll_in_progress = self.poll_in_progress
            poll_duration = self.poll_duration
        lines = [
            "# HELP fuze_runner_group_runners Registered GitHub runners by group and online/busy state.",
            "# TYPE fuze_runner_group_runners gauge",
        ]
        for (group, pool, state), value in sorted((data.get("runner_counts") or {}).items()):
            lines.append(f'fuze_runner_group_runners{{org="{_escape(ORG)}",group="{_escape(group)}",pool="{_escape(pool)}",state="{_escape(state)}"}} {value}')
        lines.extend([
            "# HELP fuze_runner_pool_info Runner pools configured for dashboard filtering.",
            "# TYPE fuze_runner_pool_info gauge",
        ])
        for pool in sorted(data.get("pools") or set()):
            lines.append(f'fuze_runner_pool_info{{org="{_escape(ORG)}",pool="{_escape(pool)}"}} 1')
        lines.extend([
            "# HELP fuze_arc_scale_set_capacity ARC scale-set configured and observed runner counts.",
            "# TYPE fuze_arc_scale_set_capacity gauge",
        ])
        for (scale_set, org, pool, runner_group, node_type, capacity_type, state), value in sorted((data.get("capacity") or {}).items()):
            lines.append(
                "fuze_arc_scale_set_capacity{"
                f'org="{_escape(org)}",scale_set="{_escape(scale_set)}",pool="{_escape(pool)}",'
                f'runner_group="{_escape(runner_group)}",node_type="{_escape(node_type)}",'
                f'capacity_type="{_escape(capacity_type)}",state="{_escape(state)}"}} {value}'
            )
        lines.extend([
            "# HELP fuze_arc_runner_pods ARC runner pods by scale set, Kubernetes phase, and node.",
            "# TYPE fuze_arc_runner_pods gauge",
        ])
        for (scale_set, org, pool, runner_group, node_type, capacity_type, phase, node), value in sorted((data.get("pod_counts") or {}).items()):
            lines.append(
                "fuze_arc_runner_pods{"
                f'org="{_escape(org)}",scale_set="{_escape(scale_set)}",pool="{_escape(pool)}",'
                f'runner_group="{_escape(runner_group)}",node_type="{_escape(node_type)}",'
                f'capacity_type="{_escape(capacity_type)}",phase="{_escape(phase)}",node="{_escape(node)}"}} {value}'
            )
        lines.extend([
            "# HELP fuze_arc_runner_pending_pod_age_seconds Age of a pending ARC runner pod since creation.",
            "# TYPE fuze_arc_runner_pending_pod_age_seconds gauge",
        ])
        for (scale_set, org, pool, runner_group, node_type, capacity_type, pod, node), (age, _) in sorted((data.get("pending_pods") or {}).items()):
            lines.append(
                "fuze_arc_runner_pending_pod_age_seconds{"
                f'org="{_escape(org)}",scale_set="{_escape(scale_set)}",pool="{_escape(pool)}",'
                f'runner_group="{_escape(runner_group)}",node_type="{_escape(node_type)}",'
                f'capacity_type="{_escape(capacity_type)}",pod="{_escape(pod)}",node="{_escape(node)}"}} {age:.3f}'
            )
        lines.extend([
            "# HELP fuze_arc_runner_pending_pod_unschedulable Whether Kubernetes reports a pending ARC pod as Unschedulable.",
            "# TYPE fuze_arc_runner_pending_pod_unschedulable gauge",
        ])
        for (scale_set, org, pool, runner_group, node_type, capacity_type, pod, node), (_, unschedulable) in sorted((data.get("pending_pods") or {}).items()):
            lines.append(
                "fuze_arc_runner_pending_pod_unschedulable{"
                f'org="{_escape(org)}",scale_set="{_escape(scale_set)}",pool="{_escape(pool)}",'
                f'runner_group="{_escape(runner_group)}",node_type="{_escape(node_type)}",'
                f'capacity_type="{_escape(capacity_type)}",pod="{_escape(pod)}",node="{_escape(node)}"}} {int(unschedulable)}'
            )
        lines.extend([
            "# HELP fuze_runner_repository_info Repositories visible to the read-only GitHub App installation.",
            "# TYPE fuze_runner_repository_info gauge",
        ])
        for repository in sorted(data.get("repositories") or set()):
            lines.append(f'fuze_runner_repository_info{{org="{_escape(ORG)}",repository="{_escape(repository)}"}} 1')
        lines.extend([
            "# HELP fuze_runner_workflow_info Workflow names observed in currently queued or running workflow runs.",
            "# TYPE fuze_runner_workflow_info gauge",
        ])
        for repository, workflow in sorted(data.get("workflows") or set()):
            lines.append(
                f'fuze_runner_workflow_info{{org="{_escape(ORG)}",repository="{_escape(repository)}",workflow="{_escape(workflow)}"}} 1'
            )
        lines.extend([
            "# HELP fuze_runner_queued_jobs Queued GitHub Actions jobs by repository, workflow, and runner pool.",
            "# TYPE fuze_runner_queued_jobs gauge",
        ])
        for (org, repo, workflow, pool, runner_group), value in sorted((data.get("queue_jobs") or {}).items()):
            lines.append(
                f'fuze_runner_queued_jobs{{org="{_escape(org)}",repository="{_escape(repo)}",'
                f'workflow="{_escape(workflow)}",pool="{_escape(pool)}",runner_group="{_escape(runner_group)}"}} {value}'
            )
        lines.extend([
            "# HELP fuze_runner_queued_workflow_runs Distinct workflow runs whose GitHub Actions status is queued.",
            "# TYPE fuze_runner_queued_workflow_runs gauge",
        ])
        for (org, repo, workflow), run_ids in sorted((data.get("queued_workflow_runs") or {}).items()):
            lines.append(
                f'fuze_runner_queued_workflow_runs{{org="{_escape(org)}",repository="{_escape(repo)}",'
                f'workflow="{_escape(workflow)}"}} {len(run_ids)}'
            )
        lines.extend([
            "# HELP fuze_runner_stale_queued_workflow_runs Distinct queued runs older than the configured stale age threshold.",
            "# TYPE fuze_runner_stale_queued_workflow_runs gauge",
        ])
        for (org, repo, workflow), run_ids in sorted((data.get("stale_queued_workflow_runs") or {}).items()):
            lines.append(
                f'fuze_runner_stale_queued_workflow_runs{{org="{_escape(org)}",repository="{_escape(repo)}",'
                f'workflow="{_escape(workflow)}"}} {len(run_ids)}'
            )
        lines.extend([
            "# HELP fuze_runner_queued_jobs_by_pool Queued GitHub Actions job count by configured runner pool, including zero-valued configured pools.",
            "# TYPE fuze_runner_queued_jobs_by_pool gauge",
        ])
        for (org, pool, runner_group), value in sorted((data.get("queue_jobs_by_pool") or {}).items()):
            lines.append(
                f'fuze_runner_queued_jobs_by_pool{{org="{_escape(org)}",pool="{_escape(pool)}",'
                f'runner_group="{_escape(runner_group)}"}} {value}'
            )
        lines.extend([
            "# HELP fuze_runner_queued_workflows Distinct queued workflow runs with queued jobs by repository and pool.",
            "# TYPE fuze_runner_queued_workflows gauge",
        ])
        for (org, repo, workflow, pool, runner_group), run_ids in sorted((data.get("queue_runs") or {}).items()):
            lines.append(
                f'fuze_runner_queued_workflows{{org="{_escape(org)}",repository="{_escape(repo)}",'
                f'workflow="{_escape(workflow)}",pool="{_escape(pool)}",runner_group="{_escape(runner_group)}"}} {len(run_ids)}'
            )
        lines.extend([
            "# HELP fuze_runner_running_jobs Running GitHub Actions jobs by repository, workflow, and runner pool.",
            "# TYPE fuze_runner_running_jobs gauge",
        ])
        for (org, repo, workflow, pool, runner_group), value in sorted((data.get("running_jobs") or {}).items()):
            lines.append(
                f'fuze_runner_running_jobs{{org="{_escape(org)}",repository="{_escape(repo)}",'
                f'workflow="{_escape(workflow)}",pool="{_escape(pool)}",runner_group="{_escape(runner_group)}"}} {value}'
            )
        lines.extend([
            "# HELP fuze_runner_running_workflow_runs Distinct workflow runs whose GitHub Actions status is in_progress.",
            "# TYPE fuze_runner_running_workflow_runs gauge",
        ])
        for (org, repo, workflow), run_ids in sorted((data.get("running_workflow_runs") or {}).items()):
            lines.append(
                f'fuze_runner_running_workflow_runs{{org="{_escape(org)}",repository="{_escape(repo)}",'
                f'workflow="{_escape(workflow)}"}} {len(run_ids)}'
            )
        lines.extend([
            "# HELP fuze_runner_running_jobs_by_pool Running GitHub Actions job count by configured runner pool, including zero-valued configured pools.",
            "# TYPE fuze_runner_running_jobs_by_pool gauge",
        ])
        for (org, pool, runner_group), value in sorted((data.get("running_jobs_by_pool") or {}).items()):
            lines.append(
                f'fuze_runner_running_jobs_by_pool{{org="{_escape(org)}",pool="{_escape(pool)}",'
                f'runner_group="{_escape(runner_group)}"}} {value}'
            )
        lines.extend([
            "# HELP fuze_runner_running_workflows Distinct workflow runs with an in-progress job by repository and pool.",
            "# TYPE fuze_runner_running_workflows gauge",
        ])
        for (org, repo, workflow, pool, runner_group), run_ids in sorted((data.get("running_runs") or {}).items()):
            lines.append(
                f'fuze_runner_running_workflows{{org="{_escape(org)}",repository="{_escape(repo)}",'
                f'workflow="{_escape(workflow)}",pool="{_escape(pool)}",runner_group="{_escape(runner_group)}"}} {len(run_ids)}'
            )
        lines.extend([
            "# HELP fuze_runner_running_workflows_by_pool Running workflow runs with an in-progress job by configured pool, including zero-valued configured pools.",
            "# TYPE fuze_runner_running_workflows_by_pool gauge",
        ])
        for (org, pool, runner_group), value in sorted((data.get("running_workflows_by_pool") or {}).items()):
            lines.append(
                f'fuze_runner_running_workflows_by_pool{{org="{_escape(org)}",pool="{_escape(pool)}",'
                f'runner_group="{_escape(runner_group)}"}} {value}'
            )
        lines.extend([
            "# HELP fuze_runner_oldest_queued_workflow_age_seconds Age since creation of the oldest run with a queued job; the Actions API does not expose a separate per-job queued_at timestamp.",
            "# TYPE fuze_runner_oldest_queued_workflow_age_seconds gauge",
        ])
        for (org, repo, workflow, pool, runner_group), age in sorted((data.get("queue_oldest_age") or {}).items()):
            lines.append(
                f'fuze_runner_oldest_queued_workflow_age_seconds{{org="{_escape(org)}",repository="{_escape(repo)}",'
                f'workflow="{_escape(workflow)}",pool="{_escape(pool)}",runner_group="{_escape(runner_group)}"}} {age:.3f}'
            )
        lines.extend([
            "# HELP fuze_runner_observability_last_success_timestamp_seconds Unix timestamp of the last complete poll.",
            "# TYPE fuze_runner_observability_last_success_timestamp_seconds gauge",
            f"fuze_runner_observability_last_success_timestamp_seconds {last_success}",
            "# HELP fuze_runner_observability_poll_errors_total Number of failed complete polls.",
            "# TYPE fuze_runner_observability_poll_errors_total counter",
            f"fuze_runner_observability_poll_errors_total {errors}",
            "# HELP fuze_runner_observability_poll_ok Whether the most recent complete poll succeeded.",
            "# TYPE fuze_runner_observability_poll_ok gauge",
            f"fuze_runner_observability_poll_ok {int(not last_error and last_success > 0 and (poll_in_progress or time.time() - last_success < POLL_SECONDS * 3))}",
            "# HELP fuze_runner_observability_poll_interval_seconds Configured target interval between complete polls.",
            "# TYPE fuze_runner_observability_poll_interval_seconds gauge",
            f"fuze_runner_observability_poll_interval_seconds {self.poll_interval}",
            "# HELP fuze_runner_observability_poll_in_progress Whether a current-state scan is running.",
            "# TYPE fuze_runner_observability_poll_in_progress gauge",
            f"fuze_runner_observability_poll_in_progress {int(poll_in_progress)}",
            "# HELP fuze_runner_job_detail_refresh_interval_seconds Refresh target for job details on in-progress runs; stable queued runs refresh when the workflow-run state changes.",
            "# TYPE fuze_runner_job_detail_refresh_interval_seconds gauge",
            f"fuze_runner_job_detail_refresh_interval_seconds {JOB_DETAIL_REFRESH_SECONDS}",
            "# HELP fuze_runner_stale_run_age_threshold_seconds Configured threshold for separating stale queued runs from actionable queue demand.",
            "# TYPE fuze_runner_stale_run_age_threshold_seconds gauge",
            f"fuze_runner_stale_run_age_threshold_seconds {STALE_RUN_AGE_HOURS * 3600}",
            "# HELP fuze_runner_observability_poll_duration_seconds Duration of the latest complete current-state poll.",
            "# TYPE fuze_runner_observability_poll_duration_seconds gauge",
            f"fuze_runner_observability_poll_duration_seconds {poll_duration:.3f}",
            "# HELP fuze_runner_github_api_rate_limit_fallbacks_total GitHub primary-rate-limit responses served from a recently revalidated cached response.",
            "# TYPE fuze_runner_github_api_rate_limit_fallbacks_total counter",
            f"fuze_runner_github_api_rate_limit_fallbacks_total {API_RATE_LIMIT_FALLBACKS}",
            "",
        ])
        with self.lock:
            history = self.history
            history_success = self.history_last_success
            history_errors = self.history_errors
            history_duration = self.history_poll_duration
        lines.extend([
            "# HELP fuze_runner_workflow_average_duration_seconds Average completed workflow duration in the rolling history window.",
            "# TYPE fuze_runner_workflow_average_duration_seconds gauge",
        ])
        for (repo, workflow), samples in sorted((history.get("workflow_samples") or {}).items()):
            if samples:
                lines.append(f'fuze_runner_workflow_average_duration_seconds{{org="{_escape(ORG)}",repository="{_escape(repo)}",workflow="{_escape(workflow)}"}} {sum(x[1] for x in samples)/len(samples):.3f}')
        lines.extend([
            "# HELP fuze_runner_workflow_average_queue_seconds Average job creation-to-start time for a recent sample of completed workflow runs.",
            "# TYPE fuze_runner_workflow_average_queue_seconds gauge",
        ])
        for (repo, workflow), samples in sorted((history.get("workflow_samples") or {}).items()):
            queue_samples = [sample[0] for sample in samples if sample[0] is not None]
            if queue_samples:
                lines.append(f'fuze_runner_workflow_average_queue_seconds{{org="{_escape(ORG)}",repository="{_escape(repo)}",workflow="{_escape(workflow)}"}} {sum(queue_samples)/len(queue_samples):.3f}')
        lines.extend([
            "# HELP fuze_runner_workflow_queue_samples Recent workflow runs with job queue timestamps contributing to queue averages.",
            "# TYPE fuze_runner_workflow_queue_samples gauge",
        ])
        for (repo, workflow), samples in sorted((history.get("workflow_samples") or {}).items()):
            queue_samples = sum(1 for sample in samples if sample[0] is not None)
            if queue_samples:
                lines.append(f'fuze_runner_workflow_queue_samples{{org="{_escape(ORG)}",repository="{_escape(repo)}",workflow="{_escape(workflow)}"}} {queue_samples}')
        lines.extend([
            "# HELP fuze_runner_workflow_completed_samples Completed workflow runs contributing to rolling averages.",
            "# TYPE fuze_runner_workflow_completed_samples gauge",
        ])
        for (repo, workflow), samples in sorted((history.get("workflow_samples") or {}).items()):
            lines.append(f'fuze_runner_workflow_completed_samples{{org="{_escape(ORG)}",repository="{_escape(repo)}",workflow="{_escape(workflow)}"}} {len(samples)}')
        lines.extend([
            "# HELP fuze_runner_pr_open_count Currently open pull requests by repository.",
            "# TYPE fuze_runner_pr_open_count gauge",
            "# HELP fuze_runner_pr_average_time_to_merge_seconds Average time from PR creation to merge in rolling history window.",
            "# TYPE fuze_runner_pr_average_time_to_merge_seconds gauge",
            "# HELP fuze_runner_pr_merged_count Rolling-window merged PR count.",
            "# TYPE fuze_runner_pr_merged_count gauge",
            "# HELP fuze_runner_pr_closed_count Rolling-window closed PR count.",
            "# TYPE fuze_runner_pr_closed_count gauge",
            "# HELP fuze_runner_pr_merge_samples Merged PRs contributing to average time-to-merge.",
            "# TYPE fuze_runner_pr_merge_samples gauge",
            "# HELP fuze_runner_pr_merge_rate Rolling-window merged PRs divided by all closed PRs.",
            "# TYPE fuze_runner_pr_merge_rate gauge",
        ])
        for repo, snapshot in sorted(history.get("repositories", {}).items()):
            labels = f'org="{_escape(ORG)}",repository="{_escape(repo)}"'
            lines.append(f'fuze_runner_pr_open_count{{{labels}}} {snapshot.ready_prs + snapshot.draft_prs}')
        for repo, samples in sorted((history.get("pr_samples") or {}).items()):
            if samples:
                lines.append(f'fuze_runner_pr_average_time_to_merge_seconds{{org="{_escape(ORG)}",repository="{_escape(repo)}"}} {sum(samples)/len(samples):.3f}')
            lines.append(f'fuze_runner_pr_merge_samples{{org="{_escape(ORG)}",repository="{_escape(repo)}"}} {len(samples)}')
        for repo in sorted(set(history.get("pr_merged", {})) | set(history.get("pr_closed", {}))):
            lines.append(f'fuze_runner_pr_merged_count{{org="{_escape(ORG)}",repository="{_escape(repo)}"}} {history["pr_merged"].get(repo, 0)}')
            lines.append(f'fuze_runner_pr_closed_count{{org="{_escape(ORG)}",repository="{_escape(repo)}"}} {history["pr_closed"].get(repo, 0)}')
            closed = history["pr_closed"].get(repo, 0)
            merged = history["pr_merged"].get(repo, 0)
            rate = merged / closed if closed else 0.0
            lines.append(f'fuze_runner_pr_merge_rate{{org="{_escape(ORG)}",repository="{_escape(repo)}"}} {rate:.6f}')
        lines.extend([
            "# HELP fuze_runner_pr_open_by_state Currently open pull requests by draft state.",
            "# TYPE fuze_runner_pr_open_by_state gauge",
            "# HELP fuze_runner_actions_completed_runs Completed workflow runs by conclusion in bounded history.",
            "# TYPE fuze_runner_actions_completed_runs gauge",
            "# HELP fuze_runner_actions_history_sample_limit Whether the Actions history scan hit its per-repository limit.",
            "# TYPE fuze_runner_actions_history_sample_limit gauge",
            "# HELP fuze_runner_github_estimated_open_issues Open issues estimated from repository metadata minus open PRs.",
            "# TYPE fuze_runner_github_estimated_open_issues gauge",
            "# HELP fuze_runner_github_issue_estimates_available Whether an open issue estimate could be computed.",
            "# TYPE fuze_runner_github_issue_estimates_available gauge",
        ])
        for repo, snapshot in sorted(history.get("repositories", {}).items()):
            labels = f'org="{_escape(ORG)}",repository="{_escape(repo)}"'
            for state, count in (("ready", snapshot.ready_prs), ("draft", snapshot.draft_prs)):
                lines.append(f'fuze_runner_pr_open_by_state{{{labels},state="{state}"}} {count}')
            for conclusion, count in sorted(snapshot.conclusions.items()):
                lines.append(f'fuze_runner_actions_completed_runs{{{labels},conclusion="{_escape(conclusion)}"}} {count}')
            lines.append(f'fuze_runner_actions_history_sample_limit{{{labels}}} {int(snapshot.actions_sample_limit_reached)}')
            estimate = snapshot.estimated_open_issues
            lines.append(f'fuze_runner_github_issue_estimates_available{{{labels}}} {int(estimate is not None)}')
            if estimate is not None:
                lines.append(f'fuze_runner_github_estimated_open_issues{{{labels}}} {estimate}')
        lines.extend([
            "# HELP fuze_runner_history_last_success_timestamp_seconds Unix timestamp of latest successful historical data refresh.",
            "# TYPE fuze_runner_history_last_success_timestamp_seconds gauge",
            f"fuze_runner_history_last_success_timestamp_seconds {history_success}",
            "# HELP fuze_runner_history_poll_errors_total Number of failed historical data refreshes.",
            "# TYPE fuze_runner_history_poll_errors_total counter",
            f"fuze_runner_history_poll_errors_total {history_errors}",
            "# HELP fuze_runner_history_poll_interval_seconds Configured interval between rolling history refreshes.",
            "# TYPE fuze_runner_history_poll_interval_seconds gauge",
            f"fuze_runner_history_poll_interval_seconds {HISTORY_POLL_SECONDS}",
            "# HELP fuze_runner_history_retry_interval_seconds Retry interval after a failed history refresh.",
            "# TYPE fuze_runner_history_retry_interval_seconds gauge",
            f"fuze_runner_history_retry_interval_seconds {HISTORY_RETRY_SECONDS}",
            "# HELP fuze_runner_history_api_workers Maximum concurrent repository history scans.",
            "# TYPE fuze_runner_history_api_workers gauge",
            f"fuze_runner_history_api_workers {HISTORY_API_WORKERS}",
            "# HELP fuze_runner_history_queue_runs_per_repository Recent completed runs per repository sampled for job queue time.",
            "# TYPE fuze_runner_history_queue_runs_per_repository gauge",
            f"fuze_runner_history_queue_runs_per_repository {HISTORY_QUEUE_RUNS_PER_REPO}",
            "# HELP fuze_runner_history_window_days Configured rolling history window in days.",
            "# TYPE fuze_runner_history_window_days gauge",
            f"fuze_runner_history_window_days {HISTORY_DAYS}",
            "# HELP fuze_runner_history_poll_ok Whether a history refresh has succeeded within three configured intervals.",
            "# TYPE fuze_runner_history_poll_ok gauge",
            f"fuze_runner_history_poll_ok {int(history_success > 0 and time.time() - history_success < HISTORY_POLL_SECONDS * 3)}",
            "# HELP fuze_runner_history_poll_duration_seconds Duration of the latest rolling-history refresh.",
            "# TYPE fuze_runner_history_poll_duration_seconds gauge",
            f"fuze_runner_history_poll_duration_seconds {history_duration:.3f}",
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
            with COLLECTOR.lock:
                has_snapshot = COLLECTOR.last_success > 0
                scan_running = COLLECTOR.poll_in_progress
                snapshot_age = time.time() - COLLECTOR.last_success
            ready = has_snapshot and (scan_running or snapshot_age < POLL_SECONDS * 3)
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
        started = time.monotonic()
        COLLECTOR.poll_once()
        # Keep the target cadence start-to-start. If a full current-state scan
        # takes longer than the configured interval, start the next one now.
        time.sleep(max(0.0, POLL_SECONDS - (time.monotonic() - started)))


def _history_loop() -> None:
    while True:
        started = time.monotonic()
        succeeded = COLLECTOR.poll_history()
        interval = HISTORY_POLL_SECONDS if succeeded else HISTORY_RETRY_SECONDS
        time.sleep(max(0.0, interval - (time.monotonic() - started)))


if __name__ == "__main__":
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    threading.Thread(target=_poll_loop, name="collector", daemon=True).start()
    threading.Thread(target=_history_loop, name="history-collector", daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
