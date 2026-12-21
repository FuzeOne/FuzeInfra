const test = require("node:test");
const assert = require("node:assert/strict");
const { buildApplicationForest } = require("../src/graph.js");
const { layoutForest } = require("../src/layout.js");

function app(name, children = []) {
  return {
    kind: "Application",
    metadata: { name, namespace: "argocd" },
    spec: { project: "platform" },
    status: { resources: children.map(child => ({ group: "argoproj.io", kind: "Application", namespace: "argocd", name: child })) },
  };
}

test("dagre layout creates separated root groups and an ownership edge per parent-child", () => {
  const forest = buildApplicationForest([app("root-a", ["leaf-a"]), app("leaf-a"), app("root-b", ["leaf-b"]), app("leaf-b")]);
  const layout = layoutForest(forest);
  const apps = layout.nodes.filter(node => node.type === "application");
  const roots = apps.filter(node => node.data.isRoot).sort((a, b) => a.position.x - b.position.x);
  assert.equal(roots.length, 2);
  assert.ok(roots[1].position.x > roots[0].position.x);
  assert.equal(layout.edges.filter(edge => edge.data.relation === "ownership").length, 2);
  assert.ok(apps.every(node => Number.isFinite(node.position.x) && Number.isFinite(node.position.y)));
});

test("horizontal layout, focus, and collapsed subtrees preserve expected graph membership", () => {
  const forest = buildApplicationForest([app("root", ["branch", "sibling"]), app("branch", ["leaf"]), app("leaf"), app("sibling")]);
  const horizontal = layoutForest(forest, { direction: "horizontal", focusKey: "argocd/branch" });
  assert.deepEqual(new Set(horizontal.visibleKeys), new Set(["argocd/branch", "argocd/leaf"]));
  assert.ok(horizontal.nodes.filter(node => node.type === "application").every(node => node.sourcePosition === "right"));
  const collapsed = layoutForest(forest, { collapsed: new Set(["argocd/root"]) });
  assert.deepEqual(new Set(collapsed.visibleKeys), new Set(["argocd/root"]));
});

test("renders ApplicationSet nodes between parent and generated Applications", () => {
  const parent = app("root");
  parent.status.resources = [{ group: "argoproj.io", kind: "ApplicationSet", namespace: "argocd", name: "generator" }];
  const generated = app("generated");
  generated.metadata.ownerReferences = [{ apiVersion: "argoproj.io/v1alpha1", kind: "ApplicationSet", name: "generator", uid: "u1" }];
  const set = { apiVersion: "argoproj.io/v1alpha1", kind: "ApplicationSet", metadata: { name: "generator", namespace: "argocd" } };
  const forest = buildApplicationForest([parent, generated], { applicationSets: [set] });
  const layout = layoutForest(forest);
  assert.equal(layout.nodes.filter(node => node.type === "applicationset").length, 1);
  assert.ok(layout.edges.some(edge => edge.source === "app:argocd/root" && edge.target === "appset:argocd/generator"));
  assert.ok(layout.edges.some(edge => edge.source === "appset:argocd/generator" && edge.target === "app:argocd/generated"));
});

test("renders Applications in rootless ownership cycles", () => {
  const a = app("cycle-a", ["cycle-b"]);
  const b = app("cycle-b", ["cycle-a"]);
  const forest = buildApplicationForest([a, b]);
  assert.deepEqual(forest.roots, []);
  const layout = layoutForest(forest);
  assert.deepEqual(new Set(layout.nodes.filter(node => node.type === "application").map(node => node.id)),
    new Set(["app:argocd/cycle-a", "app:argocd/cycle-b"]));
  assert.equal(layout.edges.filter(edge => edge.data.relation === "ownership").length, 2);
});

test("custom graph nodes expose handles in both layout directions", () => {
  const forest = buildApplicationForest([app("root", ["leaf"]), app("leaf")]);
  const vertical = layoutForest(forest);
  const horizontal = layoutForest(forest, { direction: "horizontal" });
  assert.ok(vertical.nodes.filter(node => node.type === "application").every(node => node.data.direction === "vertical"));
  assert.ok(horizontal.nodes.filter(node => node.type === "application").every(node => node.data.direction === "horizontal"));
});
