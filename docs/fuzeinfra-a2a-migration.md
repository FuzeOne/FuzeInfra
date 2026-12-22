# FuzeInfra nested A2A Application

`fuzeinfra-prod` remains the root Application. On Contabo it declares
`fuzeinfra-a2a`, which renders the A2A gateway and relay workloads from
`helm/fuzeinfra-a2a`. The namespace stays `fuzeinfra`; the child keeps the Helm
release name `fuzeinfra` so existing object names, selectors, labels, and
service DNS remain stable.

The child owns the gateway and relay ConfigMaps, Services, Deployments, and
Ingresses. `NetworkPolicy/fuzeinfra-edge-egress` remains with the root because
it also covers `handoff-mcp` and other internet-facing workloads. The A2A
SealedSecret remains under the existing sealed-secrets Application, which owns
the shared secret collection.

## Staged migration

1. Before merging, confirm the A2A workloads are ready and record the UIDs of
   both Deployments, Services, ConfigMaps, and Ingresses, plus pod names and
   restart counts.
2. Temporarily disable automated pruning on `fuzeinfra-prod` in both Git and the
   live Application before merging. The Git manifest keeps the setting false
   when the deployment workflow re-applies the root Application. This prevents
   the old owner from deleting A2A resources when the root chart stops rendering
   them.
3. Merge the change and let the root Application create `fuzeinfra-a2a`.
   Confirm the child renders all eight existing A2A resources and adopts them.
   Do not manually apply the child Application or force-recreate workloads.
4. Verify each object retains its UID, both Deployments stay available, the
   Services and Ingresses keep their names and endpoints, and pod restart counts
   did not increase from adoption. Confirm no resource is reported as shared
   between root and child.
5. In a follow-up change, restore root automated pruning and verify
   `fuzeinfra-a2a` and `fuzeinfra-prod` are Synced. Confirm the root no longer
   tracks the eight A2A resources and the child owns them.

## Rollback

1. Set root automated pruning to false and verify the live change.
2. Revert the Git change so the root chart renders the A2A resources again and
   no longer declares `fuzeinfra-a2a`.
3. Allow the root to adopt the existing objects. Verify the original object
   UIDs, pod availability, service endpoints, and restart counts before
   restoring pruning.
4. Restore root automated pruning only after the root is the sole owner. The
   nested Application has no resource finalizer, so retiring it does not cascade
   into workload deletion.
