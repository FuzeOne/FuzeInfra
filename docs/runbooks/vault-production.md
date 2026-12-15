# Production Vault rollout

Vault uses three Raft members on distinct durable Longhorn nodes. Data and audit PVCs are retained when the StatefulSet is deleted or scaled.

## Demo deployment

The production Argo CD registration deploys a three-member Vault Raft cluster and a separate, single-member Transit seal provider. Both use Longhorn. The provider is temporary and has its own retained PVC. The bootstrap CronJob initializes the provider, creates a narrowly scoped renewable Transit token, initializes the Raft cluster, and enables file audit logging.

The demo stores the provider root token and unseal key in the Kubernetes Secret `vault/vault-transit-bootstrap`. The Transit token is in `vault/vault-transit-credentials`. The main Vault root token and recovery shares are in `vault/vault-demo-admin`. Access to these Secrets grants administrative or recovery access. This arrangement is for evaluation only. Limit access to namespace administrators and keep application credentials out of the demo.

The UI is at https://vault.prod.fuzefront.com/ui/ behind Cloudflare Access. Use the demo root token from the protected Kubernetes Secret for initial evaluation. The bootstrap job stores initialization output immediately. If initialization succeeds and Secret creation fails, recover the output from the initiating process if available. An initialized instance without its bootstrap Secret requires an operator to restore the corresponding credentials or recover the disposable deployment from backup.

## Production cutover

Provision the approved persistent KMS and workload identity before migrating real secrets. Configure the Vault seal for that provider and follow HashiCorp's seal migration procedure while the Transit provider and its recovery material remain available. Verify a Raft snapshot and restore procedure, three voting peers, auto-unseal after restart, audit logging, and authenticated UI access. Establish administrator authentication and rotate the demo root token and recovery material. Retire the bootstrap CronJob and Transit provider after the migration is verified. Separate recovery-share custody and restrict Kubernetes Secret access.

## Verification

Check Argo CD health, the three Vault pods on distinct durable nodes, and all Longhorn replicas. Check Vault's Raft peer list and autopilot state using an authorized token. Verify the three HTTPS targets and alert rules in Prometheus and confirm the UI requires Cloudflare Access. ESO is installed independently. Configure SecretStores and migrate workloads in a separate change.

## Listener certificate rotation

The listener certificate and key are distributed through `vault-tls`, a strict-scope SealedSecret. The public certificate in the Contabo monitoring overlay and the Secret establish trust for Prometheus, Traefik, and the Transit provider. Renew ahead of expiration. Publish a trust bundle containing the current and replacement certificates before switching the listener certificate. Reload or restart Vault one member at a time and confirm Raft health between members. Remove the old trust anchor after verifying joins, UI access, and metrics.

## Longhorn capacity

The initial rollout encountered disk pressure on fuze-core-1. A one-time
storage settings Job adjusts the seven new, detached Vault volumes to two
Longhorn replicas after checking their PVC ownership and scheduling failure.
The three Vault Raft members remain on separate nodes. Restore three replicas
per volume after disk capacity is available. Remove the settings Job, its
RBAC and its application source after the adjustment has completed.
