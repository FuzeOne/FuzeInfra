# Exposing a WebSocket / realtime service (no sticky sessions)

How a product opts a WebSocket backend into the shared edge, and why the answer to
"do we need sticky sessions behind the VRRP VIP?" is **no — and the platform
forbids adding them**.

Authority: `docs/design/realtime-messaging-and-edge-hardening.md` §4.2 and
**AC7.8** — *"No sticky-session configuration exists anywhere on the path — no
Traefik sticky service, no `sessionAffinity`, long-polling disabled. If anything
only works with affinity on, §4.2 has not actually been implemented."*
`tests/test_ws_no_sticky_sessions.py` enforces this on every chart render and on
the Traefik bootstrap config.

## The path, and where VRRP is (and is not) on it

```
browser --wss--> Cloudflare edge --> cloudflared (tunnel) --> Traefik (ClusterIP, 2 replicas + PDB)
                                                                  --> product Service --> pods
```

- **Ingress is tunnel-only** (`argocd/cluster-bootstrap/traefik-clusterip.yaml`;
  Traefik is ClusterIP, nothing binds 80/443 on a node). No client-facing hop
  traverses a VRRP address.
- **keepalived/VRRP in this repo fronts the external k3s API (`6443`) only**
  (`helm/fuzeinfra/templates/api-vip-keepalived*.yaml`,
  `docs/runbooks/api-floating-vip.md`). A VIP moving between control-plane nodes
  cannot interrupt a browser WebSocket, because no browser WebSocket rides it.
- The failover events that *do* touch a live socket are Traefik/cloudflared pod
  restarts and node drains. Traefik runs 2 replicas with a `minAvailable: 1` PDB and
  soft anti-affinity (design AC2.1-AC2.5); a socket on the pod that goes away is
  dropped, and the **client reconnects**. Cookie stickiness would not change that.

## Why stickiness is unnecessary

Stickiness exists in WebSocket stacks for one reason: the long-polling to WebSocket
upgrade handshake spans several HTTP requests that must reach the same pod. After
the upgrade a socket is pinned to one pod by its TCP connection for its whole life.
The design therefore disables long-polling (WebSocket-only transport, SSE reserved
for MCP) and the handshake becomes a single request. With a single-request upgrade,
any Traefik replica and any backend pod can serve it.

## Opt-in checklist for a product WebSocket service

1. **Plain Ingress, class `traefik`.** Host under `*.prod.fuzefront.com` (or your
   registered custom hostname, see `CUSTOM_DOMAINS.md`) pointing at your ClusterIP
   Service. Traefik proxies the `Upgrade` natively; no annotation is needed.
2. **Do NOT set** `traefik.ingress.kubernetes.io/service.sticky.cookie*`,
   `service.sticky`, an IngressRoute/`TraefikService` `sticky:` block, or
   `Service.spec.sessionAffinity: ClientIP`. The guard test fails the render.
3. **Disable long-polling / HTTP fallback** in your client and server library
   (e.g. Centrifugo: WebSocket transport only). If your protocol only works with
   affinity on, fix the protocol, not the ingress.
4. **Reconnect with jittered exponential backoff** (full jitter, capped) and resume
   from a recovery cursor/stream offset, so a pod/Traefik restart does not lose
   messages or produce a reconnect spike (design AC7.5).
5. **Keep state out of the pod**: presence, connection registry and fan-out in
   Redis (design 4.1), so any replica can serve a reconnect.
6. **Run >= 2 replicas** with a PDB and a `preStop`/termination grace period long
   enough to close sockets cleanly with a "reconnect now" frame.
7. **Authenticate at connect** (FuzeFront-issued token); an unauthenticated connect
   must be refused (design AC7.x).
8. Traefik does not apply `respondingTimeouts.idleTimeout` to an upgraded socket,
   but Cloudflare closes idle WebSockets after ~100s without traffic: send
   application-level pings well inside that window.

## Verifying (read-only)

- `-n kube-system get deploy traefik` is `2/2`; `-n kube-system get pdb`.
- Rolling-restart test per design AC7.5 / AC2.4 runs from outside the cluster; the
  `cluster-query.yml` probe is not a substitute.

## If a real affinity need ever appears

It needs a design amendment to section 4.2 and AC7.8 first (and a deliberate edit to
the guard test), not a quiet annotation. Prefer fixing the stateful dependency.
