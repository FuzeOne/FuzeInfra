# FuzeInfra nested database Application

`fuzeinfra-prod` remains the root Application. In Contabo, it manages the nested `fuzeinfra-databases` Application alongside `fuzeinfra-monitoring`. The existing namespace remains `fuzeinfra`.

```text
fuzeinfra-prod
├── fuzeinfra-monitoring
│   ├── fuzeinfra-monitoring-core
│   ├── fuzeinfra-monitoring-collectors
│   ├── fuzeinfra-monitoring-exporters
│   └── fuzeinfra-monitoring-misc
└── fuzeinfra-databases
    ├── PostgreSQL
    ├── MongoDB and Mongo Express
    ├── Redis
    ├── MariaDB
    ├── Neo4j and the dedicated FuzeSocial Neo4j instance
    ├── Elasticsearch
    ├── ChromaDB
    ├── Kafka and Kafka UI
    ├── RabbitMQ
    └── database backup and provisioning resources
```

These entries are workloads, not additional Applications. One `fuzeinfra-databases` Application renders them from `helm/fuzeinfra-databases` using the same `fuzeinfra` Helm release name, original chart metadata, values, resource names, labels, selectors, namespace, and configuration. The split includes the database CronJobs and provisioning Jobs, Neo4j ingress resources, and Chroma authorization/network policy. The shared `fuzeinfra-secrets`, shared ingress and network policies, S3 lifecycle provisioning (shared with Prometheus backups), and Prometheus volume backup remain owned by `fuzeinfra-prod`; database workloads continue to reference those shared resources in the same namespace. `fuzeinfra-tempo-ha` remains separately managed.

The database split is enabled only by `values-contabo.yaml`. Local and AWS renders keep database resources under their current root chart ownership. The database child has no cascading resource finalizer.

## Safe Contabo ownership migration

This change intentionally requires a live staged handoff. Do not rely on sync waves to prevent deletion or concurrent reconciliation.

1. Confirm the preceding child-Application finalizer removal and monitoring rename are fully reconciled. Confirm `fuzeinfra-prod` is `Synced`, record its health and the database workload/PVC UIDs, replica counts, readiness, and pod restart counts. At the time this procedure was prepared, the root Application was `Synced` but `Degraded`; the `fuzeinfra-edge-egress-probe` Job was failed with `BackoffLimitExceeded`, outside the database set. Verify the in-scope database workloads are ready as configured (Elasticsearch and RabbitMQ are intentionally scaled to zero) before continuing.
2. Temporarily set `fuzeinfra-prod.spec.syncPolicy.automated.prune=false` in the live Application. Keep self-heal enabled. Confirm the patch is live before allowing the database split revision to sync. Do not run Terraform.
3. Merge/deploy the database split. The root stops rendering the database objects but retains them because pruning is disabled, and declaratively creates `fuzeinfra-databases`. Let that child adopt and sync the existing objects. Do not manually apply the child Application.
4. Confirm `fuzeinfra-databases` is `Synced` and `Healthy`; every database object has exactly one tracking Application; all original StatefulSet, PVC, Service and pod identities remain; PVCs remain bound; database readiness and service endpoints work; and pod restart counts did not increase from adoption. Confirm root and child have no overlapping managed database resources.
5. Restore `fuzeinfra-prod.spec.syncPolicy.automated.prune=true` and verify both Applications remain `Synced` and `Healthy`. Pruning is disabled only during the handoff window.

## Rollback

If the child does not adopt cleanly, leave root pruning disabled. Revert the database split revision so the root renders the original resources again, wait for the root to adopt them, verify original UIDs/PVC bindings and database readiness, then restore root pruning. Remove or revert the nested Application only after its workloads are again owned by the root. Never delete database PVCs or manually re-create database workloads as part of rollback.

## Validation

CI lints and schema-validates the root and child charts. The render comparison for Contabo verifies that the child emits the exact original database resources, the root emits every original non-database resource plus the nested Application, and no resource identity is duplicated. Local and AWS renders are compared to their original root-chart output.
