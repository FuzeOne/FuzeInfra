const test = require("node:test");
const assert = require("node:assert/strict");
const { buildApplicationForest, selectSubtree, ancestry, findCycleNodes } = require("../src/graph.js");

function application(name, overrides = {}) {
  return {
    apiVersion: "argoproj.io/v1alpha1",
    kind: "Application",
    metadata: { name, namespace: "argocd", ...(overrides.metadata || {}) },
    spec: { project: "platform", destination: { namespace: "fuzeinfra" }, ...(overrides.spec || {}) },
    status: { health: { status: "Healthy" }, sync: { status: "Synced" }, ...(overrides.status || {}) },
  };
}

test("uses parent managed-resource inventory and tracking metadata without duplicating edges", () => {
  const parent = application("root", { status: { resources: [{ group: "argoproj.io", kind: "Application", namespace: "argocd", name: "child" }] } });
  const child = application("child", { metadata: { annotations: { "argocd.argoproj.io/tracking-id": "root:argoproj.io/Application:argocd/child" } } });
  const forest = buildApplicationForest([parent, child]);
  assert.deepEqual(forest.roots, ["argocd/root"]);
  assert.equal(forest.edges.filter(edge => edge.type === "ownership").length, 1);
  assert.equal(forest.apps.get("argocd/root").totalDescendants, 1);
  assert.deepEqual(ancestry(forest, "argocd/child"), ["argocd/root", "argocd/child"]);
});

test("surfaces multiple parents, cycles, degraded branches, and default project usage", () => {
  const a = application("a", { spec: { project: "default" }, status: { resources: [{ group: "argoproj.io", kind: "Application", namespace: "argocd", name: "b" }] } });
  const b = application("b", { metadata: { annotations: { "argocd.argoproj.io/tracking-id": "other:argoproj.io/Application:argocd/b" } }, status: { health: { status: "Degraded" }, resources: [{ group: "argoproj.io", kind: "Application", namespace: "argocd", name: "a" }] } });
  const other = application("other");
  const forest = buildApplicationForest([a, b, other]);
  assert.ok(forest.violations.some(item => item.type === "multiple-parents"));
  assert.ok(forest.violations.some(item => item.type === "cycle"));
  assert.ok(forest.violations.some(item => item.type === "default-project"));
  assert.ok(findCycleNodes(forest.apps).size >= 2);
  assert.equal(forest.apps.get("argocd/b").health, "Degraded");
});

test("treats invisible parents as ambiguous rather than verified missing ownership", () => {
  const child = application("child", { metadata: { annotations: { "argocd.argoproj.io/tracking-id": "hidden:argoproj.io/Application:argocd/child" } } });
  const forest = buildApplicationForest([child]);
  const violation = forest.violations.find(item => item.type === "unverified-parent");
  assert.ok(violation);
  assert.equal(violation.verified, false);
  assert.deepEqual([...selectSubtree(forest, "argocd/child")], ["argocd/child"]);
});

test("models ApplicationSet ownership when the set is visible", () => {
  const child = application("generated", { metadata: { ownerReferences: [{ apiVersion: "argoproj.io/v1alpha1", kind: "ApplicationSet", name: "generator", uid: "u1" }] } });
  const set = { apiVersion: "argoproj.io/v1alpha1", kind: "ApplicationSet", metadata: { name: "generator", namespace: "argocd" } };
  const forest = buildApplicationForest([child], { applicationSets: [set] });
  assert.equal(forest.applicationSets.size, 1);
  assert.ok(forest.edges.some(edge => edge.source === "appset:argocd/generator" && edge.target === "app:argocd/generated"));
});

test("connects ApplicationSet ownership to a visible parent Application and generated child", () => {
  const parent = application("root", { status: { resources: [{ group: "argoproj.io", kind: "ApplicationSet", namespace: "argocd", name: "generator" }] } });
  const child = application("generated", { metadata: { ownerReferences: [{ apiVersion: "argoproj.io/v1alpha1", kind: "ApplicationSet", name: "generator", uid: "u1" }] } });
  const set = { apiVersion: "argoproj.io/v1alpha1", kind: "ApplicationSet", metadata: { name: "generator", namespace: "argocd" } };
  const forest = buildApplicationForest([parent, child], { applicationSets: [set] });
  assert.deepEqual(forest.roots, ["argocd/root"]);
  assert.equal(forest.apps.get("argocd/root").totalDescendants, 1);
  assert.ok(forest.edges.some(edge => edge.source === "app:argocd/root" && edge.target === "appset:argocd/generator"));
  assert.ok(forest.edges.some(edge => edge.source === "appset:argocd/generator" && edge.target === "app:argocd/generated"));
});

test("detects cross-root ownership and unauthorized privileged project use", () => {
  const rootA = application("root-a", { status: { resources: [{ group: "argoproj.io", kind: "Application", namespace: "argocd", name: "shared" }] } });
  const rootB = application("root-b", { status: { resources: [{ group: "argoproj.io", kind: "Application", namespace: "argocd", name: "shared" }] } });
  const shared = application("shared", { spec: { project: "platform-root" } });
  const forest = buildApplicationForest([rootA, rootB, shared], { privilegedProjectOwners: { "platform-root": "root-a" } });
  assert.ok(forest.violations.some(item => item.type === "cross-root-ownership" && item.nodeKey === "argocd/shared"));
  assert.ok(forest.violations.some(item => item.type === "privileged-project-usage" && item.nodeKey === "argocd/shared"));
});

test("marks an Application reference to an invisible child as ambiguous", () => {
  const parent = application("root", { status: { resources: [{ group: "argoproj.io", kind: "Application", namespace: "argocd", name: "not-visible" }] } });
  const forest = buildApplicationForest([parent]);
  assert.ok(forest.violations.some(item => item.type === "unverified-child" && item.verified === false));
});

test("detects conflicting AppProject management owners", () => {
  const managerA = application("manager-a", { status: { resources: [{ group: "argoproj.io", kind: "AppProject", namespace: "argocd", name: "shared-project" }] } });
  const managerB = application("manager-b", { status: { resources: [{ group: "argoproj.io", kind: "AppProject", namespace: "argocd", name: "shared-project" }] } });
  const forest = buildApplicationForest([managerA, managerB], { appProjects: [{ metadata: { name: "shared-project" }, spec: { sourceRepos: ["*"] } }] });
  assert.equal(forest.projects.get("project:shared-project").visible, true);
  assert.ok(forest.violations.some(item => item.type === "conflicting-project-owners" && item.verified));
});

test("flags project management outside the authorized root set", () => {
  const nested = application("nested-app-of-apps", { status: { resources: [{ group: "argoproj.io", kind: "AppProject", namespace: "argocd", name: "product-project" }] } });
  const forest = buildApplicationForest([nested], { projectManagerNames: ["fuze-platform", "fuze-products", "mendys-robotics"] });
  const violation = forest.violations.find(item => item.type === "unauthorized-project-manager");
  assert.ok(violation);
  assert.equal(violation.verified, true);
});
