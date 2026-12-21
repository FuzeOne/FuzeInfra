# FuzeInfra live GitOps audit and migration inventory

**Snapshot:** 2026-12-21, read-only against Kubernetes context `contabo-prod`. This is a point-in-time inventory; refresh before any migration. Application specs and statuses were read from the cluster API. Source manifests were reviewed in the accessible FuzeOne repositories. No production resources were changed.

## Scope and evidence

- Current cluster context: `contabo-prod`; all 66 Applications target `https://kubernetes.default.svc`. No Argo CD cluster registration Secrets were present, so the live audit found no additional configured destination clusters.
- Live inventory: 66 Applications, 17 AppProjects, 0 installed ApplicationSet objects, and no `applicationsets.argoproj.io` CRD. An ApplicationSet controller Deployment exists but has no API/CRD to reconcile.
- Argo CD server image: `quay.io/argoproj/argocd:v3.4.4`.
- Argo-managed inventory from Application status: 1,004 managed-resource references, 1,004 unique `(group, kind, namespace, name)` keys, and no duplicate managed-resource keys across Application status inventories. This is the inventory recorded by Argo; it does not prove every object with stale tracking metadata is represented.
- Baseline health: 59 Healthy, 3 Degraded, 1 Progressing, 3 Unknown. Sync: 60 Synced, 2 OutOfSync, 4 Unknown. Default project usage: 19 Applications.
- Existing parent links: 14 Applications carry `argocd.argoproj.io/tracking-id` parent metadata; the listed parent relationships also appear in their parents’ managed resource lists. Other current Applications are directly registered.
- AppProjects currently permit broad namespace resource access. The live `fuzeinfra` project permits all resource groups/kinds and multiple destination namespaces; product repos include independently owned App-of-Apps and AppProject bootstrap conventions.
- Argo CD RBAC has `fuzeinfra-admins` mapped to `role:admin`; `policy.default` is empty. No admission policy engine/webhook for Argo Application/AppProject governance was found. The webhooks present are External Secrets and Longhorn.
- FuzeInfra has two active/legacy registration paths: `.github/workflows/deploy-prod.yml` regularly applies every project and top-level Application manifest (with environment skips), while `.github/workflows/argocd-register.yml` handles consumer onboarding. `argocd/applications.yaml` is another legacy direct Application entry and embeds an AppProject. Terraform provisions Argo CD and directly applies selected Application manifests. Recovery and ARC bootstrap workflows also apply/sync targeted Applications.
- FuzeAgent, FuzeFront and FuzeKeys own existing App-of-Apps manifests in their own repositories; their ownership docs conflict with central-only AppProject management unless migrated together. FuzeKeys currently bootstraps its project through `default`. Mendys Robotics repository listing was not available to the connected GitHub identity; its live Applications are visible but its source-side ownership and recovery automation remain unaudited.

## Application inventory

The proposed root column is an initial classification candidate only, derived from current project/source/namespace/name. It requires owner/source review before ownership is changed. “Parent” records the current tracking annotation, not a desired state. Resource counts are from the live Application status.

| Application | Current parent | AppProject | Source repository | Path/chart | Revision | Destination namespace | Sync | Health | Auto sync (prune/self-heal) | Managed resources | Candidate root |
|---|---|---|---|---|---|---|---|---|---|---:|---|
| a2a-shared | fuzeagent-apps | fuzeagent | https://github.com/FuzeOne/FuzeAgent.git | deploy/helm/a2a-shared | main | fuzeagent | Synced | Healthy | true/true | 6 | fuze-products (candidate) |
| admin-ui-access | — | default | https://github.com/FuzeOne/FuzeInfra.git | deploy/admin-ui-access | main | opencost | Synced | Healthy | true/true | 7 | fuze-platform (candidate) |
| arc-runners-high-priority-runner | — | fuzeinfra | ghcr.io/actions/actions-runner-controller-charts; https://github.com/FuzeOne/FuzeInfra.git | gha-runner-scale-set;  | 0.14.2; main | arc-runners | Synced | Healthy | false/true | 3 | fuze-platform (candidate) |
| arc-runners-high-priority-runner-elastic | — | fuzeinfra | ghcr.io/actions/actions-runner-controller-charts; https://github.com/FuzeOne/FuzeInfra.git | gha-runner-scale-set;  | 0.14.2; main | arc-runners | Synced | Healthy | false/true | 3 | fuze-platform (candidate) |
| arc-runners-low-priority-runner | — | fuzeinfra | ghcr.io/actions/actions-runner-controller-charts; https://github.com/FuzeOne/FuzeInfra.git | gha-runner-scale-set;  | 0.14.2; main | arc-runners | Synced | Healthy | false/true | 3 | fuze-platform (candidate) |
| arc-runners-mendysrobotics | — | fuzeinfra | ghcr.io/actions/actions-runner-controller-charts; https://github.com/FuzeOne/FuzeInfra.git | gha-runner-scale-set;  | 0.14.2; main | arc-runners | Synced | Progressing | false/true | 3 | mendys-robotics (candidate) |
| arc-runners-mendysroboticsscrapers | — | fuzeinfra | ghcr.io/actions/actions-runner-controller-charts; https://github.com/FuzeOne/FuzeInfra.git | gha-runner-scale-set;  | 0.14.2; main | arc-runners | Synced | Healthy | false/true | 3 | mendys-robotics (candidate) |
| arc-runners-mendysroboticswp | — | fuzeinfra | ghcr.io/actions/actions-runner-controller-charts; https://github.com/FuzeOne/FuzeInfra.git | gha-runner-scale-set;  | 0.14.2; main | arc-runners | Synced | Healthy | false/true | 3 | mendys-robotics (candidate) |
| arc-selfheal | — | fuzeinfra | https://github.com/FuzeOne/FuzeInfra.git | runners/arc/gitops | main | arc-systems | Synced | Degraded | true/true | 16 | fuze-platform (candidate) |
| external-secrets | — | default | https://charts.external-secrets.io | external-secrets | 2.15.0 | external-secrets | Synced | Healthy | false/true | 45 | fuze-platform (candidate) |
| fuzeagent | fuzeagent-apps | fuzeagent | https://github.com/FuzeOne/FuzeAgent.git | deploy/helm/fuzeagent | main | fuzeagent | Synced | Healthy | true/true | 26 | fuze-products (candidate) |
| fuzeagent-apps | — | fuzeagent | https://github.com/FuzeOne/FuzeAgent.git | deploy/argocd/applications | main | argocd | Synced | Healthy | true/true | 3 | fuze-products (candidate) |
| fuzeagent-sealed | fuzeagent-apps | fuzeagent | https://github.com/FuzeOne/FuzeAgent.git | deploy/contabo/sealed | main | fuzeagent | Synced | Healthy | false/true | 3 | fuze-products (candidate) |
| fuzebi | — | fuzebi | https://github.com/FuzeOne/FuzeBI.git | helm/fuzebi | main | fuzebi | Synced | Healthy | true/true | 17 | fuze-products (candidate) |
| fuzebi-sealed | — | fuzebi | https://github.com/FuzeOne/FuzeBI.git | deploy/argocd/sealed | main | fuzebi | Synced | Healthy | false/true | 1 | fuze-products (candidate) |
| fuzecall | — | fuzecall | https://github.com/FuzeOne/FuzeCall.git | deploy/helm/fuzecall | main | fuzecall | Synced | Healthy | true/true | 5 | fuze-products (candidate) |
| fuzecall-sealed | — | fuzecall | https://github.com/FuzeOne/FuzeCall.git | deploy/argocd/sealed | main | fuzecall | Synced | Healthy | false/true | 3 | fuze-products (candidate) |
| fuzecontact-prod | — | default | https://github.com/FuzeOne/FuzeContact.git | helm/fuzecontact | main | fuzecontact | Synced | Healthy | true/true | 8 | fuze-products (candidate) |
| fuzecontact-sealed | — | default | https://github.com/FuzeOne/FuzeContact.git | deploy/sealed-secrets | main | fuzecontact | Synced | Healthy | false/true | 3 | fuze-products (candidate) |
| fuzedeploy | — | fuzedeploy | https://github.com/FuzeOne/FuzeDeploy.git | deploy/helm/fuzedeploy | main | fuzedeploy | Synced | Healthy | true/true | 13 | fuze-products (candidate) |
| fuzedeploy-sealed | — | fuzedeploy | https://github.com/FuzeOne/FuzeDeploy.git | deploy/argocd/sealed | main | fuzedeploy | Synced | Healthy | false/true | 3 | fuze-products (candidate) |
| fuzeexecutive | — | fuzeexecutive | https://github.com/FuzeOne/FuzeExecutive.git | helm/fuzeexecutive | main | fuzeexecutive | Synced | Healthy | true/true | 13 | fuze-products (candidate) |
| fuzeexecutive-sealed | — | fuzeexecutive | https://github.com/FuzeOne/FuzeExecutive.git | deploy/argocd/sealed | main | fuzeexecutive | Synced | Healthy | false/true | 3 | fuze-products (candidate) |
| fuzefinance-prod | — | fuzefinance | https://github.com/FuzeOne/FuzeFinance.git | helm/fuzefinance | main | fuzefinance | Synced | Healthy | true/true | 10 | fuze-products (candidate) |
| fuzefinance-sealed | — | fuzefinance | https://github.com/FuzeOne/FuzeFinance.git | deploy/argocd/sealed | main | fuzefinance | Synced | Healthy | true/true | 1 | fuze-products (candidate) |
| fuzefront | fuzefront-apps | fuzefront | https://github.com/FuzeOne/FuzeFront.git | deploy/helm/fuzefront | master | fuzefront | Synced | Healthy | true/true | 98 | fuze-products (candidate) |
| fuzefront-apps | — | fuzefront | https://github.com/FuzeOne/FuzeFront.git | deploy/argocd/applications | master | argocd | Synced | Healthy | true/true | 4 | fuze-products (candidate) |
| fuzefront-sealed | fuzefront-apps | fuzefront | https://github.com/FuzeOne/FuzeFront.git | deploy/contabo/sealed | master | fuzefront | Synced | Healthy | false/true | 7 | fuze-products (candidate) |
| fuzehub | — | default | https://github.com/FuzeOne/FuzeHub.git | helm/fuzehub | main | fuzehub | Synced | Healthy | true/true | 21 | fuze-products (candidate) |
| fuzeinfra-prod | — | fuzeinfra | https://github.com/FuzeOne/FuzeInfra.git | helm/fuzeinfra | main | fuzeinfra | Synced | Healthy | true/true | 193 | fuze-platform (candidate) |
| fuzeinfra-sealed-secrets | — | fuzeinfra | https://github.com/FuzeOne/FuzeInfra.git | deploy/sealed-secrets | main | fuzeinfra | Synced | Healthy | true/true | 36 | fuze-platform (candidate) |
| fuzeinfra-tempo-ha | — | fuzeinfra | https://grafana-community.github.io/helm-charts | tempo-distributed | 2.26.2 | fuzeinfra | Synced | Healthy | true/true | 25 | fuze-platform (candidate) |
| fuzekeys-apps | — | default | https://github.com/FuzeOne/FuzeKeys.git | deploy/argocd/applications | master | argocd | Synced | Healthy | true/true | 3 | fuze-products (candidate) |
| fuzekeys-platform | fuzekeys-apps | fuzekeys | https://github.com/FuzeOne/FuzeKeys.git | deploy/helm/fuzekeys | master | fuzekeys | OutOfSync | Degraded | true/true | 22 | fuze-products (candidate) |
| fuzekeys-sealed | fuzekeys-apps | fuzekeys | https://github.com/FuzeOne/FuzeKeys.git | deploy/argocd/sealed | master | fuzekeys | Synced | Healthy | false/true | 5 | fuze-products (candidate) |
| fuzemarket | — | fuzemarket | https://github.com/FuzeOne/FuzeMarket.git | deploy/helm/fuzemarket | main | fuzemarket | Synced | Healthy | true/true | 14 | fuze-products (candidate) |
| fuzemerchandize | — | fuzemerchandize | https://github.com/FuzeOne/FuzeMerchandize.git | helm/fuzemerchandize | main | fuzemerchandize | Synced | Healthy | true/true | 10 | fuze-products (candidate) |
| fuzemerchandize-sealed | — | fuzemerchandize | https://github.com/FuzeOne/FuzeMerchandize.git | deploy/argocd/sealed | main | fuzemerchandize | Synced | Healthy | false/true | 3 | fuze-products (candidate) |
| fuzepicker | fuzepicker-apps | fuzepicker | https://github.com/FuzeOne/FuzePicker.git | deploy/helm/fuzepicker | master | fuzepicker | Synced | Healthy | true/true | 12 | fuze-products (candidate) |
| fuzepicker-apps | — | fuzepicker | https://github.com/FuzeOne/FuzePicker.git | deploy/argocd/applications | master | argocd | Synced | Healthy | true/true | 2 | fuze-products (candidate) |
| fuzepicker-sealed | fuzepicker-apps | fuzepicker | https://github.com/FuzeOne/FuzePicker.git | deploy/contabo/sealed | master | fuzepicker | Synced | Healthy | false/true | 3 | fuze-products (candidate) |
| fuzeplan | — | fuzeplan | https://github.com/FuzeOne/FuzePlan.git | deploy/helm/fuzeplan | main | fuzeplan | Synced | Healthy | true/true | 18 | fuze-products (candidate) |
| fuzeplan-sealed | — | fuzeplan | https://github.com/FuzeOne/FuzePlan.git | deploy/argocd/sealed | main | fuzeplan | Synced | Healthy | false/true | 1 | fuze-products (candidate) |
| fuzequality | fuzefront-apps | fuzefront | https://github.com/FuzeOne/FuzeFront.git | FuzeQuality/deploy/helm/fuzequality | master | fuzequality | Synced | Healthy | true/true | 21 | fuze-products (candidate) |
| fuzesales-prod | — | default | https://github.com/FuzeOne/FuzeSales.git | helm/fuzesales | main | fuzesales | Synced | Healthy | true/true | 9 | fuze-products (candidate) |
| fuzesales-sealed | — | default | https://github.com/FuzeOne/FuzeSales.git | deploy/sealed-secrets | main | fuzesales | Synced | Healthy | false/true | 3 | fuze-products (candidate) |
| fuzeservice-prod | — | default | https://github.com/FuzeOne/FuzeService.git | helm/fuzeservice | main | fuzeservice | Synced | Healthy | true/true | 10 | fuze-products (candidate) |
| fuzeservice-sealed | — | default | https://github.com/FuzeOne/FuzeService.git | deploy/sealed-secrets | main | fuzeservice | Synced | Healthy | false/true | 2 | fuze-products (candidate) |
| fuzesocial | — | fuzesocial | https://github.com/FuzeOne/FuzeSocial | deploy/helm/fuzesocial | master | fuzesocial | Synced | Healthy | true/true | 29 | fuze-products (candidate) |
| fuzesocial-sealed | — | fuzesocial | https://github.com/FuzeOne/FuzeSocial.git | deploy/contabo/sealed | master | fuzesocial | Synced | Healthy | false/true | 2 | fuze-products (candidate) |
| fuzex | — | fuzex | https://github.com/FuzeOne/FuzeX.git | deploy/helm/fuzex | master | fuzex | Synced | Healthy | false/true | 10 | fuze-products (candidate) |
| harbor | — | default | https://helm.goharbor.io | harbor | 1.16.0 | harbor | OutOfSync | Degraded | true/true | 34 | fuze-platform (candidate) |
| headlamp | — | default | https://kubernetes-sigs.github.io/headlamp/ | headlamp | 0.45.0 | headlamp | Synced | Healthy | true/true | 7 | fuze-platform (candidate) |
| litellm | — | fuzeinfra | https://github.com/FuzeOne/FuzeInfra.git | helm/litellm | main | fuzeinfra | Synced | Healthy | true/true | 5 | fuze-platform (candidate) |
| longhorn | — | default | https://charts.longhorn.io | longhorn | 1.13.0 | longhorn-system | Synced | Healthy | off | 61 | fuze-platform (candidate) |
| longhorn-backup | — | default | https://github.com/FuzeOne/FuzeInfra.git | deploy/longhorn-system | main | longhorn-system | Synced | Healthy | off | 10 | fuze-platform (candidate) |
| mendys-apps | — | mendysrobotics | https://github.com/Mendys-Robotics/MendysRobotics.git | deploy/argocd/applications | main | argocd | Unknown | Healthy | true/true | 3 | mendys-robotics (candidate) |
| mendys-platform | mendys-apps | mendysrobotics | https://github.com/izzywdev/MendysRobotics.git | deploy/helm/mendys | main | mendys-prod | Unknown | Unknown | true/true | 38 | mendys-robotics (candidate) |
| mendys-sealed | mendys-apps | mendysrobotics | https://github.com/izzywdev/MendysRobotics.git | deploy/argocd/sealed | main | mendys-prod | Unknown | Unknown | false/true | 8 | mendys-robotics (candidate) |
| mendys-wp | mendys-apps | mendysrobotics | https://github.com/izzywdev/MendysRobotics.git | deploy/wordpress/overlays/prod | main | mendys-wp | Unknown | Unknown | true/true | 7 | mendys-robotics (candidate) |
| opencost | — | default | https://opencost.github.io/opencost-helm-chart | opencost | 2.5.33 | opencost | Synced | Healthy | true/true | 7 | fuze-platform (candidate) |
| opencost-node-pricing | — | default | https://github.com/FuzeOne/FuzeInfra.git | deploy/opencost-node-pricing | main | opencost | Synced | Healthy | true/true | 5 | fuze-platform (candidate) |
| sealed-secrets | — | default | https://bitnami.github.io/sealed-secrets | sealed-secrets | 2.16.0 | kube-system | Synced | Healthy | true/true | 12 | fuze-platform (candidate) |
| unleash | fuzefront-apps | fuzefront | https://github.com/FuzeOne/FuzeFront.git | deploy/helm/unleash | master | fuzefront | Synced | Healthy | true/true | 3 | fuze-products (candidate) |
| vault | — | default | https://helm.releases.hashicorp.com; https://github.com/FuzeOne/FuzeInfra.git; https://github.com/FuzeOne/FuzeInfra.git; https://github.com/FuzeOne/FuzeInfra.git | vault; deploy/vault; deploy/vault-bootstrap; deploy/vault-storage | 0.35.0; main; main; main | vault | Synced | Healthy | false/true | 31 | fuze-platform (candidate) |
| vault-transit | — | default | https://helm.releases.hashicorp.com | vault | 0.35.0 | vault | Synced | Healthy | false/true | 6 | fuze-platform (candidate) |

## AppProject inventory

Permissions are rendered as recorded live. `*` represents unrestricted rules; project resource lists are policy boundaries, not complete Kubernetes RBAC proof. Root classification requires preserving each project’s required namespaces and cluster-scoped resource access.

| AppProject | Source repos | Destinations (server/namespace) | Cluster resource allow/deny | Namespace resource allow/deny | Roles |
|---|---|---|---|---|---|
| default | * | */* | allow=[{"group":"*","kind":"*"}] deny=[] | allow=[] deny=[] | — |
| fuzeagent | https://github.com/FuzeOne/FuzeAgent.git | https://kubernetes.default.svc/fuzeagent; https://kubernetes.default.svc/argocd | allow=[{"group":"","kind":"Namespace"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |
| fuzebi | https://github.com/FuzeOne/FuzeBI.git | https://kubernetes.default.svc/fuzebi | allow=[{"group":"","kind":"Namespace"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |
| fuzecall | https://github.com/FuzeOne/FuzeCall.git | https://kubernetes.default.svc/fuzecall | allow=[{"group":"","kind":"Namespace"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |
| fuzedeploy | https://github.com/FuzeOne/FuzeDeploy.git | https://kubernetes.default.svc/fuzedeploy | allow=[{"group":"","kind":"Namespace"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |
| fuzeexecutive | https://github.com/FuzeOne/FuzeExecutive.git | https://kubernetes.default.svc/fuzeexecutive | allow=[{"group":"","kind":"Namespace"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |
| fuzefinance | https://github.com/FuzeOne/FuzeFinance.git | https://kubernetes.default.svc/fuzefinance | allow=[{"group":"","kind":"Namespace"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |
| fuzefront | https://github.com/FuzeOne/FuzeFront.git | https://kubernetes.default.svc/fuzefront; https://kubernetes.default.svc/fuzequality; https://kubernetes.default.svc/argocd | allow=[{"group":"","kind":"Namespace"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |
| fuzeinfra | https://github.com/FuzeOne/FuzeInfra.git, https://github.com/FuzeOne/FuzeInfra.git, ghcr.io/actions/actions-runner-controller-charts, https://grafana-community.github.io/helm-charts | https://kubernetes.default.svc/fuzeinfra; https://kubernetes.default.svc/argocd; https://kubernetes.default.svc/arc-runners; https://kubernetes.default.svc/arc-systems; https://kubernetes.default.svc/fuzefront; https://kubernetes.default.svc/kube-system | allow=[{"group":"*","kind":"*"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |
| fuzekeys | https://github.com/FuzeOne/FuzeKeys.git | https://kubernetes.default.svc/fuzekeys; https://kubernetes.default.svc/argocd | allow=[{"group":"*","kind":"*"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |
| fuzemarket | https://github.com/FuzeOne/FuzeMarket.git | https://kubernetes.default.svc/fuzemarket | allow=[{"group":"","kind":"Namespace"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |
| fuzemerchandize | https://github.com/FuzeOne/FuzeMerchandize.git | https://kubernetes.default.svc/fuzemerchandize | allow=[{"group":"","kind":"Namespace"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |
| fuzepicker | https://github.com/FuzeOne/FuzePicker.git | https://kubernetes.default.svc/fuzepicker; https://kubernetes.default.svc/argocd | allow=[{"group":"","kind":"Namespace"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |
| fuzeplan | https://github.com/FuzeOne/FuzePlan.git | https://kubernetes.default.svc/fuzeplan; https://kubernetes.default.svc/argocd | allow=[{"group":"","kind":"Namespace"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |
| fuzesocial | https://github.com/FuzeOne/FuzeSocial.git | https://kubernetes.default.svc/fuzesocial | allow=[{"group":"","kind":"Namespace"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |
| fuzex | https://github.com/FuzeOne/FuzeX.git | https://kubernetes.default.svc/fuzex | allow=[{"group":"","kind":"Namespace"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |
| mendysrobotics | https://github.com/Mendys-Robotics/MendysRobotics.git | https://kubernetes.default.svc/mendys-prod; https://kubernetes.default.svc/mendys-wp; https://kubernetes.default.svc/argocd | allow=[{"group":"","kind":"Namespace"}] deny=[] | allow=[{"group":"*","kind":"*"}] deny=[] | — |

## Application ownership and migration risks

| Current ownership group | Live Applications | Source ownership / destination | Migration risk |
|---|---|---|---|
| FuzeInfra platform/root candidates | `fuzeinfra-prod`, infra tools, Vault, Longhorn, Harbor, External Secrets, Opencost, ARC pools and other platform Applications | FuzeInfra has central recurring registration and Terraform application installation. The `fuzeinfra` AppProject is broad and shared. | Retire writers only after new root sync and descendant reconciliation are verified. ARC scale sets may have active jobs; do not force unrelated syncs. Root-level project rules need individual resource inventories. |
| Product App-of-Apps | FuzeAgent, FuzeFront, FuzeKeys, FuzePicker (plus products registered directly) | Product repos retain child manifests and some AppProjects. FuzeFront warns about duplicate AppProject ownership; FuzeKeys intentionally bootstraps via `default`. | Move central bootstrap ownership in lockstep with product repo manifests/docs and avoid dual project writers. Must preserve GitHub repo credentials and app-specific sources. |
| Mendys | `mendys-apps`, `mendys-platform`, `mendys-sealed`, `mendys-wp`, plus three Mendys ARC scale sets | Live objects and `Mendys-Robotics/MendysRobotics.git` source URLs are visible in Applications; no repository listing/source files accessible to current GitHub identity. | Do not reclassify or change without source-side inventory. `Unknown` health/sync is currently access-limited; root migration must not claim descendant verification from parent state. |
| Observability | Resources currently rendered under `fuzeinfra-prod`; separate `fuzeinfra-tempo-ha` remains its own Application | Draft PR #11709 proposes nested Applications, while leaving production gate closed. | Requires staged tracking transfer with parent pruning disabled and parent not rendering the resource before children adopt. No live cutover has occurred. |

## Governance findings

- There are exactly 0 current root Applications matching the desired root names. Existing top-level registrations are a flat set plus several nested App-of-Apps owners.
- 19 Applications use the unrestricted `default` AppProject, including platform controllers that need cluster-scoped resources and several product workloads. Migrate them individually; do not tighten `default` before those workloads are in scoped projects.
- Current identity evidence is incomplete for some resources: direct registrations have no owner tracking annotation, and manually bootstrapped Applications can have no GitOps parent. Existing resource status demonstrates direct Application resource ownership only where present; source registration workflow ownership must also be retired.
- ApplicationSet controller workload is present but no ApplicationSet CRD/object is installed. Recheck the CRD and objects at migration time.
- No current admission controls enforce root count, project isolation, default-project prohibition, nested Application authorizations, or root ownership. A least-privilege design must account for shared Argo controller service accounts; names and labels alone are insufficient.
- Argo server v3.4.4 supports system-level UI extensions. The current Argo server has no declarative extension asset installation mechanism. Extension authorization must use current-user Argo APIs and be tested against RBAC; read-only static extension files can still expose only responses authorized for the user.

## Non-destructive migration sequence

1. Close audit gaps: obtain Mendys source-repository visibility, inspect all source manifests/CI/Terraform/recovery scripts, confirm the Application/Project managed-resource relationship map, and record baseline UIDs/readiness/PVC/Service endpoints for affected resources. No source ownership cutover until this is complete.
2. Add Application Forest as a read-only Argo system extension, install declaratively with a pinned artifact. Validate in an isolated Argo-compatible test deployment at the live `v3.4.4` API level; then install using a separate reviewed rollout. Do not grant extension-specific backend credentials.
3. Add three bootstrap root AppProjects through the controlled bootstrap mechanism. Keep privileged root projects outside their own root Application source. Create roots with auto-prune disabled and apply only after review; roots must not delete or replace their descendants.
4. Migrate current top-level Applications/projects one ownership edge at a time. Disable all existing registration writers for the object being transferred, pause automated prune on the old owner, apply the new parent resource with the correct source/project, verify UID, source, destination, health, sync, and tracking ownership, then retire old registration. Root status alone never proves descendants are synced/healthy.
5. Migrate each default-project Application to a dedicated project while preserving exact destination/resource permissions. Only after every default consumer has moved and positive/negative authorization tests pass, restrict default project.
6. Migrate observability as separately documented in `docs/observability-nested-applications-migration.md`, preserving UIDs and PV/PVCs. Keep `fuzeinfra-tempo-ha`, `opencost`, and `opencost-node-pricing` standalone descendants under their reviewed roots; do not include those resources in observability charts.
7. Remove imperative registration mechanisms only after roots are stable, descendants are verified, and recovery from a clean cluster succeeds. Preserve non-disruptive handling of ARC pools.

## Rollback

- Before any cutover, record Application specs, finalizers, resource UIDs, tracking metadata, PVC UIDs/bindings, workload readiness and service endpoints. Stop at any unexpected missing, duplicate or changing resource.
- For an Application edge, disable sync/pruning on the new owner; restore the old parent/standalone source and project with the same resource manifests; verify the original owner tracking and UIDs before allowing old auto-sync. Never delete Applications with resource finalizers during ownership rollback.
- For AppProject changes, restore the prior AppProject spec before restoring Application project references. Retain a break-glass cluster administrator path and verify its access before applying governance enforcement.
- For observability, follow the detailed stage-specific rollback in `docs/observability-nested-applications-migration.md`; never restore pruning while both old and new owners are rendering the same resources.

## Unresolved before production migration

- Mendys source-side repo inventory is blocked because no Mendys Robotics repositories are visible to the connected GitHub identity.
- Application Forest compatibility has been verified against the live server version and official extension API documentation, but the extension is not implemented or installed yet.
- Cluster-wide object-level inventory for stale/untracked Argo annotations, cross-owner references beyond Argo status, all users/groups and remote clusters cannot be fully asserted from the current reads. No remote cluster secrets were present.
- Production migration, enforcement and root registration have not been performed. The observability draft PR remains unmerged and fails no-op safely with the root feature gate off.
