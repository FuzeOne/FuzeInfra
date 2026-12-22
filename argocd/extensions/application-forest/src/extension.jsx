import React from "react";
import ReactFlow, { Background, Controls, Handle, MiniMap, Position } from "react-flow-renderer";
import { ancestry, buildApplicationForest } from "./graph.js";
import { layoutForest } from "./layout.js";
import ownCss from "./style.css";
import flowCss from "react-flow-renderer/dist/style.css";

const h = React.createElement;
const REFRESH_MS = 30_000;
const EXPECTED_ROOTS = ["fuze-platform", "fuze-products", "mendys-robotics"];
const PRIVILEGED_PROJECT_OWNERS = {
  "fuze-platform-root": "fuze-platform",
  "fuze-products-root": "fuze-products",
  "mendys-robotics-root": "mendys-robotics",
};

if (typeof document !== "undefined" && !document.getElementById("application-forest-styles")) {
  const style = document.createElement("style");
  style.id = "application-forest-styles";
  style.textContent = `${flowCss}\n${ownCss}`;
  document.head.appendChild(style);
}

function apiUrl(path) {
  const base = document.querySelector("base")?.getAttribute("href") || "/";
  return `${base.replace(/\/$/, "")}/api/v1/${path.replace(/^\//, "")}`;
}

async function getItems(path) {
  const response = await fetch(apiUrl(path), { credentials: "same-origin", headers: { Accept: "application/json" } });
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
  const body = await response.json();
  return body.items || [];
}

function statusColor(health, sync) {
  if (health === "Degraded" || sync === "OutOfSync") return "#cf222e";
  if (health === "Progressing" || health === "Suspended") return "#bf8700";
  if (health === "Healthy" && sync === "Synced") return "#1a7f37";
  return "#8c959f";
}

function healthColor(health) {
  if (health === "Healthy") return "#16804a";
  if (health === "Progressing") return "#a75c07";
  if (health === "Degraded") return "#bb3037";
  return "#748399";
}

function NodeHandles({ direction = "vertical" }) {
  const target = direction === "horizontal" ? Position.Left : Position.Top;
  const source = direction === "horizontal" ? Position.Right : Position.Bottom;
  const style = { opacity: 0, pointerEvents: "none" };
  return h(React.Fragment, null,
    h(Handle, { id: "target", type: "target", position: target, style }),
    h(Handle, { id: "source", type: "source", position: source, style }));
}

function ApplicationNode({ data }) {
  const node = data.node;
  const color = statusColor(node.health, node.sync);
  const healthTone = node.health.toLowerCase();
  const state = node.sync === "OutOfSync" ? "Out of sync" : node.sync;
  return h("div", { className: `forest-app-node${data.selected ? " selected" : ""}${data.searchMatch ? " search-match" : ""}${data.isRoot ? " root" : ""}`, style: { "--node-status": color }, "aria-label": `${node.name}, ${node.health}, ${state}` },
    h(NodeHandles, { direction: data.direction }),
    h("div", { className: "forest-node-topline" },
      h("span", { className: "forest-node-symbol", "aria-hidden": true }, data.isRoot ? "◆" : "◇"),
      h("div", { className: "forest-node-title" }, node.name),
      data.isRoot ? h("span", { className: "forest-root-badge" }, "ROOT") : null),
    h("div", { className: "forest-node-badges" },
      h("span", { className: `forest-status-badge health ${healthTone}`, style: { "--health-status": healthColor(node.health) } }, h("span", { className: "forest-status-dot" }), node.health),
      h("span", { className: `forest-status-badge sync ${node.sync === "OutOfSync" ? "out-of-sync" : node.sync.toLowerCase()}` }, state)),
    h("div", { className: "forest-node-meta" },
      h("span", null, h("span", { className: "forest-meta-label" }, "PROJECT"), node.project),
      h("span", null, h("span", { className: "forest-meta-label" }, "NAMESPACE"), node.destination.namespace || "—")),
    node.totalDescendants ? h("div", { className: "forest-node-aggregate" },
      h("span", null, `${node.totalDescendants} descendant${node.totalDescendants === 1 ? "" : "s"}${data.collapsed ? " · hidden" : ""}`),
      h("span", null, `${node.descendantStatus.healthy} healthy · ${node.descendantStatus.problematic} attention · ${node.descendantStatus.unknown} unknown`)) : null);
}

function ApplicationSetNode({ data }) {
  return h("div", { className: "forest-appset-node" }, h(NodeHandles, { direction: data.direction }), h("span", { className: "forest-appset-icon" }, "▤"), h("span", null, data.set.name), h("small", null, "ApplicationSet"));
}

function ProjectNode({ data }) {
  const project = data.project;
  return h("div", { className: `forest-project-node${project.visible ? "" : " unverified"}` },
    h(NodeHandles, { direction: data.direction }),
    h("span", { className: "forest-project-icon" }, "◇"),
    h("span", { className: "forest-project-name" }, project.name),
    project.visible ? null : h("small", null, "not visible"));
}

const nodeTypes = { application: ApplicationNode, project: ProjectNode, applicationset: ApplicationSetNode };

function statusCounts(apps) {
  const values = [...apps.values()];
  return {
    degraded: values.filter(app => app.health === "Degraded" || app.sync === "OutOfSync").length,
    unknown: values.filter(app => app.health === "Unknown" || app.sync === "Unknown").length,
    healthy: values.filter(app => app.health === "Healthy" && app.sync === "Synced").length,
  };
}

function DetailPanel({ forest, selectedKey, selectedProjectName, selectedSetKey, onFocus, onCollapse }) {
  if (selectedProjectName) {
    const project = forest.projects.get(`project:${selectedProjectName}`);
    const users = [...forest.apps.values()].filter(app => app.project === selectedProjectName);
    const spec = project?.project?.spec || {};
    return h("aside", { className: "forest-detail" },
      h("div", { className: "forest-detail-heading" }, h("h2", null, selectedProjectName), h("span", { className: "forest-type-label" }, "AppProject")),
      h("p", null, project?.visible ? "AppProject is visible to this account." : "AppProject details are not visible to this account; application references are shown as reported."),
      h("div", { className: "forest-project-permissions" },
        h("h3", null, "Source repositories"), h("pre", null, (spec.sourceRepos || []).join("\n") || "Unknown"),
        h("h3", null, "Destinations"), h("pre", null, JSON.stringify(spec.destinations || [], null, 2)),
        h("h3", null, "Cluster resource rules"), h("pre", null, JSON.stringify({ allow: spec.clusterResourceWhitelist || [], deny: spec.clusterResourceBlacklist || [] }, null, 2))),
      h("div", { className: "forest-child-list" }, h("h3", null, `Applications using this project (${users.length})`), users.map(app => h("button", { key: app.key, onClick: () => onFocus(app.key) }, app.name))));
  }
  if (selectedSetKey) {
    const set = forest.applicationSets.get(selectedSetKey);
    const generated = forest.edges.filter(edge => edge.source === `appset:${selectedSetKey}` && edge.target.startsWith("app:")).map(edge => forest.apps.get(edge.target.slice(4))).filter(Boolean);
    return h("aside", { className: "forest-detail" },
      h("div", { className: "forest-detail-heading" }, h("h2", null, set?.name || selectedSetKey), h("span", { className: "forest-type-label" }, "ApplicationSet")),
      h("dl", { className: "forest-details" }, h("dt", null, "Namespace"), h("dd", null, set?.namespace || "—"), h("dt", null, "Template project"), h("dd", null, set?.project || "—")),
      h("div", { className: "forest-child-list" }, h("h3", null, `Visible generated Applications (${generated.length})`), generated.map(app => h("button", { key: app.key, onClick: () => onFocus(app.key) }, app.name))));
  }
  const node = selectedKey ? forest.apps.get(selectedKey) : null;
  if (!node) return h("aside", { className: "forest-detail" }, h("div", { className: "forest-detail-empty" }, "Select an Application to inspect its source, destination, project, and descendants."));
  const breadcrumbs = ancestry(forest, selectedKey);
  const source = node.source || node.sources?.[0] || {};
  const violations = forest.violations.filter(item => item.nodeKey === selectedKey);
  const uiBase = document.querySelector("base")?.href || `${window.location.origin}/`;
  const applicationHref = new URL(`applications/${encodeURIComponent(node.namespace)}/${encodeURIComponent(node.name)}`, uiBase).toString();
  return h("aside", { className: "forest-detail" },
    h("div", { className: "forest-detail-heading" },
      h("h2", null, node.name),
      h("a", { href: applicationHref, target: "_blank", rel: "noreferrer" }, "Open in Argo CD ↗")),
    h("div", { className: "forest-breadcrumbs" }, breadcrumbs.map((key, index) => h("span", { key }, index ? " / " : "", h("button", { onClick: () => onFocus(key) }, forest.apps.get(key)?.name || key)))),
    h("dl", { className: "forest-details" },
      h("dt", null, "Health"), h("dd", null, node.health),
      h("dt", null, "Sync"), h("dd", null, node.sync),
      h("dt", null, "AppProject"), h("dd", null, node.project),
      h("dt", null, "Direct descendants"), h("dd", null, String(node.directDescendants)),
      h("dt", null, "Total descendants"), h("dd", null, String(node.totalDescendants)),
      h("dt", null, "Destination"), h("dd", null, `${node.destination.server || "—"} / ${node.destination.namespace || "—"}`),
      h("dt", null, "Source"), h("dd", null, source.repoURL || "—"),
      h("dt", null, "Path / chart"), h("dd", null, source.path || source.chart || "—"),
      h("dt", null, "Revision"), h("dd", null, source.targetRevision || "—")),
    h("div", { className: "forest-detail-actions" },
      h("button", { onClick: () => onFocus(selectedKey) }, "Focus branch"),
      h("button", { onClick: () => onCollapse(selectedKey) }, forest.apps.get(selectedKey).children.length ? "Toggle subtree" : "No children")),
    violations.length ? h("div", { className: "forest-detail-violations" }, violations.map((item, index) => h("div", { key: `${item.type}-${index}`, className: "forest-violation" }, item.message))) : null,
    node.children.length ? h("div", { className: "forest-child-list" }, h("h3", null, "Direct children"), node.children.map(key => h("button", { key, onClick: () => onFocus(key) }, forest.apps.get(key)?.name || key))) : null);
}

function ApplicationForest() {
  const [applications, setApplications] = React.useState([]);
  const [appProjects, setAppProjects] = React.useState([]);
  const [applicationSets, setApplicationSets] = React.useState([]);
  const [appSetVisibility, setAppSetVisibility] = React.useState("loading");
  const [error, setError] = React.useState("");
  const [lastUpdated, setLastUpdated] = React.useState(null);
  const [selectedKey, setSelectedKey] = React.useState("");
  const [selectedProjectName, setSelectedProjectName] = React.useState("");
  const [selectedSetKey, setSelectedSetKey] = React.useState("");
  const [focusedKey, setFocusedKey] = React.useState("");
  const [collapsed, setCollapsed] = React.useState(() => new Set());
  const [query, setQuery] = React.useState("");
  const [projectFilter, setProjectFilter] = React.useState("");
  const [healthFilter, setHealthFilter] = React.useState("");
  const [syncFilter, setSyncFilter] = React.useState("");
  const [direction, setDirection] = React.useState("vertical");
  const [density, setDensity] = React.useState("comfortable");
  const [showProjects, setShowProjects] = React.useState(true);
  const [autoRefresh, setAutoRefresh] = React.useState(true);
  const [governanceOpen, setGovernanceOpen] = React.useState(true);
  const flowRef = React.useRef(null);

  const refresh = React.useCallback(async () => {
    setError("");
    const [appsResult, projectsResult, setsResult] = await Promise.allSettled([
      getItems("applications"), getItems("projects"), getItems("applicationsets"),
    ]);
    if (appsResult.status === "rejected") {
      setError(`Could not read Applications with your Argo CD account: ${appsResult.reason.message}. The Forest cannot distinguish an empty cluster from RBAC-limited visibility.`);
      setApplications([]);
      return;
    }
    setApplications(appsResult.value);
    if (projectsResult.status === "fulfilled") setAppProjects(projectsResult.value);
    if (setsResult.status === "fulfilled") {
      setApplicationSets(setsResult.value);
      setAppSetVisibility("visible");
    } else {
      setApplicationSets([]);
      setAppSetVisibility("permission-limited");
    }
    setLastUpdated(new Date());
  }, []);

  React.useEffect(() => { refresh(); }, [refresh]);
  React.useEffect(() => {
    if (!autoRefresh) return undefined;
    const timer = window.setInterval(refresh, REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [autoRefresh, refresh]);

  const forest = React.useMemo(() => buildApplicationForest(applications, {
    expectedRootNames: EXPECTED_ROOTS,
    projectManagerNames: EXPECTED_ROOTS,
    privilegedProjectOwners: PRIVILEGED_PROJECT_OWNERS,
    appProjects,
    applicationSets,
  }), [applications, appProjects, applicationSets]);

  const visibleForest = React.useMemo(() => {
    if (!projectFilter && !healthFilter && !syncFilter && !query) return forest;
    const matching = new Set();
    for (const app of forest.apps.values()) {
      if (projectFilter && app.project !== projectFilter) continue;
      if (healthFilter && app.health !== healthFilter) continue;
      if (syncFilter && app.sync !== syncFilter) continue;
      if (query && !app.name.toLowerCase().includes(query.toLowerCase())) continue;
      matching.add(app.key);
      for (const parent of ancestry(forest, app.key)) matching.add(parent);
    }
    const subset = { ...forest, apps: new Map([...forest.apps].filter(([key]) => matching.has(key))), roots: forest.roots.filter(key => matching.has(key)) };
    subset.edges = forest.edges.filter(edge => {
      if (edge.type === "ownership") return matching.has(edge.source.slice(4)) && matching.has(edge.target.slice(4));
      if (edge.type === "project") return matching.has(edge.target.slice(4));
      return true;
    });
    return subset;
  }, [forest, projectFilter, healthFilter, syncFilter, query]);

  const elements = React.useMemo(() => layoutForest(visibleForest, {
    focusKey: focusedKey && visibleForest.apps.has(focusedKey) ? focusedKey : "",
    direction, collapsed, showProjects, selectedKey, searchQuery: query,
  }), [visibleForest, focusedKey, direction, collapsed, showProjects, selectedKey, query]);
  const counts = statusCounts(forest.apps);
  const selected = selectedKey && forest.apps.has(selectedKey) ? selectedKey : "";
  const projectOptions = [...new Set([...forest.apps.values()].map(app => app.project))].sort();

  const focus = key => { setFocusedKey(key); setSelectedKey(key); setSelectedProjectName(""); setSelectedSetKey(""); };
  const toggleCollapse = key => setCollapsed(current => {
    const next = new Set(current);
    next.has(key) ? next.delete(key) : next.add(key);
    return next;
  });
  const expandAll = () => setCollapsed(new Set());
  const collapseAll = () => setCollapsed(new Set(forest.apps.keys()));
  const onNodeClick = (_event, node) => {
    if (node.type === "application") { setSelectedKey(node.data.node.key); setSelectedProjectName(""); setSelectedSetKey(""); }
    if (node.type === "project") { setSelectedKey(""); setSelectedSetKey(""); setSelectedProjectName(node.data.project.name); }
    if (node.type === "applicationset") { setSelectedKey(""); setSelectedProjectName(""); setSelectedSetKey(node.data.set.key); }
  };
  const onNodeDoubleClick = (_event, node) => {
    if (node.type === "application") focus(node.data.node.key);
  };
  const fit = () => flowRef.current?.fitView?.({ padding: 0.16, duration: 250 });
  const violations = forest.violations;

  return h("main", { className: `application-forest density-${density}` },
    h("header", { className: "forest-header" },
      h("div", { className: "forest-brand" },
        h("div", { className: "forest-brand-mark", "aria-hidden": true }, "✳"),
        h("div", { className: "forest-heading-copy" },
          h("div", { className: "forest-eyebrow" }, "ARGO CD · LIVE TOPOLOGY"),
          h("h1", null, "Application Forest"),
          h("p", null, "A clear view of how your Applications fit together."))),
      h("div", { className: "forest-header-status", "aria-label": "Application status summary" },
        h("div", { className: "forest-metric total" }, h("span", null, "Visible apps"), h("strong", null, String(forest.apps.size))),
        h("div", { className: "forest-metric healthy" }, h("span", null, "Healthy"), h("strong", null, String(counts.healthy))),
        h("div", { className: `forest-metric attention${counts.degraded ? " has-issues" : ""}` }, h("span", null, "Needs attention"), h("strong", null, String(counts.degraded))),
        h("div", { className: "forest-metric unknown" }, h("span", null, "Unknown"), h("strong", null, String(counts.unknown))))),
    error ? h("div", { className: "forest-error", role: "alert" }, error) : null,
    h("section", { className: "forest-toolbar", "aria-label": "Forest controls" },
      h("div", { className: "forest-filters" },
        h("label", { className: "forest-search-field" }, h("span", null, "Search applications"), h("input", { value: query, onChange: event => setQuery(event.target.value), placeholder: "Name or keyword", "aria-label": "Search applications" })),
        h("label", null, h("span", null, "Project"), h("select", { value: projectFilter, onChange: event => setProjectFilter(event.target.value) }, h("option", { value: "" }, "All projects"), projectOptions.map(name => h("option", { key: name, value: name }, name)))),
        h("label", null, h("span", null, "Health"), h("select", { value: healthFilter, onChange: event => setHealthFilter(event.target.value) }, h("option", { value: "" }, "All health"), ["Healthy", "Progressing", "Degraded", "Suspended", "Missing", "Unknown"].map(name => h("option", { key: name, value: name }, name)))),
        h("label", null, h("span", null, "Sync"), h("select", { value: syncFilter, onChange: event => setSyncFilter(event.target.value) }, h("option", { value: "" }, "All sync"), ["Synced", "OutOfSync", "Unknown"].map(name => h("option", { key: name, value: name }, name))))),
      h("div", { className: "forest-toolbar-side" },
        h("div", { className: "forest-select-pair" },
          h("label", null, h("span", null, "Root tree"), h("select", { value: forest.roots.includes(focusedKey) ? focusedKey : "", onChange: event => event.target.value && focus(event.target.value) }, h("option", { value: "" }, "Choose a root"), forest.roots.map(key => h("option", { key, value: key }, forest.apps.get(key)?.name || key)))),
          h("label", null, h("span", null, "Layout"), h("select", { value: direction, onChange: event => setDirection(event.target.value) }, h("option", { value: "vertical" }, "Top to bottom"), h("option", { value: "horizontal" }, "Left to right"))),
          h("label", null, h("span", null, "Density"), h("select", { value: density, onChange: event => setDensity(event.target.value) }, h("option", { value: "comfortable" }, "Comfortable"), h("option", { value: "compact" }, "Compact")))),
        h("div", { className: "forest-toolbar-actions" },
          h("button", { className: "forest-button forest-button-primary", onClick: () => { setFocusedKey(""); setSelectedKey(""); setSelectedProjectName(""); setSelectedSetKey(""); fit(); }, title: "Return to the full forest" }, "⌂  Full forest"),
          h("button", { className: "forest-button", onClick: fit, title: "Fit the graph to the canvas" }, "↗  Fit"),
          h("button", { className: "forest-button", onClick: expandAll, title: "Expand every subtree" }, "＋  Expand"),
          h("button", { className: "forest-button", onClick: collapseAll, title: "Collapse every subtree" }, "−  Collapse"),
          h("button", { className: "forest-button", onClick: refresh, title: "Refresh Applications now" }, "↻  Refresh"))),
      h("div", { className: "forest-toolbar-toggles" },
        h("label", { className: "forest-toggle" }, h("input", { type: "checkbox", checked: showProjects, onChange: event => setShowProjects(event.target.checked) }), h("span", null, "AppProjects")),
        h("label", { className: "forest-toggle" }, h("input", { type: "checkbox", checked: autoRefresh, onChange: event => setAutoRefresh(event.target.checked) }), h("span", null, "Auto refresh")))),
    focusedKey ? h("div", { className: "forest-view-mode" },
      h("span", { className: "forest-view-mode-icon", "aria-hidden": true }, "⌖"),
      h("span", null, "Focused on"), h("strong", null, forest.apps.get(focusedKey)?.name || focusedKey),
      h("button", { onClick: () => setFocusedKey("") }, "Show full forest")) : null,
    h("div", { className: "forest-workspace" },
      h("section", { className: "forest-canvas", "aria-label": "Interactive Application topology graph" },
        h("div", { className: "forest-canvas-legend", "aria-label": "Status legend" },
          h("span", null, h("i", { className: "healthy" }), "Healthy + synced"),
          h("span", null, h("i", { className: "attention" }), "Needs attention"),
          h("span", null, h("i", { className: "unknown" }), "Unknown")),
        !error && forest.apps.size === 0 ? h("div", { className: "forest-empty" },
          h("div", { className: "forest-empty-icon", "aria-hidden": true }, "◇"),
          h("h2", null, "No Applications to show yet"),
          h("p", null, "The current Argo CD account has no visible Applications. Check that you’re signed in and that your role can read Applications.")) : null,
        h(ReactFlow, { elements: [...elements.nodes, ...elements.edges], nodeTypes, onElementClick: onNodeClick, onNodeDoubleClick, onLoad: instance => { flowRef.current = instance; instance.fitView({ padding: 0.16 }); }, minZoom: 0.12, maxZoom: 1.6, zoomOnScroll: true, panOnScroll: true, nodesDraggable: false, nodesConnectable: false, elementsSelectable: true },
          h(MiniMap, { nodeColor: node => node.type === "project" ? "#8250df" : statusColor(node.data?.node?.health, node.data?.node?.sync), zoomable: true, pannable: true }),
          h(Controls, { showInteractive: false }),
          h(Background, { gap: 24, color: "#8c959f", size: 1 }))),
      h(DetailPanel, { forest, selectedKey: selected, selectedProjectName, selectedSetKey, onFocus: focus, onCollapse: toggleCollapse })),
    h("section", { className: "forest-governance" },
      h("button", { className: "forest-governance-toggle", onClick: () => setGovernanceOpen(!governanceOpen) }, `Governance findings (${violations.length}) ${governanceOpen ? "▾" : "▸"}`),
      governanceOpen ? h("div", { className: "forest-governance-list" },
        appSetVisibility !== "visible" ? h("div", { className: "forest-governance-item info" }, "ApplicationSet visibility is permission-limited or unavailable; no missing-set violation is asserted.") : null,
        violations.length ? violations.map((item, index) => h("button", { key: `${item.type}-${index}`, className: `forest-governance-item ${item.severity}`, onClick: () => item.nodeKey && focus(item.nodeKey) }, `${item.verified ? "Verified" : "Ambiguous"}: ${item.message}`)) : h("div", { className: "forest-governance-clear" }, "No visible governance findings.")) : null),
    h("footer", { className: "forest-footer" }, `Data reflects this account's Argo CD API visibility. ${lastUpdated ? `Updated ${lastUpdated.toLocaleTimeString()}.` : "Loading…"} Read-only extension; it does not sync or mutate resources.`));
}

if (typeof window !== "undefined" && window.extensionsAPI?.registerSystemLevelExtension) {
  window.extensionsAPI.registerSystemLevelExtension(ApplicationForest, "Application Forest", "/application-forest", "fa-sitemap");
}
