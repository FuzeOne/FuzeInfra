package reaper

import (
	"context"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/FuzeOne/FuzeInfra/contabo-externalgrpc/internal/contabo"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	k8sfake "k8s.io/client-go/kubernetes/fake"
)

const (
	testReleaseWindow = 24 * time.Hour
	testRenewalDay    = 15 // Contabo bills the whole elastic fleet on the 15th of every month.
)

// --- Pure decision-function tests (no clock, no I/O) -----------------------

func TestDecide_UnknownCreatedDateAlwaysKeeps(t *testing.T) {
	now := time.Date(2026, 7, 22, 12, 0, 0, 0, time.UTC)
	d, reason := Decide(time.Time{}, time.Time{}, now, testReleaseWindow, testRenewalDay, true /* idle */)
	if d != DecisionKeep {
		t.Fatalf("Decide() = %v, want DecisionKeep for a zero/unknown CreatedDate", d)
	}
	if reason == "" {
		t.Fatal("expected a non-empty reason")
	}
}

func TestDecide_WellBeforeRenewalKeepsRegardlessOfIdle(t *testing.T) {
	// now is 13 days before the next calendar renewal (the 15th) — nowhere
	// near the 24h release window. Must keep even if idle.
	created := time.Date(2026, 6, 1, 0, 0, 0, 0, time.UTC)
	now := time.Date(2026, 6, 2, 0, 0, 0, 0, time.UTC)
	d, _ := Decide(created, time.Time{}, now, testReleaseWindow, testRenewalDay, true)
	if d != DecisionKeep {
		t.Fatalf("Decide() = %v, want DecisionKeep well before the release window opens", d)
	}
}

func TestDecide_InWindowButBusyKeeps(t *testing.T) {
	created := time.Date(2026, 6, 1, 0, 0, 0, 0, time.UTC)
	renewal := time.Date(2026, 6, 15, 0, 0, 0, 0, time.UTC)
	now := renewal.Add(-1 * time.Hour) // 1h before renewal, inside the 24h window
	d, reason := Decide(created, time.Time{}, now, testReleaseWindow, testRenewalDay, false /* idle */)
	if d != DecisionKeep {
		t.Fatalf("Decide() = %v, want DecisionKeep for a busy node inside the release window", d)
	}
	if reason != "busy near renewal, will renew" {
		t.Fatalf("reason = %q, want the busy-near-renewal message", reason)
	}
}

func TestDecide_InWindowAndIdleReleases(t *testing.T) {
	created := time.Date(2026, 6, 1, 0, 0, 0, 0, time.UTC)
	renewal := time.Date(2026, 6, 15, 0, 0, 0, 0, time.UTC)
	now := renewal.Add(-1 * time.Hour)
	d, _ := Decide(created, time.Time{}, now, testReleaseWindow, testRenewalDay, true)
	if d != DecisionRelease {
		t.Fatalf("Decide() = %v, want DecisionRelease for an idle node inside the release window", d)
	}
}

func TestDecide_ExactlyAtWindowBoundaryReleases(t *testing.T) {
	// now == renewal - releaseWindow is the inclusive boundary (the window
	// "opens" at exactly this instant).
	created := time.Date(2026, 6, 1, 0, 0, 0, 0, time.UTC)
	renewal := time.Date(2026, 6, 15, 0, 0, 0, 0, time.UTC)
	now := renewal.Add(-testReleaseWindow)
	d, _ := Decide(created, time.Time{}, now, testReleaseWindow, testRenewalDay, true)
	if d != DecisionRelease {
		t.Fatalf("Decide() = %v, want DecisionRelease exactly at the window boundary", d)
	}
}

func TestDecide_JustBeforeWindowBoundaryKeeps(t *testing.T) {
	created := time.Date(2026, 6, 1, 0, 0, 0, 0, time.UTC)
	renewal := time.Date(2026, 6, 15, 0, 0, 0, 0, time.UTC)
	now := renewal.Add(-testReleaseWindow).Add(-time.Second)
	d, _ := Decide(created, time.Time{}, now, testReleaseWindow, testRenewalDay, true)
	if d != DecisionKeep {
		t.Fatalf("Decide() = %v, want DecisionKeep one second before the window opens", d)
	}
}

func TestDecide_JustPastRenewalDayRollsToNextMonthAndKeeps(t *testing.T) {
	// Once now is at/past this month's renewal instant, that cycle's charge
	// has already landed (or is about to) — cancelling now would just get
	// scheduled against the NEW billing period (~30 days out), paying for an
	// unnecessary extra month for no benefit. So the projection must roll
	// forward to next month's renewal and Keep, not force a release.
	created := time.Date(2026, 6, 1, 0, 0, 0, 0, time.UTC)
	now := time.Date(2026, 6, 15, 2, 0, 0, 0, time.UTC) // 2h past this month's renewal instant
	d, reason := Decide(created, time.Time{}, now, testReleaseWindow, testRenewalDay, true /* idle */)
	if d != DecisionKeep {
		t.Fatalf("Decide() = %v, want DecisionKeep just past the renewal instant (rolled to next month)", d)
	}
	if !strings.Contains(reason, "2026-07-15T00:00:00Z") {
		t.Fatalf("reason = %q, want it to project renewal onto 2026-07-15 (next month), not the just-passed 2026-06-15", reason)
	}
}

func TestDecide_CreatedJustAfterRenewalDayProjectsNextMonth(t *testing.T) {
	// An instance created just after the 15th has NOT just renewed under the
	// old createdDate+30d model's assumption — under the real calendar-
	// aligned model its first renewal is next month's 15th, ~29 days out,
	// not ~15 days as a naive "nearest 15th" calculation might produce.
	created := time.Date(2026, 6, 16, 0, 0, 0, 0, time.UTC)
	now := created // reaper's very first pass right after creation
	d, reason := Decide(created, time.Time{}, now, testReleaseWindow, testRenewalDay, true /* idle */)
	if d != DecisionKeep {
		t.Fatalf("Decide() = %v, want DecisionKeep — renewal is ~29 days out, not within the 24h window", d)
	}
	if !strings.Contains(reason, "2026-07-15T00:00:00Z") {
		t.Fatalf("reason = %q, want the projected renewal to be 2026-07-15 (~30 days out, next month), not ~15 days out", reason)
	}
}

func TestDecide_CreatedJustBeforeRenewalDayIsImminentAndReleases(t *testing.T) {
	// An instance created just before the 15th is about to hit its very
	// first calendar renewal within a day — the old createdDate+30d model
	// would have projected a renewal a full month out and never released
	// this idle instance in time, paying for an unnecessary extra month.
	created := time.Date(2026, 6, 14, 0, 0, 0, 0, time.UTC)
	now := time.Date(2026, 6, 14, 12, 0, 0, 0, time.UTC) // 12h before renewal, inside the 24h window
	d, reason := Decide(created, time.Time{}, now, testReleaseWindow, testRenewalDay, true /* idle */)
	if d != DecisionRelease {
		t.Fatalf("Decide() = %v, want DecisionRelease — renewal is imminent (tomorrow), inside the release window", d)
	}
	if !strings.Contains(reason, "2026-06-15T00:00:00Z") {
		t.Fatalf("reason = %q, want the projected renewal to be the imminent 2026-06-15, not ~30 days out", reason)
	}
}

func TestDecide_ExactlyOnRenewalDayRollsToNextMonth(t *testing.T) {
	// now landing exactly on the renewal instant (00:00:00 on the 15th)
	// means this cycle's renewal has just happened — the projection must
	// roll to next month's 15th rather than treating "now" itself as still
	// within the current cycle's window.
	created := time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)
	now := time.Date(2026, 6, 15, 0, 0, 0, 0, time.UTC)
	d, reason := Decide(created, time.Time{}, now, testReleaseWindow, testRenewalDay, true /* idle */)
	if d != DecisionKeep {
		t.Fatalf("Decide() = %v, want DecisionKeep exactly on the renewal boundary (rolled to next month)", d)
	}
	if !strings.Contains(reason, "2026-07-15T00:00:00Z") {
		t.Fatalf("reason = %q, want it to project renewal onto 2026-07-15, not treat 2026-06-15 itself as in-window", reason)
	}
}

// --- cancelDate-aware decision tests ---------------------------------------

// TestDecide_CancelDateSetAlwaysKeeps_EvenInWindowAndIdle verifies the core
// cancelDate rule: once Contabo has scheduled a real cancellation, Decide
// must return DecisionKeep — and must NOT fall through to the renewal/idle
// logic at all — even when createdDate/now/idle would otherwise scream
// DecisionRelease. Re-releasing (re-cancelling) an already-cancelled
// instance is exactly what must never happen.
func TestDecide_CancelDateSetAlwaysKeeps_EvenInWindowAndIdle(t *testing.T) {
	created := time.Date(2026, 6, 1, 0, 0, 0, 0, time.UTC)
	renewal := time.Date(2026, 6, 15, 0, 0, 0, 0, time.UTC)
	now := renewal.Add(-1 * time.Hour) // in-window
	cancelDate := time.Date(2026, 7, 1, 0, 0, 0, 0, time.UTC)

	d, reason := Decide(created, cancelDate, now, testReleaseWindow, testRenewalDay, true /* idle */)
	if d != DecisionKeep {
		t.Fatalf("Decide() = %v, want DecisionKeep for an already-cancelled instance", d)
	}
	if reason == "" {
		t.Fatal("expected a non-empty reason")
	}
}

// TestDecide_CancelDateInPastStillKeeps verifies the rule holds even once
// cancelDate itself has already passed (e.g. the reaper's view is stale, or
// Contabo hasn't yet removed the instance from listings) — the reaper must
// still never act on it; Contabo, not the reaper, owns what happens next.
func TestDecide_CancelDateInPastStillKeeps(t *testing.T) {
	created := time.Date(2026, 5, 1, 0, 0, 0, 0, time.UTC)
	cancelDate := time.Date(2026, 6, 1, 0, 0, 0, 0, time.UTC)
	now := time.Date(2026, 7, 22, 0, 0, 0, 0, time.UTC) // well after cancelDate

	d, _ := Decide(created, cancelDate, now, testReleaseWindow, testRenewalDay, true)
	if d != DecisionKeep {
		t.Fatalf("Decide() = %v, want DecisionKeep for an instance whose cancelDate has already passed", d)
	}
}

// --- Pod classification helpers ---------------------------------------

func daemonSetPod(name string) corev1.Pod {
	return corev1.Pod{
		ObjectMeta: metav1.ObjectMeta{
			Name:      name,
			Namespace: "kube-system",
			OwnerReferences: []metav1.OwnerReference{
				{Kind: "DaemonSet", Name: "some-ds"},
			},
		},
		Spec: corev1.PodSpec{NodeName: "node-under-test"},
	}
}

func mirrorPod(name string) corev1.Pod {
	return corev1.Pod{
		ObjectMeta: metav1.ObjectMeta{
			Name:        name,
			Namespace:   "kube-system",
			Annotations: map[string]string{mirrorPodAnnotation: "hash"},
		},
		Spec: corev1.PodSpec{NodeName: "node-under-test"},
	}
}

func overprovisioningPod(name string) corev1.Pod {
	return corev1.Pod{
		ObjectMeta: metav1.ObjectMeta{Name: name, Namespace: "fuzeinfra"},
		Spec: corev1.PodSpec{
			NodeName:          "node-under-test",
			PriorityClassName: overprovisioningPriorityClass,
		},
	}
}

func workloadPod(name string) corev1.Pod {
	return corev1.Pod{
		ObjectMeta: metav1.ObjectMeta{
			Name:      name,
			Namespace: "default",
			OwnerReferences: []metav1.OwnerReference{
				{Kind: "ReplicaSet", Name: "some-deploy-abc123"},
			},
		},
		Spec: corev1.PodSpec{NodeName: "node-under-test"},
	}
}

func TestIsIdleIgnorable(t *testing.T) {
	cases := []struct {
		name string
		pod  corev1.Pod
		want bool
	}{
		{"daemonset", daemonSetPod("ds-1"), true},
		{"mirror", mirrorPod("mirror-1"), true},
		{"overprovisioning", overprovisioningPod("balloon-1"), true},
		{"real workload", workloadPod("app-1"), false},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if got := isIdleIgnorable(tc.pod); got != tc.want {
				t.Errorf("isIdleIgnorable(%s) = %v, want %v", tc.name, got, tc.want)
			}
		})
	}
}

// --- Ready node with a fake clientset ------------------------------------

func readyElasticNode(name string) *corev1.Node {
	return &corev1.Node{
		ObjectMeta: metav1.ObjectMeta{
			Name:   name,
			Labels: map[string]string{elasticPoolLabel: elasticPoolValue},
		},
		Status: corev1.NodeStatus{
			Conditions: []corev1.NodeCondition{
				{Type: corev1.NodeReady, Status: corev1.ConditionTrue},
			},
		},
	}
}

// fakeContabo is a minimal contabo.Client stub for exercising Reaper.Run
// without touching the real HTTP client or the k8s API.
type fakeContabo struct {
	instances []contabo.Instance
	listErr   error
	deleteErr error
	deleted   []int64
}

func (f *fakeContabo) ListByTag(_ context.Context, _ string) ([]contabo.Instance, error) {
	return f.instances, f.listErr
}

func (f *fakeContabo) ListByNamePrefix(_ context.Context, _ string) ([]contabo.Instance, error) {
	return f.instances, f.listErr
}

func (f *fakeContabo) Create(_ context.Context, _ contabo.CreateReq) (contabo.Instance, error) {
	return contabo.Instance{}, errors.New("fakeContabo.Create not implemented")
}

func (f *fakeContabo) Delete(_ context.Context, id int64) error {
	if f.deleteErr != nil {
		return f.deleteErr
	}
	f.deleted = append(f.deleted, id)
	return nil
}

func TestRun_IdleNodeInWindowIsReleased(t *testing.T) {
	created := time.Date(2026, 6, 1, 0, 0, 0, 0, time.UTC)
	renewal := time.Date(2026, 6, 15, 0, 0, 0, 0, time.UTC)
	now := renewal.Add(-1 * time.Hour)

	inst := contabo.Instance{ID: 42, Name: "fuzeinfra-elastic-0", Status: "running", CreatedDate: created}
	node := readyElasticNode("fuzeinfra-elastic-0")
	ds := daemonSetPod("kube-proxy-abc")

	fc := &fakeContabo{instances: []contabo.Instance{inst}}
	k8s := k8sfake.NewSimpleClientset(node, &ds)

	r := &Reaper{
		Contabo: fc,
		K8s:     k8s,
		Cfg:     Config{ReleaseWindow: testReleaseWindow, RenewalDay: testRenewalDay, ElasticTag: "fuzeinfra-elastic", EvictionTimeout: 5 * time.Second},
		Now:     func() time.Time { return now },
	}

	summary, err := r.Run(context.Background())
	if err != nil {
		t.Fatalf("Run returned error: %v", err)
	}
	if summary.Released != 1 || summary.Kept != 0 || summary.Errors != 0 {
		t.Fatalf("summary = %+v, want Released=1 Kept=0 Errors=0", summary)
	}
	if len(fc.deleted) != 1 || fc.deleted[0] != 42 {
		t.Fatalf("expected Contabo.Delete(42) to have been called, deleted=%v", fc.deleted)
	}

	gotNode, err := k8s.CoreV1().Nodes().Get(context.Background(), "fuzeinfra-elastic-0", metav1.GetOptions{})
	if err != nil {
		t.Fatalf("get node: %v", err)
	}
	if !gotNode.Spec.Unschedulable {
		t.Fatal("expected the node to have been cordoned (Spec.Unschedulable=true)")
	}
}

func TestRun_BusyNodeInWindowIsKeptAndNotDeleted(t *testing.T) {
	created := time.Date(2026, 6, 1, 0, 0, 0, 0, time.UTC)
	renewal := time.Date(2026, 6, 15, 0, 0, 0, 0, time.UTC)
	now := renewal.Add(-1 * time.Hour)

	inst := contabo.Instance{ID: 43, Name: "fuzeinfra-elastic-1", Status: "running", CreatedDate: created}
	node := readyElasticNode("fuzeinfra-elastic-1")
	app := workloadPod("app-1")

	fc := &fakeContabo{instances: []contabo.Instance{inst}}
	k8s := k8sfake.NewSimpleClientset(node, &app)

	r := &Reaper{
		Contabo: fc,
		K8s:     k8s,
		Cfg:     Config{ReleaseWindow: testReleaseWindow, RenewalDay: testRenewalDay, ElasticTag: "fuzeinfra-elastic", EvictionTimeout: 5 * time.Second},
		Now:     func() time.Time { return now },
	}

	summary, err := r.Run(context.Background())
	if err != nil {
		t.Fatalf("Run returned error: %v", err)
	}
	if summary.Released != 0 || summary.Kept != 1 {
		t.Fatalf("summary = %+v, want Released=0 Kept=1", summary)
	}
	if len(fc.deleted) != 0 {
		t.Fatalf("expected NO Contabo.Delete calls for a busy node, deleted=%v", fc.deleted)
	}

	gotNode, err := k8s.CoreV1().Nodes().Get(context.Background(), "fuzeinfra-elastic-1", metav1.GetOptions{})
	if err != nil {
		t.Fatalf("get node: %v", err)
	}
	if gotNode.Spec.Unschedulable {
		t.Fatal("expected the busy node NOT to be cordoned")
	}
}

func TestRun_OutsideWindowIsKeptWithoutTouchingNodes(t *testing.T) {
	created := time.Date(2026, 7, 1, 0, 0, 0, 0, time.UTC) // renewal ~30d out
	now := created.Add(24 * time.Hour)

	inst := contabo.Instance{ID: 44, Name: "fuzeinfra-elastic-2", CreatedDate: created}
	fc := &fakeContabo{instances: []contabo.Instance{inst}}
	// No matching k8s Node registered at all — if decideByRenewal correctly
	// short-circuits before any node lookup, Run must still succeed (a Get
	// against a nonexistent node would otherwise surface as a NotFound
	// skip, which is a different code path than intended here).
	k8s := k8sfake.NewSimpleClientset()

	r := &Reaper{
		Contabo: fc,
		K8s:     k8s,
		Cfg:     Config{ReleaseWindow: testReleaseWindow, RenewalDay: testRenewalDay, ElasticTag: "fuzeinfra-elastic"},
		Now:     func() time.Time { return now },
	}

	summary, err := r.Run(context.Background())
	if err != nil {
		t.Fatalf("Run returned error: %v", err)
	}
	if summary.Released != 0 || summary.Kept != 1 {
		t.Fatalf("summary = %+v, want Released=0 Kept=1", summary)
	}
	if len(fc.deleted) != 0 {
		t.Fatalf("expected no deletes, got %v", fc.deleted)
	}
}

func TestRun_NoMatchingNodeIsKeptNotCanceled(t *testing.T) {
	created := time.Date(2026, 6, 1, 0, 0, 0, 0, time.UTC)
	renewal := time.Date(2026, 6, 15, 0, 0, 0, 0, time.UTC)
	now := renewal.Add(-1 * time.Hour)

	// Instance is within the release window, but never joined the cluster —
	// no Node named fuzeinfra-elastic-3 exists.
	inst := contabo.Instance{ID: 45, Name: "fuzeinfra-elastic-3", CreatedDate: created}
	fc := &fakeContabo{instances: []contabo.Instance{inst}}
	k8s := k8sfake.NewSimpleClientset()

	r := &Reaper{
		Contabo: fc,
		K8s:     k8s,
		Cfg:     Config{ReleaseWindow: testReleaseWindow, RenewalDay: testRenewalDay, ElasticTag: "fuzeinfra-elastic"},
		Now:     func() time.Time { return now },
	}

	summary, err := r.Run(context.Background())
	if err != nil {
		t.Fatalf("Run returned error: %v", err)
	}
	if summary.Released != 0 || summary.Kept != 1 {
		t.Fatalf("summary = %+v, want Released=0 Kept=1 for a never-joined instance", summary)
	}
	if len(fc.deleted) != 0 {
		t.Fatalf("expected instance 45 to NEVER be canceled without a matching node, deleted=%v", fc.deleted)
	}
}

func TestRun_NotReadyNodeIsKeptNotCanceled(t *testing.T) {
	created := time.Date(2026, 6, 1, 0, 0, 0, 0, time.UTC)
	renewal := time.Date(2026, 6, 15, 0, 0, 0, 0, time.UTC)
	now := renewal.Add(-1 * time.Hour)

	inst := contabo.Instance{ID: 46, Name: "fuzeinfra-elastic-4", CreatedDate: created}
	node := &corev1.Node{
		ObjectMeta: metav1.ObjectMeta{Name: "fuzeinfra-elastic-4", Labels: map[string]string{elasticPoolLabel: elasticPoolValue}},
		Status: corev1.NodeStatus{
			Conditions: []corev1.NodeCondition{{Type: corev1.NodeReady, Status: corev1.ConditionFalse}},
		},
	}

	fc := &fakeContabo{instances: []contabo.Instance{inst}}
	k8s := k8sfake.NewSimpleClientset(node)

	r := &Reaper{
		Contabo: fc,
		K8s:     k8s,
		Cfg:     Config{ReleaseWindow: testReleaseWindow, RenewalDay: testRenewalDay, ElasticTag: "fuzeinfra-elastic"},
		Now:     func() time.Time { return now },
	}

	summary, err := r.Run(context.Background())
	if err != nil {
		t.Fatalf("Run returned error: %v", err)
	}
	if summary.Released != 0 || summary.Kept != 1 {
		t.Fatalf("summary = %+v, want Released=0 Kept=1 for a NotReady node", summary)
	}
	if len(fc.deleted) != 0 {
		t.Fatalf("expected instance 46 to NEVER be canceled while its node is NotReady, deleted=%v", fc.deleted)
	}
}

func TestRun_UnknownCreatedDateIsKeptNotCanceled(t *testing.T) {
	// Even if the matching node exists, is Ready, and is idle, an instance
	// whose createdDate never parsed must never be reaped — the reaper has
	// no billing anchor to reason about.
	now := time.Date(2026, 7, 22, 0, 0, 0, 0, time.UTC)

	inst := contabo.Instance{ID: 47, Name: "fuzeinfra-elastic-5"} // CreatedDate zero value
	node := readyElasticNode("fuzeinfra-elastic-5")

	fc := &fakeContabo{instances: []contabo.Instance{inst}}
	k8s := k8sfake.NewSimpleClientset(node)

	r := &Reaper{
		Contabo: fc,
		K8s:     k8s,
		Cfg:     Config{ReleaseWindow: testReleaseWindow, RenewalDay: testRenewalDay, ElasticTag: "fuzeinfra-elastic"},
		Now:     func() time.Time { return now },
	}

	summary, err := r.Run(context.Background())
	if err != nil {
		t.Fatalf("Run returned error: %v", err)
	}
	if summary.Released != 0 || summary.Kept != 1 {
		t.Fatalf("summary = %+v, want Released=0 Kept=1 for an unparsable createdDate", summary)
	}
	if len(fc.deleted) != 0 {
		t.Fatalf("expected instance 47 to NEVER be canceled with a zero CreatedDate, deleted=%v", fc.deleted)
	}
}

// --- SweepOrphans tests -------------------------------------------------------

func notReadyElasticNode(name string) *corev1.Node {
	return &corev1.Node{
		ObjectMeta: metav1.ObjectMeta{
			Name:   name,
			Labels: map[string]string{elasticPoolLabel: elasticPoolValue},
		},
		Status: corev1.NodeStatus{
			Conditions: []corev1.NodeCondition{
				{Type: corev1.NodeReady, Status: corev1.ConditionFalse},
			},
		},
	}
}

// TestSweepOrphans_ZombieNodeDeletedWhenContaboInstanceGone is the core case:
// a NotReady elastic node with no matching Contabo instance must be deleted.
// This is exactly what happened when billing-period-expired VPS nodes left
// k8s Node objects behind with no cleanup mechanism.
func TestSweepOrphans_ZombieNodeDeletedWhenContaboInstanceGone(t *testing.T) {
	node := notReadyElasticNode("fuzeinfra-elastic-79c10ab3")
	fc := &fakeContabo{instances: []contabo.Instance{}} // Contabo has no elastic instances
	k8s := k8sfake.NewSimpleClientset(node)

	r := &Reaper{
		Contabo: fc,
		K8s:     k8s,
		Cfg:     DefaultConfig(),
		Now:     time.Now,
	}

	summary, err := r.SweepOrphans(context.Background())
	if err != nil {
		t.Fatalf("SweepOrphans returned error: %v", err)
	}
	if summary.Deleted != 1 || summary.Kept != 0 || summary.Errors != 0 {
		t.Fatalf("summary = %+v, want Deleted=1 Kept=0 Errors=0", summary)
	}
	_, getErr := k8s.CoreV1().Nodes().Get(context.Background(), "fuzeinfra-elastic-79c10ab3", metav1.GetOptions{})
	if getErr == nil {
		t.Fatal("expected the zombie Node to have been deleted, but it still exists")
	}
}

// TestSweepOrphans_ReadyNodeIsNeverDeleted verifies the safety rail: a Ready
// elastic node must never be deleted by the orphan sweep, even if there is
// no matching Contabo instance in the listing (e.g. a brief API glitch).
func TestSweepOrphans_ReadyNodeIsNeverDeleted(t *testing.T) {
	node := readyElasticNode("fuzeinfra-elastic-abc")
	fc := &fakeContabo{instances: []contabo.Instance{}} // no Contabo instances
	k8s := k8sfake.NewSimpleClientset(node)

	r := &Reaper{Contabo: fc, K8s: k8s, Cfg: DefaultConfig(), Now: time.Now}

	summary, err := r.SweepOrphans(context.Background())
	if err != nil {
		t.Fatalf("SweepOrphans returned error: %v", err)
	}
	if summary.Deleted != 0 || summary.Kept != 1 {
		t.Fatalf("summary = %+v, want Deleted=0 Kept=1 for a Ready node", summary)
	}
	if _, getErr := k8s.CoreV1().Nodes().Get(context.Background(), "fuzeinfra-elastic-abc", metav1.GetOptions{}); getErr != nil {
		t.Fatalf("Ready node must NOT be deleted, but Get returned: %v", getErr)
	}
}

// TestSweepOrphans_NotReadyNodeWithLiveContaboInstanceIsKept verifies that a
// NotReady node whose Contabo VPS still exists is not deleted — it may be
// rebooting, mid-join, or merely flapping. Deletion must only happen when
// Contabo confirms the instance is completely gone.
func TestSweepOrphans_NotReadyNodeWithLiveContaboInstanceIsKept(t *testing.T) {
	node := notReadyElasticNode("fuzeinfra-elastic-918c8556")
	inst := contabo.Instance{ID: 999, Name: "fuzeinfra-elastic-918c8556", Status: "running"}
	fc := &fakeContabo{instances: []contabo.Instance{inst}}
	k8s := k8sfake.NewSimpleClientset(node)

	r := &Reaper{Contabo: fc, K8s: k8s, Cfg: DefaultConfig(), Now: time.Now}

	summary, err := r.SweepOrphans(context.Background())
	if err != nil {
		t.Fatalf("SweepOrphans returned error: %v", err)
	}
	if summary.Deleted != 0 || summary.Kept != 1 {
		t.Fatalf("summary = %+v, want Deleted=0 Kept=1 when Contabo instance still exists", summary)
	}
	if _, getErr := k8s.CoreV1().Nodes().Get(context.Background(), "fuzeinfra-elastic-918c8556", metav1.GetOptions{}); getErr != nil {
		t.Fatalf("node with live Contabo instance must NOT be deleted, but Get returned: %v", getErr)
	}
}

// TestSweepOrphans_LabelDriftedNodeStillDeletedByNamePrefix verifies the sweep
// is robust to pool-label drift: a dead elastic node whose fuzeinfra.io/pool
// label was changed away from "elastic" (observed 2026-08: relabelled to "ci")
// is still identified as elastic by its "<ElasticTag>-" name prefix and, being
// NotReady with no matching Contabo instance, is deleted. A label-only sweep
// stranded exactly these nodes forever.
func TestSweepOrphans_LabelDriftedNodeStillDeletedByNamePrefix(t *testing.T) {
	drifted := &corev1.Node{
		ObjectMeta: metav1.ObjectMeta{
			Name:   "fuzeinfra-elastic-79c10ab3",
			Labels: map[string]string{elasticPoolLabel: "ci"}, // drifted away from "elastic"
		},
		Status: corev1.NodeStatus{
			Conditions: []corev1.NodeCondition{
				{Type: corev1.NodeReady, Status: corev1.ConditionFalse},
			},
		},
	}
	fc := &fakeContabo{instances: []contabo.Instance{}} // VPS gone from Contabo
	k8s := k8sfake.NewSimpleClientset(drifted)

	r := &Reaper{Contabo: fc, K8s: k8s, Cfg: DefaultConfig(), Now: time.Now}

	summary, err := r.SweepOrphans(context.Background())
	if err != nil {
		t.Fatalf("SweepOrphans returned error: %v", err)
	}
	if summary.Deleted != 1 || summary.Kept != 0 || summary.Errors != 0 {
		t.Fatalf("summary = %+v, want Deleted=1 Kept=0 Errors=0 (name-prefix match despite label drift)", summary)
	}
	if _, getErr := k8s.CoreV1().Nodes().Get(context.Background(), "fuzeinfra-elastic-79c10ab3", metav1.GetOptions{}); getErr == nil {
		t.Fatal("expected the label-drifted zombie Node to have been deleted, but it still exists")
	}
}

// TestSweepOrphans_UnrelatedNodeIsIgnored verifies the widened candidate set
// still ignores nodes that are neither pool=elastic nor name-prefixed: a
// NotReady durable/control-plane node with no Contabo instance must NOT be
// deleted — it is simply out of the reaper's scope.
func TestSweepOrphans_UnrelatedNodeIsIgnored(t *testing.T) {
	durable := &corev1.Node{
		ObjectMeta: metav1.ObjectMeta{
			Name:   "mendys-worker-1",
			Labels: map[string]string{elasticPoolLabel: "durable"},
		},
		Status: corev1.NodeStatus{
			Conditions: []corev1.NodeCondition{
				{Type: corev1.NodeReady, Status: corev1.ConditionFalse},
			},
		},
	}
	fc := &fakeContabo{instances: []contabo.Instance{}}
	k8s := k8sfake.NewSimpleClientset(durable)

	r := &Reaper{Contabo: fc, K8s: k8s, Cfg: DefaultConfig(), Now: time.Now}

	summary, err := r.SweepOrphans(context.Background())
	if err != nil {
		t.Fatalf("SweepOrphans returned error: %v", err)
	}
	if summary.Checked != 0 || summary.Deleted != 0 {
		t.Fatalf("summary = %+v, want Checked=0 Deleted=0 (non-elastic node ignored)", summary)
	}
	if _, getErr := k8s.CoreV1().Nodes().Get(context.Background(), "mendys-worker-1", metav1.GetOptions{}); getErr != nil {
		t.Fatalf("unrelated node must NOT be deleted, but Get returned: %v", getErr)
	}
}

// TestSweepOrphans_MultipleOrphansAllDeleted verifies that when there are
// several zombie nodes (as in the Aug 2026 incident: 5 orphaned nodes after
// elastic fleet billing expired), all are deleted in a single sweep pass.
func TestSweepOrphans_MultipleOrphansAllDeleted(t *testing.T) {
	names := []string{
		"fuzeinfra-elastic-0",
		"fuzeinfra-elastic-57543f68",
		"fuzeinfra-elastic-5bb066d5",
		"fuzeinfra-elastic-79c10ab3",
		"fuzeinfra-elastic-918c8556",
	}
	var objs []interface{}
	for _, n := range names {
		node := notReadyElasticNode(n)
		objs = append(objs, node)
	}
	objs = append(objs, readyElasticNode("fuzeinfra-ci-runner-1")) // must survive

	fc := &fakeContabo{instances: []contabo.Instance{}}
	k8s := k8sfake.NewSimpleClientset()
	for _, o := range objs {
		if n, ok := o.(*corev1.Node); ok {
			if _, err := k8s.CoreV1().Nodes().Create(context.Background(), n, metav1.CreateOptions{}); err != nil {
				t.Fatalf("setup: create node: %v", err)
			}
		}
	}

	r := &Reaper{Contabo: fc, K8s: k8s, Cfg: DefaultConfig(), Now: time.Now}

	summary, err := r.SweepOrphans(context.Background())
	if err != nil {
		t.Fatalf("SweepOrphans returned error: %v", err)
	}
	if summary.Deleted != 5 || summary.Kept != 1 || summary.Errors != 0 {
		t.Fatalf("summary = %+v, want Deleted=5 Kept=1 Errors=0", summary)
	}
	// Verify zombies are gone.
	for _, n := range names {
		if _, getErr := k8s.CoreV1().Nodes().Get(context.Background(), n, metav1.GetOptions{}); getErr == nil {
			t.Errorf("zombie node %q should have been deleted but still exists", n)
		}
	}
	// Verify the Ready (CI) node survived.
	if _, getErr := k8s.CoreV1().Nodes().Get(context.Background(), "fuzeinfra-ci-runner-1", metav1.GetOptions{}); getErr != nil {
		t.Fatalf("Ready CI node should NOT have been deleted: %v", getErr)
	}
}

// TestSweepOrphans_RunIntegration verifies that Run() calls SweepOrphans and
// reports orphan counts in the summary.
func TestSweepOrphans_RunIntegration(t *testing.T) {
	zombie := notReadyElasticNode("fuzeinfra-elastic-dead")
	fc := &fakeContabo{instances: []contabo.Instance{}}
	k8s := k8sfake.NewSimpleClientset(zombie)

	r := &Reaper{
		Contabo: fc,
		K8s:     k8s,
		Cfg:     Config{ReleaseWindow: testReleaseWindow, RenewalDay: testRenewalDay, ElasticTag: "fuzeinfra-elastic", EvictionTimeout: 5 * time.Second},
		Now:     time.Now,
	}

	summary, err := r.Run(context.Background())
	if err != nil {
		t.Fatalf("Run returned error: %v", err)
	}
	if summary.OrphansDeleted != 1 || summary.OrphanErrors != 0 {
		t.Fatalf("summary.OrphansDeleted = %d, OrphanErrors = %d; want 1, 0", summary.OrphansDeleted, summary.OrphanErrors)
	}
}

func TestRun_ListByTagErrorPropagates(t *testing.T) {
	fc := &fakeContabo{listErr: errors.New("contabo API down")}
	k8s := k8sfake.NewSimpleClientset()
	r := &Reaper{
		Contabo: fc,
		K8s:     k8s,
		Cfg:     DefaultConfig(),
		Now:     time.Now,
	}
	if _, err := r.Run(context.Background()); err == nil {
		t.Fatal("expected Run to propagate a ListByTag error")
	}
}

// TestRun_CancelledInstanceIsKeptAndNeverReCancelled is the Run-level
// counterpart to TestDecide_CancelDateSetAlwaysKeeps_EvenInWindowAndIdle: an
// instance that already carries a Contabo CancelDate must be counted Kept
// and must NEVER have Contabo.Delete called on it again, even though its
// matching node is Ready and idle and it's deep inside the release window —
// every condition that would otherwise trigger a release.
func TestRun_CancelledInstanceIsKeptAndNeverReCancelled(t *testing.T) {
	created := time.Date(2026, 6, 1, 0, 0, 0, 0, time.UTC)
	renewal := time.Date(2026, 6, 15, 0, 0, 0, 0, time.UTC)
	now := renewal.Add(-1 * time.Hour) // in-window
	cancelDate := time.Date(2026, 7, 1, 0, 0, 0, 0, time.UTC)

	inst := contabo.Instance{ID: 48, Name: "fuzeinfra-elastic-6", Status: "running", CreatedDate: created, CancelDate: cancelDate}
	node := readyElasticNode("fuzeinfra-elastic-6")
	ds := daemonSetPod("kube-proxy-def")

	fc := &fakeContabo{instances: []contabo.Instance{inst}}
	k8s := k8sfake.NewSimpleClientset(node, &ds)

	r := &Reaper{
		Contabo: fc,
		K8s:     k8s,
		Cfg:     Config{ReleaseWindow: testReleaseWindow, RenewalDay: testRenewalDay, ElasticTag: "fuzeinfra-elastic", EvictionTimeout: 5 * time.Second},
		Now:     func() time.Time { return now },
	}

	summary, err := r.Run(context.Background())
	if err != nil {
		t.Fatalf("Run returned error: %v", err)
	}
	if summary.Released != 0 || summary.Kept != 1 || summary.Errors != 0 {
		t.Fatalf("summary = %+v, want Released=0 Kept=1 Errors=0 for an already-cancelled instance", summary)
	}
	if len(fc.deleted) != 0 {
		t.Fatalf("expected Contabo.Delete to NEVER be called on an already-cancelled instance, deleted=%v", fc.deleted)
	}

	gotNode, err := k8s.CoreV1().Nodes().Get(context.Background(), "fuzeinfra-elastic-6", metav1.GetOptions{})
	if err != nil {
		t.Fatalf("get node: %v", err)
	}
	if gotNode.Spec.Unschedulable {
		t.Fatal("expected the node NOT to be cordoned — an already-cancelled instance is never touched")
	}
}
