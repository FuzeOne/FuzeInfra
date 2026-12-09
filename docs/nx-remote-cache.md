# Nx remote cache and the `fuze-products` runner pool

Two pieces serve the `FuzeOne/fuze-products` monorepo's CI:

| Piece | Where | What |
|---|---|---|
| `fuze-products` ARC scale set | `argocd/applications/arc-runners.yaml` (`arc-runners-fuze-products`) | Org-scoped set, runner group `fuze-products`, min 1 / max 8, runs on ci nodes and spills onto elastic nodes |
| Runner group | `runners/arc/org-runner-groups.json` + `.github/workflows/arc-org-runner-group.yml` | Restricts the set to the monorepo; created and kept in step by a re-runnable workflow |
| Nx remote cache | `argocd/applications/nx-cache.yaml` → `deploy/nx-cache/` | `nx-cache-server` (Nx self-hosted cache API) on a single-pod SeaweedFS S3 store, namespace `nx-cache`, ClusterIP only |

## Runner pool

`fuze-products` follows the org-pool model FuzeSDLC's `pick-runner` uses
(FuzeOne/FuzeSDLC#626): registered against `https://github.com/FuzeOne` with the
`arc-fuzeone-org-runners` App secret, and limited to the monorepo by an org runner
group. It replaces the per-product sets the 13 product repos had before the merge
(each was max 5 / min 0, retired in #11485). Those repos run on
`low-priority-runner` until they are archived.

Workflows target it with `runs-on: fuze-products`.

### Registering the runner group (re-runnable)

```bash
gh workflow run arc-org-runner-group.yml --repo FuzeOne/FuzeInfra
```

The workflow also runs when `runners/arc/org-runner-groups.json` changes on `main`.
It creates any missing group (visibility `selected`, no public repos), adds every
listed repo that exists, and warns about a listed repo that does not exist yet.
It never removes anything. It authenticates with `GH_TF_TOKEN`, which needs org
runner administration. Until the group exists, the scale set's listener logs a
runner-group error and keeps retrying, so the order doesn't matter.

Check it: `arc-diagnose` (lists `autoscalingrunnersets`), or
`cluster-query.yml` with `-n arc-runners get autoscalingrunnersets`.

## Nx remote cache

* **Server:** `philiplehmann/nx-cache-server` 2.5.6 (Apache-2.0, digest-pinned).
  It implements Nx's self-hosted remote cache OpenAPI (`PUT`/`GET /v1/cache/{hash}`,
  bearer token), the API Nx 20.8+ reads from `NX_SELF_HOSTED_REMOTE_CACHE_SERVER`.
* **Store:** SeaweedFS 4.55 (`weed server -s3`), 30Gi Longhorn volume, pinned to the
  durable Longhorn nodes. FuzeInfra has no in-cluster MinIO, and MinIO's community
  images can no longer be pulled, so SeaweedFS is used instead. The store is
  private to the namespace.
* **Network:** `nx-cache-server` admits only the `arc-runners` namespace and its
  own namespace (`deploy/nx-cache/networkpolicy.yaml`). No Ingress or tunnel host.
* **Secrets:** a single SealedSecret, `nx-cache/nx-cache-credentials`
  (`NX_CACHE_TOKEN`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `s3.json`), sealed
  offline with `scripts/seal-secret.sh`. Each consumer token writes under its
  own prefix (`/fuze-products`).

### How `fuze-products` CI gets the values

| Name | Kind on `FuzeOne/fuze-products` | Value |
|---|---|---|
| `NX_CACHE_URL` | repository **variable** | `http://nx-cache-server.nx-cache.svc.cluster.local` |
| `NX_CACHE_TOKEN` | repository **secret** | the sealed `NX_CACHE_TOKEN` |

In the workflow, on the `fuze-products` runner:

```yaml
env:
  NX_SELF_HOSTED_REMOTE_CACHE_SERVER: ${{ vars.NX_CACHE_URL }}
  NX_SELF_HOSTED_REMOTE_CACHE_ACCESS_TOKEN: ${{ secrets.NX_CACHE_TOKEN }}
```

A GitHub-hosted runner cannot reach the URL, so Nx falls back to its local cache
there. `governance/runner-watch.json` marks the repo `capability: cluster` so the
runner watcher never moves it to hosted runners.

### Rotating the token

1. Generate a value into a throwaway file and re-seal it into the existing manifest:
   `scripts/seal-secret.sh nx-cache/nx-cache-credentials NX_CACHE_TOKEN=@<file> --out deploy/nx-cache/nx-cache-credentials.yaml`
   (it merges, so the other keys stay as they are).
2. Bump `fuzeinfra.io/config-revision` in `deploy/nx-cache/nx-cache-server.yaml`,
   so the pods restart and read the new value. Merge.
3. Update the repo secret: `gh secret set NX_CACHE_TOKEN -R FuzeOne/fuze-products < <file>`,
   then delete the file.

### Verifying from a runner pod

From any job on `runs-on: fuze-products`:

```bash
curl -fsS "$NX_CACHE_URL/health"                       # -> OK
curl -s -o /dev/null -w '%{http_code}\n' \
  -H "Authorization: Bearer $NX_CACHE_TOKEN" "$NX_CACHE_URL/v1/cache/0000"   # -> 404 (miss), not 401/403
```

### Known gaps

* No age-based eviction yet. Watch the volume (`nx-cache-s3-data`, 30Gi). If it
  fills, empty the bucket or recreate the PVC; Nx just repopulates it.
