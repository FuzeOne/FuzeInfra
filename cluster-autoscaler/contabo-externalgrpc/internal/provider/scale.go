package provider

import (
	"context"
	"crypto/rand"
	"fmt"
	"log"
	"strings"
	"text/template"

	"github.com/FuzeOne/FuzeInfra/contabo-externalgrpc/internal/contabo"
	"github.com/FuzeOne/FuzeInfra/contabo-externalgrpc/internal/protos"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

// NodeGroupIncreaseSize creates new elastic Contabo VPS nodes.
// It enforces a hard maximum node count via cfg.MaxSize as a safety cap
// against runaway autoscaler scaling.
//
// The cap is enforced against a NAME-PREFIX count (ListByNamePrefix), NOT
// ListByTag. This is deliberate and safety-critical: a live prod incident
// showed a Contabo tag-assignment race can leave a just-created instance
// permanently untagged, which made ListByTag report 0 elastic instances
// forever — the MaxSize cap never bound, and cluster-autoscaler ordered a
// new paid VPS on every backoff cycle (leaked machines, real money). Because
// every instance this provider creates is named "<NamePrefix>-<suffix>"
// regardless of whether tagging later succeeds, counting by name prefix
// instead is authoritative: it catches untagged orphans too, so a tagging
// bug can never again defeat the cap.
//
// Returns codes.InvalidArgument if Delta <= 0.
// Returns codes.OutOfRange if the name-prefix count is already >= MaxSize,
// or if satisfying Delta would push it over MaxSize.
// Propagates ListByNamePrefix or Create errors.
func (s *Server) NodeGroupIncreaseSize(ctx context.Context, req *protos.NodeGroupIncreaseSizeRequest) (*protos.NodeGroupIncreaseSizeResponse, error) {
	// Validate Delta
	if req.Delta <= 0 {
		return nil, status.Errorf(codes.InvalidArgument, "Delta must be positive, got %d", req.Delta)
	}

	// Fetch ALL instances matching the elastic name prefix — tagged AND
	// untagged — as the authoritative count for the hard cap. See the doc
	// comment above for why this replaces a ListByTag-based count.
	prefixInstances, err := s.cloud.ListByNamePrefix(ctx, s.cfg.NamePrefix)
	if err != nil {
		return nil, status.Errorf(codes.Unavailable, "NodeGroupIncreaseSize: listing elastic instances by name prefix %q: %v", s.cfg.NamePrefix, err)
	}

	// GUARD 2 (do not ratchet on an unpaid order): refuse to create while any
	// elastic order is sitting in Contabo pending_payment. That outstanding
	// order already IS the capacity CA is asking for — it just has not been
	// paid/registered yet, and its cloud-init will not run until it is. Ordering
	// another one now is exactly the ratchet that, on 2026-09-15, walked the
	// pool to MaxSize with three unpaid orders that later became three paid VPSs
	// and were then cancelled. Refuse (creating NOTHING); CA backs off and
	// retries, by which time the order clears or is released out of band. See
	// helm/fuzeinfra/values-contabo.yaml clusterAutoscaler re-enable checklist #2.
	if pending := pendingPaymentInstances(prefixInstances); len(pending) > 0 {
		names := strings.Join(instanceNames(pending), ",")
		log.Printf("cluster-autoscaler(contabo): REFUSING NodeGroupIncreaseSize — %d elastic order(s) in pending_payment (%s); the outstanding order already represents the requested capacity (Delta=%d), creating NOTHING", len(pending), names, req.Delta)
		return nil, status.Errorf(codes.Unavailable,
			"refusing to scale up: %d elastic order(s) pending_payment (%s); the unpaid order already represents the requested capacity",
			len(pending), names)
	}

	// The CAP counts only instances that still hold a slot. A cancelled
	// instance keeps running and keeps matching ListByNamePrefix until the
	// end of its paid month (Contabo has no immediate-terminate API — see
	// internal/contabo.Client.Delete), so counting it here would make the
	// pool unable to replace capacity it just released, for up to a month.
	// See liveElasticInstances in size.go for the full rationale and the
	// deliberate spend trade-off.
	//
	// This does NOT weaken the anti-runaway guard below: an instance only
	// acquires a CancelDate because we explicitly cancelled it. The untagged
	// orphan this cap exists to catch has no CancelDate and still counts.
	//
	// NOTE: usedNames below is deliberately built from the UNFILTERED list.
	// Contabo keeps a cancelled instance's display name reserved until it is
	// actually terminated and 400s on a duplicate name, so name-collision
	// avoidance must consider cancelled instances even though the cap does
	// not (see uniqueInstanceName).
	currentByPrefix := len(liveElasticInstances(prefixInstances))
	s.mu.Lock()
	reserved := s.inFlight
	s.mu.Unlock()

	// HARD CAP BY REAL COUNT (critical anti-runaway guard): refuse outright,
	// creating nothing, if the name-prefix count is already at or beyond
	// MaxSize — regardless of what ListByTag/CA's own view says. This must
	// be checked BEFORE looking at Delta at all, since the whole point is
	// that a broken tag view must never let scale-up proceed anyway.
	if currentByPrefix+reserved >= s.cfg.MaxSize {
		log.Printf("cluster-autoscaler(contabo): REFUSING NodeGroupIncreaseSize — elastic instance count by name prefix %q is %d, already >= MaxSize %d (Delta requested=%d); creating NOTHING", s.cfg.NamePrefix, currentByPrefix, s.cfg.MaxSize, req.Delta)
		return nil, status.Errorf(codes.OutOfRange,
			"would exceed MaxSize: current (name-prefix count)=%d, Delta=%d, MaxSize=%d",
			currentByPrefix, req.Delta, s.cfg.MaxSize)
	}

	requested := currentByPrefix + reserved + int(req.Delta)
	if requested > s.cfg.MaxSize {
		return nil, status.Errorf(codes.OutOfRange,
			"would exceed MaxSize: current (name-prefix count)=%d, Delta=%d, MaxSize=%d",
			currentByPrefix, req.Delta, s.cfg.MaxSize)
	}

	// Track names already known (from the full name-prefix fleet — tagged
	// AND untagged — so an orphan doesn't collide with a freshly minted
	// name) or freshly minted in this loop, so a random-suffix collision is
	// retried locally rather than sent to Contabo (which 400s on a
	// duplicate display name).
	usedNames := make(map[string]struct{}, len(prefixInstances)+int(req.Delta))
	for _, inst := range prefixInstances {
		usedNames[inst.Name] = struct{}{}
	}

	s.mu.Lock()
	s.inFlight += int(req.Delta)
	s.mu.Unlock()
	remainingReservations := int(req.Delta)
	defer func() {
		if remainingReservations > 0 {
			s.mu.Lock()
			s.inFlight -= remainingReservations
			s.mu.Unlock()
		}
	}()

	// Create Delta instances.
	for i := 0; i < int(req.Delta); i++ {
		// Build a unique instance name.
		instanceName, err := uniqueInstanceName(s.cfg.NamePrefix, usedNames)
		if err != nil {
			return nil, status.Errorf(codes.Internal, "NodeGroupIncreaseSize: generating instance name: %v", err)
		}
		usedNames[instanceName] = struct{}{}

		// Render UserData from template
		userData, err := renderUserData(s.cfg.UserDataTmpl, instanceName, s.cfg.K3SServerURL, s.cfg.K3SNodeToken)
		if err != nil {
			return nil, fmt.Errorf("NodeGroupIncreaseSize: rendering UserData for %q: %w", instanceName, err)
		}

		// EMAIL WARNING (best-effort, non-blocking): fired in a background
		// goroutine — detached from ctx (the RPC's lifetime), so a slow SMTP
		// relay can neither delay this Create call nor get cancelled the
		// instant the RPC returns — immediately before every provisioning
		// call, so an operator gets a heads-up in real time rather than
		// after the fact. A nil Notifier (NOTIFY_EMAIL_ENABLED unset) is a
		// no-op; see provider.Config.Notifier's doc comment.
		if s.cfg.Notifier != nil {
			subject := fmt.Sprintf("[contabo-ca] provisioning %s (elastic %d -> %d)", instanceName, currentByPrefix, currentByPrefix+1)
			body := fmt.Sprintf(
				"instance=%s\ncurrent_elastic_count(by name-prefix)=%d\ntarget_size=%d\ndelta_requested=%d\nreason=cluster-autoscaler requested NodeGroupIncreaseSize\n",
				instanceName, currentByPrefix, requested, req.Delta,
			)
			notifier := s.cfg.Notifier
			go notifier.Notify(subject, body)
		}

		createReq := contabo.CreateReq{
			Name:      instanceName,
			ProductID: s.cfg.ProductID,
			ImageID:   s.cfg.ImageID,
			Region:    s.cfg.Region,
			SSHKeyID:  s.cfg.SSHKeyID,
			UserData:  userData,
			Tags:      []string{s.cfg.ElasticTag},

			PrivateNetworking: s.cfg.PrivateNetworking,
			PrivateNetworkID:  s.cfg.PrivateNetworkID,
		}

		// CA's external-gRPC call has a short deadline, but Contabo's
		// create/visibility/tag sequence legitimately takes longer. Accept the
		// request and finish it with a bounded detached context; the reservation
		// above keeps scale-up idempotent while this runs.
		if externalGRPCShortDeadline(ctx) {
			remainingReservations--
			go func(name string, req contabo.CreateReq) {
				defer func() {
					s.mu.Lock()
					s.inFlight--
					s.mu.Unlock()
				}()
				provisionCtx, cancel := context.WithTimeout(context.Background(), elasticProvisionTimeout)
				defer cancel()
				if _, createErr := s.cloud.Create(provisionCtx, req); createErr != nil {
					log.Printf("cluster-autoscaler(contabo): asynchronous provisioning %q failed: %v", name, createErr)
					return
				}
				log.Printf("cluster-autoscaler(contabo): asynchronous provisioning %q finalized", name)
			}(instanceName, createReq)
			continue
		}

		_, err = s.cloud.Create(ctx, createReq)
		remainingReservations--
		s.mu.Lock()
		s.inFlight--
		s.mu.Unlock()
		if err != nil {
			return nil, status.Errorf(codes.Unavailable, "NodeGroupIncreaseSize: creating %q: %v", instanceName, err)
		}
		currentByPrefix++
	}

	return &protos.NodeGroupIncreaseSizeResponse{}, nil
}

// maxNameSuffixAttempts bounds the retry loop in uniqueInstanceName against a
// pathological run of random collisions. At 4 random bytes (32 bits) of
// suffix space, exhausting this many attempts in practice indicates a bug
// (e.g. a broken RNG) rather than bad luck.
const maxNameSuffixAttempts = 20

// uniqueInstanceName generates an instance name of the form
// "<namePrefix>-<8-hex-suffix>" that is not already present in used.
//
// The suffix is a short random value (crypto/rand, mirroring the UUID
// request-id helper in internal/contabo/client.go) rather than a sequential
// index. A sequential index collides whenever a prior create left an
// untracked or still-cancelling instance holding a name: Contabo's cancel is
// end-of-billing, so a cancelled instance keeps its display name (and thus
// blocks reuse of that name) for the remainder of the billing period, and
// Contabo's create API 400s ("There is already an instance with the same
// display name") on any collision. The prefix invariant is preserved and the
// resulting name still flows unmodified through create -> tag -> cloud-init
// --node-name -> providerID, which is all NodeGroupForNode/
// NodeGroupDeleteNodes require for correlation — nothing depends on the
// suffix being sequential or predictable, only unique.
func uniqueInstanceName(namePrefix string, used map[string]struct{}) (string, error) {
	for attempt := 0; attempt < maxNameSuffixAttempts; attempt++ {
		suffix, err := randomHexSuffix()
		if err != nil {
			return "", err
		}
		name := fmt.Sprintf("%s-%s", namePrefix, suffix)
		if _, collision := used[name]; !collision {
			return name, nil
		}
	}
	return "", fmt.Errorf("could not generate a unique instance name after %d attempts", maxNameSuffixAttempts)
}

// randomHexSuffix returns 4 crypto/rand bytes rendered as 8 lowercase hex
// characters, e.g. "a1b2c3d4".
func randomHexSuffix() (string, error) {
	b := make([]byte, 4)
	if _, err := rand.Read(b); err != nil {
		return "", fmt.Errorf("generating random name suffix: %w", err)
	}
	return fmt.Sprintf("%x", b), nil
}

// renderUserData renders cfg.UserDataTmpl with the provided nodeName and the
// k3s join parameters. If cfg.UserDataTmpl is empty, returns empty string.
// The template receives a struct with .NodeName, .K3SServerURL, and
// .K3SNodeToken fields, so a cloud-init template can reference the k3s join
// target (e.g. {{.K3SServerURL}} / {{.K3SNodeToken}}) without the operator
// hand-duplicating the literal values into the template text.
func renderUserData(templateStr, nodeName, k3sServerURL, k3sNodeToken string) (string, error) {
	if templateStr == "" {
		return "", nil
	}

	tmpl, err := template.New("userdata").Parse(templateStr)
	if err != nil {
		return "", fmt.Errorf("parsing UserDataTmpl: %w", err)
	}

	data := struct {
		NodeName     string
		K3SServerURL string
		K3SNodeToken string
	}{
		NodeName:     nodeName,
		K3SServerURL: k3sServerURL,
		K3SNodeToken: k3sNodeToken,
	}

	var buf strings.Builder
	if err := tmpl.Execute(&buf, data); err != nil {
		return "", fmt.Errorf("executing UserDataTmpl: %w", err)
	}

	return buf.String(), nil
}

// NodeGroupDeleteNodes deletes nodes from the elastic node group.
// It enforces a critical safety guard: it will NEVER delete a non-elastic instance.
// The requested nodes are validated against the elastic set via ListByTag BEFORE any deletion occurs.
//
// ProviderIDs are name-based (contabo://<node-name>), matching what NodeGroupNodes
// returns and what cloud-init sets via --kubelet-arg=provider-id at join time (see
// deploy/elastic-userdata.template). The numeric Contabo instance id needed for the
// actual Delete call is resolved by looking up the parsed name in the ListByTag
// result, which is fetched once and reused for both the membership check and the
// name->id resolution.
//
// Returns codes.InvalidArgument if any requested node is not in the elastic set
// (including a malformed ProviderID or a name that resolves to no known instance).
// Returns codes.Unavailable if ListByTag or Delete fails.
func (s *Server) NodeGroupDeleteNodes(ctx context.Context, req *protos.NodeGroupDeleteNodesRequest) (*protos.NodeGroupDeleteNodesResponse, error) {
	// Fetch current elastic instances to build the allowed-to-delete set
	// and the name->instance lookup used to resolve the numeric Contabo id.
	// The managed name prefix is authoritative; tag assignment can lag after a
	// successful create and must not make a valid worker undeletable.
	elasticInstances, err := s.cloud.ListByNamePrefix(ctx, s.cfg.NamePrefix)
	if err != nil {
		return nil, status.Errorf(codes.Unavailable, "NodeGroupDeleteNodes: listing elastic instances by name prefix: %v", err)
	}

	// Build a name -> instance map for membership checking and id resolution.
	elasticByName := make(map[string]contabo.Instance, len(elasticInstances))
	for _, inst := range elasticInstances {
		elasticByName[inst.Name] = inst
	}

	// Validate ALL requested nodes are elastic BEFORE deleting any (fail-closed guard).
	// Resolve the numeric ids up front so the delete loop below cannot fail this
	// lookup after already having deleted some nodes. insts is carried alongside
	// ids so the delete loop below can read RawCancelDate off the SAME lookup
	// this validation already did, rather than re-parsing ProviderID a second time.
	ids := make([]int64, len(req.Nodes))
	insts := make([]contabo.Instance, len(req.Nodes))
	for i, node := range req.Nodes {
		// STRICT on purpose, and asymmetric with NodeGroupForNode.
		//
		// NodeGroupForNode tolerates a bare, scheme-less identifier because
		// it is a read-only classification and because CA's synthetic fake
		// node for a never-joined instance puts the scheme in Name as well
		// as ProviderID (see elasticInstanceName in nodegroups.go). This is
		// a DESTRUCTIVE, billable path, so it stays fail-closed: an id that
		// is not in our "contabo://<name>" scheme is a malformed request,
		// not something to coerce into a delete target.
		//
		// The strictness costs nothing for the reclaim path this PR
		// unblocks: CA populates ProviderID on the synthetic fake node with
		// the scheme-qualified instance Id, so it parses cleanly here. See
		// TestNodeGroupDeleteNodes_ReclaimsUnregisteredFakeNode (reclaim
		// works) and TestDeleteNodes_MalformedProviderIDRejected (a bare
		// name is still refused).
		name, err := parseContaboNodeName(node.ProviderID)
		if err != nil {
			return nil, status.Errorf(codes.InvalidArgument, "NodeGroupDeleteNodes: parsing ProviderID %q: %v", node.ProviderID, err)
		}

		inst, ok := elasticByName[name]
		if !ok {
			return nil, status.Errorf(codes.InvalidArgument, "refusing to delete non-elastic node %s", node.ProviderID)
		}

		ids[i] = inst.ID
		insts[i] = inst
	}

	// All nodes validated as elastic; now delete them by their resolved numeric id.
	//
	// IDEMPOTENT on RawCancelDate, deliberately the raw string and not the
	// parsed CancelDate field. CA re-drives this RPC on every loop for a node
	// it still considers unregistered/unneeded, and until this instance
	// actually disappears from Contabo's list it keeps matching that
	// condition -- so without a guard this calls cancel on the SAME already-
	// cancelled instance roughly once per CA loop indefinitely (measured:
	// every ~20-35s, for two days straight, ~1 GET/sec against Contabo just
	// from the list call this loop also makes). Contabo's cancel is
	// idempotent server-side in the sense that a second cancel changes
	// nothing, but it still costs an API call and a log line every time, for
	// no operational effect -- there is nothing further to accomplish here
	// once RawCancelDate is already non-empty.
	//
	// The raw string, not CancelDate.IsZero(): that parsed field is exactly
	// what is suspected unreliable coming back from the list endpoint (see
	// logInstanceDiag's doc comment) -- gating a SKIP on the less-trusted
	// signal would risk silently never cancelling an instance that
	// genuinely needs it.
	for i, node := range req.Nodes {
		if insts[i].RawCancelDate != "" {
			log.Printf("contabo: instance %d (%s) already has cancelDate %q -- skipping redundant cancel",
				ids[i], insts[i].Name, insts[i].RawCancelDate)
			continue
		}
		// GUARD 3 (never cancel a paid, running instance). CA reaches this RPC
		// only for instances it considers unregistered/failed — utilization
		// scale-down is disabled and the reaper owns billing-aware release, so a
		// running instance here is one that was PAID for but never joined k3s.
		// Contabo has no cancellation reversal, so cancelling it destroys a VPS
		// with no refund — exactly the 2026-09-15 incident, where three
		// paid-but-never-joined instances were cancelled seconds after payment
		// cleared. Such an instance needs ENROLLMENT (ca-salvage-enroll
		// re-delivers its userData), not cancellation; if enrollment never
		// happens the reaper releases it at end-of-period. Cancelling an UNPAID
		// order (pending_payment, above) stays allowed — it is free and releases
		// the outstanding order. See helm/fuzeinfra/values-contabo.yaml
		// clusterAutoscaler re-enable checklist #3.
		if mapContaboStatusToProtoState(insts[i].Status) == protos.InstanceStatus_instanceRunning {
			log.Printf("contabo: REFUSING to cancel paid, running instance %d (%s), status=%q -- a paid never-joined instance needs enrollment (ca-salvage-enroll), not cancellation; leaving it for enrollment or the end-of-period reaper",
				ids[i], insts[i].Name, insts[i].Status)
			continue
		}
		if err := s.cloud.Delete(ctx, ids[i]); err != nil {
			return nil, status.Errorf(codes.Unavailable, "NodeGroupDeleteNodes: deleting node %s: %v", node.ProviderID, err)
		}
	}

	return &protos.NodeGroupDeleteNodesResponse{}, nil
}

// NodeGroupDecreaseTargetSize is a no-op for Contabo.
// Contabo has no reservation or target size concept; the infrastructure is stateless.
func (s *Server) NodeGroupDecreaseTargetSize(ctx context.Context, req *protos.NodeGroupDecreaseTargetSizeRequest) (*protos.NodeGroupDecreaseTargetSizeResponse, error) {
	return &protos.NodeGroupDecreaseTargetSizeResponse{}, nil
}

// parseContaboNodeName parses a ProviderID in the format "contabo://<name>" and
// returns the node name suffix. The scheme is name-based (see NodeGroupNodes in
// size.go for why), so this returns a string rather than a numeric id.
func parseContaboNodeName(providerID string) (string, error) {
	const prefix = "contabo://"
	if !strings.HasPrefix(providerID, prefix) {
		return "", fmt.Errorf("ProviderID does not start with %q", prefix)
	}

	name := providerID[len(prefix):]
	if name == "" {
		return "", fmt.Errorf("ProviderID %q has empty name suffix", providerID)
	}

	return name, nil
}
