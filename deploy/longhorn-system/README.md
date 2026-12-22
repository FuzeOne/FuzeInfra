# Longhorn S3 backup wiring (`longhorn-system`)

Off-cluster, incremental backups of **every Longhorn volume** to the Contabo
`fuzeinfra-backups` bucket. This closes the gap that Longhorn **replication**
leaves open: two-replica replication protects against *node* loss, but not against
volume corruption or an all-replicas-lost event (the 2026-09-07 incident, when
`fuzeinfra-prometheus-data` went `faulted` with zero recoverable replicas).

This is **not** the same as the logical DB dumps in `helm/fuzeinfra`
(`values-contabo.yaml` → `backups`). Those dump Postgres/Mongo/Neo4j/MariaDB
*application-consistently* via their native tools. This covers the **volume**
layer — including the stateful volumes that have no logical-dump path (Redis,
Kafka, RabbitMQ, Elasticsearch, ChromaDB) — and enables volume-granular restore
(restore-to-new-volume, DR volumes, cross-cluster migration). Keep both.

## Why these objects are owned by a separate Argo app

`longhorn-system` is **not** an allowed destination of the `fuzeinfra`
AppProject (`argocd/projects/fuzeinfra.yaml`), so neither `fuzeinfra-prod` (the
umbrella chart) nor `fuzeinfra-sealed-secrets` can own anything here — routing a
`longhorn-system` object through either would fail the whole app with
`InvalidSpecError` and freeze prod. They are synced instead by
`argocd/applications/longhorn-backup.yaml`, which runs under `project: default`
(like the Longhorn controller app itself).

For the same reason the credential SealedSecret lives **here**, not under
`deploy/sealed-secrets/` (which the `fuzeinfra`-project sealed-secrets app globs
into the `fuzeinfra` namespace).

## "Why AWS_*? we use Contabo"

S3 is a protocol, not a provider. Longhorn — like the `aws` CLI and every S3 SDK
— hardcodes the credential field names `AWS_ACCESS_KEY_ID` /
`AWS_SECRET_ACCESS_KEY` / `AWS_ENDPOINTS`. `AWS_ENDPOINTS` pointed at
`eu2.contabostorage.com` is exactly what sends the traffic to **Contabo** and
never to Amazon (no Amazon account, no AWS bill). Same Contabo bucket and the
same account key pair the DB dumps already use — only the key *names* differ
because Longhorn insists on these. See the `.template` for the sealing steps.

## Files

| File | What |
|------|------|
| `longhorn-s3-credentials.yaml.template` | Sealing instructions (no secret). The real `longhorn-s3-credentials.yaml` is produced offline and committed next to it. |
| `recurringjob-hourly-incremental.yaml` | The only recurring volume backup job: incremental backups every four hours, retained in Contabo S3 for 14 days (84 backups). |
| `recurringjob-snapshot-cleanup.yaml` | Hourly cleanup only; it creates no snapshots and retains one newest local backup anchor per volume. |
| `observability-replica-settings.yaml` | GitOps reconciler keeping every current and future Longhorn volume at two replicas, allowing two internal snapshots for backup headroom, cleaning recurring backup snapshots, and enabling cleanup of Longhorn-confirmed orphan replica data. |
| `longhorn-node-prerequisites.yaml` | GitOps-managed Longhorn prerequisite installer for Elastic nodes only, enabling volume mounts there without placing replica disks on billing-reaped nodes. |

There is no recurring snapshot-creation job. Longhorn must create an internal
snapshot to make each point-in-time backup; it cannot operate with a literal
zero-snapshot ceiling. The reconciler sets the ceiling to two and enables
Longhorn's recurring-backup snapshot cleanup. A separate hourly cleanup job
retains one local backup anchor per volume and prunes older local snapshots.
Backups are incremental and stored in Contabo S3, with 14 days of recovery
points every four hours. Longhorn caps recurring-job retention at 100; 84
backups cover the requested 14-day window.
The Prometheus chart's former TSDB snapshot upload CronJob remains disabled in
the Contabo overlay.

The backup **target** itself is set in `argocd/applications/longhorn.yaml`
(`defaultBackupStore`), not here, because that is a Longhorn-chart value.

## Delivery (GitOps)

The sealed S3 credential and backup target are declared in Git. On merge,
`deploy-prod.yml` registers both Argo Applications and syncs the Longhorn
controller before the backup application. Argo prunes recurring jobs removed
from this directory. No kubectl apply or manual host package installation is
part of this flow.

That Argo sync runs the prerequisite installer on nodes labelled
`fuzeinfra.io/pool=elastic`. The selector excludes both CI runners. Elastic nodes
can mount Longhorn volumes, while their lack of replica disks keeps volume data
on durable nodes that are not subject to billing cleanup.

## Verify

```bash
# Target reachable (AVAILABLE must be true):
kubectl -n longhorn-system get backuptarget default
# RecurringJob present:
kubectl -n longhorn-system get recurringjob ari-hourly-incremental
# Watch for the next scheduled off-cluster backup:
kubectl -n longhorn-system get backups
```

Also confirm from the public read path (job log) with `cluster-query.yml`:
`-n longhorn-system get backuptarget default -o wide`.

## Rollback

Revert the relevant manifests in Git and let Argo CD sync the change. Existing
backups in the bucket are retained; volumes keep serving from their replicas.
