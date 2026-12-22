const dagre = require("dagre");
const { selectSubtree } = require("./graph.js");

function layoutForest(forest, options = {}) {
  const { focusKey = "", direction = "vertical", collapsed = new Set(), showProjects = true, selectedKey = "", searchQuery = "" } = options;
  const allAppKeys = focusKey ? [...selectSubtree(forest, focusKey)] : [...forest.apps.keys()];
  const hidden = new Set();
  for (const key of allAppKeys) {
    if (collapsed.has(key)) for (const child of selectSubtree(forest, key)) if (child !== key) hidden.add(child);
  }
  const visibleKeys = new Set(allAppKeys.filter(key => !hidden.has(key)));
  const ownershipEdges = forest.edges.filter(edge => edge.type === "ownership" && edge.source.startsWith("app:") && edge.target.startsWith("app:"));
  const hierarchyEdges = forest.edges.filter(edge => edge.type === "hierarchy" && edge.source.startsWith("app:") && edge.target.startsWith("app:"));
  const groups = focusKey ? [focusKey] : [...forest.roots];
  if (!focusKey) {
    const groupedKeys = new Set();
    for (const root of groups) for (const key of selectSubtree(forest, root)) groupedKeys.add(key);
    for (const key of allAppKeys) {
      if (groupedKeys.has(key)) continue;
      groups.push(key);
      for (const member of selectSubtree(forest, key)) groupedKeys.add(member);
    }
  }
  const nodes = [];
  const edges = [];
  const renderedAppKeys = new Set();
  const renderedEdgeIds = new Set();
  let xOffset = 0;
  const rankdir = direction === "horizontal" ? "LR" : "TB";
  const appWidth = 258;

  for (const root of groups) {
    if (!visibleKeys.has(root)) continue;
    const groupKeys = [...selectSubtree(forest, root)].filter(key => visibleKeys.has(key));
    const graph = new dagre.graphlib.Graph();
    graph.setDefaultEdgeLabel(() => ({}));
    graph.setGraph({ rankdir, nodesep: 48, ranksep: 82, marginx: 24, marginy: 24 });
    for (const key of groupKeys) {
      const node = forest.apps.get(key);
      // Keep Dagre's sibling spacing larger than the rendered card, including
      // the extra aggregate row shown on Applications with descendants.
      graph.setNode(key, { width: appWidth, height: node?.totalDescendants ? 160 : 128 });
    }
    const groupSet = new Set(groupKeys);
    for (const edge of [...ownershipEdges, ...hierarchyEdges]) if (groupSet.has(edge.source.slice(4)) && groupSet.has(edge.target.slice(4))) graph.setEdge(edge.source.slice(4), edge.target.slice(4));
    dagre.layout(graph);
    const size = graph.graph();
    for (const key of groupKeys) {
      if (renderedAppKeys.has(key)) continue;
      const node = forest.apps.get(key);
      if (!node) continue;
      renderedAppKeys.add(key);
      const point = graph.node(key);
      const dimensions = graph.node(key);
      nodes.push({
        id: node.id,
        type: "application",
        position: { x: point.x - dimensions.width / 2 + xOffset, y: point.y - dimensions.height / 2 + 180 },
        sourcePosition: direction === "horizontal" ? "right" : "bottom",
        targetPosition: direction === "horizontal" ? "left" : "top",
        data: { node, direction, selected: key === selectedKey, collapsed: collapsed.has(key), searchMatch: !!searchQuery && node.name.toLowerCase().includes(searchQuery.toLowerCase()), isRoot: !node.parentKeys.some(parent => forest.apps.has(parent)) },
      });
    }
    for (const edge of ownershipEdges) {
      if (groupSet.has(edge.source.slice(4)) && groupSet.has(edge.target.slice(4)) && !renderedEdgeIds.has(edge.id)) {
        renderedEdgeIds.add(edge.id);
        edges.push({ id: edge.id, source: edge.source, target: edge.target, type: "smoothstep", arrowHeadType: "arrowclosed", data: { relation: "ownership" } });
      }
    }
    xOffset += direction === "horizontal" ? size.width : size.width + 90;
  }

  if (showProjects) {
    const visibleProjects = [...forest.projects.values()].filter(project => [...forest.apps.values()].some(app => visibleKeys.has(app.key) && app.project === project.name));
    visibleProjects.forEach((project, index) => nodes.push({ id: project.id, type: "project", position: { x: index * 244 + 18, y: 8 }, data: { project, direction } }));
    for (const edge of forest.edges.filter(item => item.type === "project")) {
      const appKey = edge.target.slice(4);
      if (visibleKeys.has(appKey) && visibleProjects.some(project => project.id === edge.source)) edges.push({ id: edge.id, source: edge.source, target: edge.target, type: "smoothstep", style: { stroke: "#8b949e", strokeDasharray: "5 5" }, data: { relation: "project" } });
    }
  }

  const setEdges = forest.edges.filter(edge => edge.source.startsWith("appset:") && edge.target.startsWith("app:"));
  const setOwners = forest.edges.filter(edge => edge.source.startsWith("app:") && edge.target.startsWith("appset:"));
  const usedSetKeys = new Set();
  for (const edge of [...setEdges, ...setOwners]) {
    const setId = edge.source.startsWith("appset:") ? edge.source : edge.target;
    const setKey = setId.slice(7);
    const appId = edge.source.startsWith("app:") ? edge.source : edge.target;
    const appKey = appId.slice(4);
    if (visibleKeys.has(appKey)) usedSetKeys.add(setKey);
  }
  for (const setKey of usedSetKeys) {
    const setNode = forest.applicationSets.get(setKey);
    if (!setNode) continue;
    const parentEdges = setOwners.filter(edge => edge.target === `appset:${setKey}` && visibleKeys.has(edge.source.slice(4)));
    const childEdges = setEdges.filter(edge => edge.source === `appset:${setKey}` && visibleKeys.has(edge.target.slice(4)));
    const childEdge = childEdges[0];
    const parentEdge = parentEdges[0];
    const parentNode = parentEdge ? nodes.find(node => node.id === parentEdge.source) : null;
    const childNode = childEdge ? nodes.find(node => node.id === childEdge.target) : null;
    const x = parentNode && childNode ? (parentNode.position.x + childNode.position.x) / 2 : (parentNode || childNode)?.position.x || 0;
    const y = parentNode && childNode ? (parentNode.position.y + childNode.position.y) / 2 : Math.max(90, (parentNode || childNode)?.position.y - 112 || 90);
    nodes.push({ id: setNode.id, type: "applicationset", position: { x, y }, data: { set: setNode, direction } });
    for (const ownerEdge of parentEdges) {
      if (nodes.some(node => node.id === ownerEdge.source)) edges.push({ id: ownerEdge.id, source: ownerEdge.source, target: setNode.id, type: "smoothstep", arrowHeadType: "arrowclosed", style: { stroke: "#8250df" }, data: { relation: "applicationset" } });
    }
    for (const generatedEdge of childEdges) {
      if (nodes.some(node => node.id === generatedEdge.target)) edges.push({ id: generatedEdge.id, source: setNode.id, target: generatedEdge.target, type: "smoothstep", arrowHeadType: "arrowclosed", style: { stroke: "#8250df" }, data: { relation: "applicationset" } });
    }
  }
  return { nodes, edges, visibleKeys };
}

module.exports = { layoutForest };
