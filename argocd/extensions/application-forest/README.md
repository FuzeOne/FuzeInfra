# Application Forest

This read-only Argo CD system-level extension draws the visible Application
forest as a React Flow graph with Dagre layout. It uses the APIs authenticated
for the current Argo CD user. It does not request a service token or perform
sync, patch, or delete operations.

## Compatibility and artifact

- The live server is Argo CD `v3.4.4`, whose UI uses React `16.14.0`.
- `react-flow-renderer` is pinned to `9.7.4`, which supports React 16 and 17.
- `react` and `react-dom` build dependencies are pinned to `16.14.0`; the
  bundle imports Argo's `window.React` global and bundles the matching ReactDOM
  support code required by React Flow.
- Dagre and esbuild are pinned in `package.json` and `package-lock.json`.
- `npm run build` produces the browser bundle and copies the same bytes into
  `argocd/install/application-forest/extension-application-forest.js`. The
  install Kustomization keeps a stable ConfigMap name and the build updates a
  SHA-256 Pod template annotation. A changed bundle therefore triggers an
  Argo server rollout without a stale ConfigMap reference.

The Kustomize overlay manages the extension ConfigMap. The standalone
`argocd/install/install-application-forest.sh` installer verifies the live
server is exactly Argo CD v3.4.4, server-side applies that ConfigMap, and strategically
patches only `argocd-server` to mount the bundle read-only at `/tmp/extensions`.
It preserves unrelated Argo CD settings and workloads. Argo CD loads
`extension*.js` files from that directory and exposes the system-level
registration API. The extension appears in the sidebar as **Application
Forest**.

## Data and incomplete visibility

The extension reads `/api/v1/applications`, `/api/v1/projects`, and
`/api/v1/applicationsets` with same-origin credentials. Application parent
edges are derived from Argo's managed-resource inventories, tracking metadata,
and ApplicationSet owner references. It does not infer ownership from Git
directory layout.

If a parent, AppProject, or ApplicationSet is not visible to the current user,
the extension marks that relationship as ambiguous. It does not assert that the
object is missing. The application detail link opens Argo CD's native page.

## Development

```sh
npm ci
npm test
npm run build
```

Tests cover parent ownership, duplicate and cross-root owners, cycles,
ApplicationSet relationships, AppProject governance signals, ambiguous RBAC
visibility, Dagre layout, focused branches, and collapsed subtrees.
