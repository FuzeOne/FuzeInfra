# =============================================================================
# FuzeInfra ARC runner image
# -----------------------------------------------------------------------------
# The stock `ghcr.io/actions/actions-runner` image ships the Docker CLI but
# NEITHER the Compose v2 NOR the Buildx CLI plugin (verified empirically against
# ghcr.io/actions/actions-runner:latest — both are absent). So any
# `docker compose ...` or `docker buildx ...` step on the ARC scale set fails
# immediately with:
#   "unknown shorthand flag: 'f' in -f"
# (docker treats `compose` as an unknown top-level flag).  DinD (containerMode:
# dind) provides the *daemon* via a sidecar but does not add these client
# plugins — they must live in the runner image.  See FuzeOne/FuzeInfra #223,
# #230, #231, #233, #235.
#
# This image also pre-warms /opt/hostedtoolcache with Python 3.10/3.11/3.12 and
# Node 20 so `actions/setup-python` / `actions/setup-node` resolve from the
# local cache instead of hitting api.github.com / objects.githubusercontent.com
# from a cold pod (setup-python was timing out fetching the version manifest).
# Each warmed Python is ALSO seeded with the harden-gate self-test deps
# (jsonschema + pyyaml + PyNaCl) — see warm-python-toolcache.sh — because the
# in-cluster runner pods have no PyPI egress, so a job-time `pip install` cannot
# land and gate_manifest would drop to structural fallback (gate-identifier /
# gate-vacuous-check red).
#
# It further bakes in `jq`/`curl` and Playwright's browser OS dependencies so
# e2e/visual jobs only run `npx playwright install <browser>` (no apt/root at
# job time). This is the CI-capable runner image register-repo.sh defaults to.
#
# Build + push:  runners/arc/build-and-push-runner-image.sh
# Consumed by:   runners/arc/runner-scale-set-values.yaml (template.spec image)
#                runners/arc/register-repo.sh (--runner-image / RUNNER_IMAGE)
# =============================================================================

# Pinned by digest for reproducibility / supply-chain hardening. The trailing
# tag comment tracks the human-readable ref. Base is Ubuntu 24.04.
FROM ghcr.io/actions/actions-runner@sha256:c42d2486c3e48af611257202bf1616cceaa916d5b56d5a1c84a5a138d206e84f
# ^ ghcr.io/actions/actions-runner:2.339.1 (released 2026-12-16). ARC 0.14.2
# marks a scale set Outdated when the runner exits 7 after GitHub rejects an
# obsolete runner version. Do not disable the runner self-updater in the scale
# set template; this pinned image gives each pod the current runner and lets it
# self-update if GitHub advances its minimum before the image is rebuilt.

USER root

# --- Docker CLI plugins: compose v2 + buildx ---------------------------------
# Installed from Docker's official apt repo so we track upstream releases and
# land the plugins at /usr/libexec/docker/cli-plugins (where the CLI looks).
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl gnupg jq; \
    install -m 0755 -d /etc/apt/keyrings; \
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
      | gpg --dearmor -o /etc/apt/keyrings/docker.gpg; \
    chmod a+r /etc/apt/keyrings/docker.gpg; \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
      https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
      > /etc/apt/sources.list.d/docker.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends docker-compose-plugin docker-buildx-plugin; \
    rm -rf /var/lib/apt/lists/*; \
    # sanity: the plugins must be discoverable by the docker CLI
    docker compose version; \
    docker buildx version

# --- Warm hostedtoolcache: Node 20 -------------------------------------------
# Node distribution tarballs are relocatable, so we drop Node 20 straight into
# the setup-node cache layout (/opt/hostedtoolcache/node/<ver>/x64) + .complete
# marker so actions/setup-node@v4 resolves offline.
ARG NODE_VERSION=20.18.1
RUN set -eux; \
    dir="/opt/hostedtoolcache/node/${NODE_VERSION}/x64"; \
    mkdir -p "$dir"; \
    curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.gz" \
      | tar -xz --strip-components=1 -C "$dir"; \
    touch "/opt/hostedtoolcache/node/${NODE_VERSION}/x64.complete"; \
    "$dir/bin/node" --version

# --- Warm hostedtoolcache: Python 3.10 + 3.11 + 3.12 (+ gate self-test deps) --
# Uses the actions/python-versions relocatable builds (the exact artifacts
# setup-python downloads) so the cache layout + rpath fixups are correct. 3.12
# is included because the harden-gate self-test jobs pin `python-version: 3.12`;
# without it warmed, setup-python resolves 3.12 to a FRESH download carrying
# none of the baked packages. warm-python-toolcache.sh ALSO seeds each warmed
# interpreter with jsonschema + pyyaml + PyNaCl (see its header) so
# gate_manifest's full-validation self-tests pass on the egress-restricted
# in-cluster runner instead of dropping to structural fallback. The multi-line
# jq lives in the helper script (Dockerfile RUN can't hold it inline).
COPY warm-python-toolcache.sh /usr/local/bin/warm-python-toolcache.sh
RUN chmod +x /usr/local/bin/warm-python-toolcache.sh; \
    /usr/local/bin/warm-python-toolcache.sh 3.10 3.11 3.12

# --- GitHub CLI (gh) ---------------------------------------------------------
# Installed from GitHub's official apt repo. In workflows it authenticates via
# the automatic GITHUB_TOKEN / GH_TOKEN env var — no static credential baked in.
RUN set -eux; \
    curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
      | dd of=/usr/share/keyrings/githubcli-archive-keyring.gpg; \
    chmod go+r /usr/share/keyrings/githubcli-archive-keyring.gpg; \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] \
      https://cli.github.com/packages stable main" \
      > /etc/apt/sources.list.d/github-cli.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends gh; \
    rm -rf /var/lib/apt/lists/*; \
    gh --version

# --- Helm (Kubernetes package manager) ---------------------------------------
# Baked in so helm-validate.yml jobs on the staging runner don't download helm
# per-run. azure/setup-helm@v5 detects a matching version and skips the fetch.
# Version must match the `version:` pin in .github/workflows/helm-validate.yml.
ARG HELM_VERSION=3.16.4
RUN set -eux; \
    curl -sSLo /tmp/helm.tar.gz \
      "https://get.helm.sh/helm-v${HELM_VERSION}-linux-amd64.tar.gz"; \
    tar -xzf /tmp/helm.tar.gz -C /tmp linux-amd64/helm; \
    install -m0755 /tmp/linux-amd64/helm /usr/local/bin/helm; \
    helm version; \
    rm -rf /tmp/helm.tar.gz /tmp/linux-amd64

# --- kubeconform (Kubernetes manifest validation) ----------------------------
# Baked in so helm-validate.yml jobs skip the per-run download entirely. The
# workflow's install step is idempotent — it checks `command -v kubeconform`
# first and skips the download when this binary is on PATH.
ARG KUBECONFORM_VERSION=0.6.7
RUN set -eux; \
    curl -sSLo /tmp/kubeconform.tar.gz \
      "https://github.com/yannh/kubeconform/releases/download/v${KUBECONFORM_VERSION}/kubeconform-linux-amd64.tar.gz"; \
    tar -xzf /tmp/kubeconform.tar.gz -C /tmp kubeconform; \
    install -m0755 /tmp/kubeconform /usr/local/bin/kubeconform; \
    kubeconform -v; \
    rm /tmp/kubeconform.tar.gz /tmp/kubeconform

# --- Playwright browser system dependencies ----------------------------------
# e2e / visual-regression jobs run Playwright. The heavy, root-requiring part is
# the OS-level libraries the browsers need (libnss3, libatk, fonts, …); baking
# those in via Playwright's own `install-deps` resolver means consumer jobs only
# need `npx playwright install <browser>` — which downloads the browser binary
# into the (unprivileged) runner cache and needs neither apt nor root at job
# time. Uses the warmed Node from the toolcache. Pin PLAYWRIGHT_VERSION to the
# consumers' Playwright major so the dep list matches.
ARG PLAYWRIGHT_VERSION=1.49.1
RUN set -eux; \
    export PATH="/opt/hostedtoolcache/node/${NODE_VERSION}/x64/bin:$PATH"; \
    npx --yes "playwright@${PLAYWRIGHT_VERSION}" install-deps; \
    rm -rf /var/lib/apt/lists/* /root/.npm

USER runner
