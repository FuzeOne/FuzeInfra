# Production Vault rollout

Vault uses three Raft members on distinct durable Longhorn nodes. Data and audit PVCs are retained when the StatefulSet is deleted or scaled. The production registration workflow discovers Applications under `argocd/applications/`. The staged Application at `argocd/staged/vault.yaml` requires the approved KMS configuration before registration.

## Activation

1. Confirm that all three durable nodes are Ready and schedulable and Longhorn can place three healthy replicas for each claim. Confirm the approved KMS key and workload identity, the recovery-share custodians, and the approved handoff location for encrypted initialization output.
2. Configure the approved KMS seal and workload identity in the staged Application. Keep any required credentials in the approved credential store and reference them by identity or Secret. Move the Application into `argocd/applications/` and enable `prometheus.vaultScrape` in the Contabo overlay in the activation PR.
3. After the production workflow registers the Application, check the pod placements and Longhorn claims. Through an authorized Kubernetes exec or local port-forward, verify KMS access and initialize exactly one member. Use the custodians' PGP public keys for recovery shares and encrypt the initial root token to its approved recipient. Write initialization output directly to the approved handoff location.
4. Confirm auto-unseal and verify that `vault operator raft list-peers` shows three voting members and `vault operator raft autopilot state` reports a healthy cluster. Enable the file audit device at `/vault/audit/audit.log` and verify audit records reach the persistent volume. Set up the approved administrator authentication before revoking the initial root token.
5. Verify that Cloudflare Access gates `https://vault.prod.fuzefront.com/ui/` and that an authorized browser can load the UI. Check three healthy Vault targets in Prometheus and the Vault rules in its rules page. Confirm that each ESO controller, webhook, and cert controller replica is scraped. Leave secret stores and workload migrations for the separate migration change.

## Listener certificate rotation

The listener certificate is distributed through `vault-tls`, a strict-scope SealedSecret. The public certificate in the Contabo monitoring overlay and the CA material in the SealedSecret establish trust for Prometheus, Traefik, and Raft joins. Renew ahead of expiration. Publish a trust bundle containing the current and replacement certificates before switching the listener certificate. Reload or restart Vault one member at a time and confirm Raft health between members. Remove the old trust anchor after verifying Vault joins, the UI, and Prometheus scrapes against the replacement.

## Test seal and production cutover

Vault supports Transit auto-unseal using a different Vault instance as the key provider. For an isolated smoke test, generate a Transit key and a token scoped to encrypt and decrypt on that one key. Keep the provider independent of the Raft cluster it unseals. A development-mode Transit provider loses its key on exit, so use it only with disposable Raft data.

For the production deployment, configure the approved persistent KMS provider before initialization. If migrating an initialized demonstration cluster instead of starting fresh, use HashiCorp's seal migration procedure and keep the old provider and recovery material available until the migration has been verified. Take and verify a Raft snapshot before any migration.
