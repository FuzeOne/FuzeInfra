const APP_GROUP = "argoproj.io";
const DEFAULT_PROJECT = "default";

function parseTrackingParent(application) {
  const trackingId = application?.metadata?.annotations?.["argocd.argoproj.io/tracking-id"];
  if (typeof trackingId !== "string") return null;
  const match = trackingId.match(/^([^:]+):argoproj\.io\/Application:([^/]+)\/(.+)$/);
  return match ? { name: match[1], namespace: application?.metadata?.namespace || "argocd", evidence: "tracking-id" } : null;
}

function buildApplicationForest(applications, options = {}) {
  const namespace = options.applicationNamespace || "argocd";
  const expectedRootNames = new Set(options.expectedRootNames || []);
  const apps = new Map();
  for (const app of applications || []) {
    const name = app?.metadata?.name;
    if (name) apps.set(`${app.metadata.namespace || namespace}/${name}`, app);
  }

  const appNodes = new Map();
  const projectNodes = new Map();
  const applicationSetNodes = new Map();
  const projectOwners = new Map();
  const ownership = new Map();
  const applicationSetEdges = [];
  const violations = [];
  const addParent = (childKey, parentKey, evidence) => {
    if (!ownership.has(childKey)) ownership.set(childKey, []);
    const parents = ownership.get(childKey);
    if (!parents.some(item => item.parentKey === parentKey)) parents.push({ parentKey, evidence: [evidence] });
    else parents.find(item => item.parentKey === parentKey).evidence.push(evidence);
  };

  for (const [key, app] of apps) {
    const meta = app.metadata || {};
    const status = app.status || {};
    const project = app.spec?.project || "(unspecified)";
    appNodes.set(key, {
      id: `app:${key}`,
      type: "application",
      key,
      name: meta.name,
      namespace: meta.namespace || namespace,
      project,
      health: status.health?.status || "Unknown",
      sync: status.sync?.status || "Unknown",
      syncRevision: status.sync?.revision || "",
      source: app.spec?.source || null,
      sources: app.spec?.sources || [],
      destination: app.spec?.destination || {},
      directDescendants: 0,
      totalDescendants: 0,
      resourceCount: (status.resources || []).length,
      application: app,
      parentKeys: [],
      children: [],
    });

    const projectKey = `project:${project}`;
    if (project !== "(unspecified)") {
      if (!projectNodes.has(projectKey)) projectNodes.set(projectKey, { id: projectKey, type: "project", key: project, name: project, visible: false });
      if (project === DEFAULT_PROJECT) {
        violations.push({ type: "default-project", severity: "warning", nodeKey: key, verified: true, message: `${meta.name} uses the default AppProject` });
      }
    }

    const trackedParent = parseTrackingParent(app);
    if (trackedParent) addParent(key, `${trackedParent.namespace}/${trackedParent.name}`, trackedParent.evidence);

    const ownerReferences = meta.ownerReferences || [];
    for (const owner of ownerReferences) {
      if (owner.kind === "ApplicationSet") {
        applicationSetEdges.push({ childKey: key, ownerName: owner.name, namespace: meta.namespace || namespace, evidence: "ownerReference" });
      } else if (owner.kind === "Application" && owner.apiVersion === "argoproj.io/v1alpha1") {
        addParent(key, `${meta.namespace || namespace}/${owner.name}`, "ownerReference");
      }
    }

    for (const resource of status.resources || []) {
      if (resource.kind === "Application" && (resource.group || APP_GROUP) === APP_GROUP) {
        addParent(`${resource.namespace || namespace}/${resource.name}`, key, "parent-managed-resource-inventory");
      }
      if (resource.kind === "AppProject" && resource.group === APP_GROUP) {
        const projectName = resource.name;
        if (!projectOwners.has(projectName)) projectOwners.set(projectName, []);
        if (!projectOwners.get(projectName).includes(key)) projectOwners.get(projectName).push(key);
      }
      if (resource.kind === "ApplicationSet" && resource.group === APP_GROUP) {
        applicationSetEdges.push({ parentKey: key, ownerName: resource.name, namespace: resource.namespace || namespace, evidence: "parent-managed-resource-inventory" });
      }
    }
  }

  for (const project of options.appProjects || []) {
    const name = project?.metadata?.name;
    if (!name) continue;
    const key = `project:${name}`;
    projectNodes.set(key, { id: key, type: "project", key: name, name, visible: true, project });
  }

  for (const set of options.applicationSets || []) {
    const meta = set.metadata || {};
    if (!meta.name) continue;
    const key = `${meta.namespace || namespace}/${meta.name}`;
    applicationSetNodes.set(key, {
      id: `appset:${key}`,
      type: "applicationset",
      key,
      name: meta.name,
      namespace: meta.namespace || namespace,
      project: set.spec?.template?.spec?.project || "(in template)",
    });
    for (const owner of meta.ownerReferences || []) {
      if (owner.kind === "Application" && owner.apiVersion === "argoproj.io/v1alpha1") {
        applicationSetEdges.push({ parentKey: `${meta.namespace || namespace}/${owner.name}`, ownerName: meta.name, namespace: meta.namespace || namespace, evidence: "ownerReference" });
      }
    }
  }

  const edges = [];
  for (const [childKey, parents] of ownership) {
    const child = appNodes.get(childKey);
    if (!child) {
      for (const parent of parents) if (appNodes.has(parent.parentKey)) violations.push({ type: "unverified-child", severity: "info", nodeKey: parent.parentKey, verified: false, message: `Application ${childKey} is referenced by ${appNodes.get(parent.parentKey).name} but is not visible to this account` });
      continue;
    }
    child.parentKeys = parents.map(item => item.parentKey);
    for (const parent of parents) {
      if (appNodes.has(parent.parentKey)) {
        const parentNode = appNodes.get(parent.parentKey);
        parentNode.children.push(childKey);
        edges.push({ id: `owns:${parent.parentKey}->${childKey}`, source: `app:${parent.parentKey}`, target: `app:${childKey}`, type: "ownership", evidence: parent.evidence });
      } else {
        violations.push({ type: "unverified-parent", severity: "info", nodeKey: childKey, verified: false, message: `Parent ${parent.parentKey} is not visible to this account; ownership may be missing or RBAC-limited` });
      }
    }
    if (parents.length > 1) violations.push({ type: "multiple-parents", severity: "critical", nodeKey: childKey, verified: true, message: `${child.name} has ${parents.length} distinct ownership parents` });
  }

  for (const node of appNodes.values()) {
    node.directDescendants = node.children.length;
    const projectKey = `project:${node.project}`;
    if (projectNodes.has(projectKey)) edges.push({ id: `uses:${projectKey}->${node.key}`, source: projectKey, target: node.id, type: "project" });
    if (projectNodes.has(projectKey) && !projectNodes.get(projectKey).visible) {
      violations.push({ type: "unverified-project", severity: "info", nodeKey: node.key, verified: false, message: `AppProject ${node.project} is referenced by ${node.name} but is not visible to this account` });
    }
  }

  for (const [projectName, owners] of projectOwners) {
    const projectKey = `project:${projectName}`;
    if (!projectNodes.has(projectKey)) projectNodes.set(projectKey, { id: projectKey, type: "project", key: projectName, name: projectName, visible: false });
    for (const ownerKey of owners) {
      if (appNodes.has(ownerKey)) edges.push({ id: `manages:${ownerKey}->${projectName}`, source: `app:${ownerKey}`, target: projectKey, type: "project-management" });
    }
    if (owners.length > 1) violations.push({ type: "conflicting-project-owners", severity: "critical", nodeKey: owners[0], verified: true, message: `AppProject ${projectName} is listed as managed by ${owners.length} Applications` });
  }

  const ownersBySet = new Map();
  const childrenBySet = new Map();
  const setReferencedChildren = new Set();
  for (const edge of applicationSetEdges) {
    const key = `${edge.namespace}/${edge.ownerName}`;
    if (!applicationSetNodes.has(key)) {
      violations.push({ type: "unverified-appset", severity: "info", nodeKey: edge.childKey || edge.parentKey, verified: false, message: `ApplicationSet ${key} is referenced but is not visible in the ApplicationSet API response` });
    }
    if (edge.parentKey) {
      if (!ownersBySet.has(key)) ownersBySet.set(key, new Set());
      ownersBySet.get(key).add(edge.parentKey);
    }
    if (edge.childKey) {
      setReferencedChildren.add(edge.childKey);
      if (!childrenBySet.has(key)) childrenBySet.set(key, new Set());
      childrenBySet.get(key).add(edge.childKey);
    }
  }
  for (const [key, childKeys] of childrenBySet) {
    for (const childKey of childKeys) {
      if (!appNodes.has(childKey)) continue;
      if (applicationSetNodes.has(key)) edges.push({ id: `generates:${key}->${childKey}`, source: `appset:${key}`, target: `app:${childKey}`, type: "ownership", evidence: ["ownerReference"] });
      for (const parentKey of ownersBySet.get(key) || []) {
        if (!appNodes.has(parentKey)) continue;
        addParent(childKey, parentKey, "applicationset-parent-chain");
        const parent = appNodes.get(parentKey);
        const child = appNodes.get(childKey);
        if (!parent.children.includes(childKey)) parent.children.push(childKey);
        if (!child.parentKeys.includes(parentKey)) child.parentKeys.push(parentKey);
        edges.push({ id: `appset-chain:${parentKey}->${childKey}`, source: `app:${parentKey}`, target: `app:${childKey}`, type: "hierarchy", evidence: ["parent-managed-resource-inventory", "ownerReference"] });
        if (applicationSetNodes.has(key)) edges.push({ id: `appset-owner:${parentKey}->${key}`, source: `app:${parentKey}`, target: `appset:${key}`, type: "ownership", evidence: ["parent-managed-resource-inventory"] });
      }
    }
  }

  for (const node of appNodes.values()) {
    const hasAppParent = node.parentKeys.some(parent => appNodes.has(parent));
    if (!hasAppParent && !setReferencedChildren.has(node.key) && expectedRootNames.size && !expectedRootNames.has(node.name)) {
      violations.push({ type: "unexpected-root", severity: "warning", nodeKey: node.key, verified: true, message: `${node.name} has no visible Application or ApplicationSet parent` });
    }
  }

  const cycleNodes = findCycleNodes(appNodes);
  for (const key of cycleNodes) violations.push({ type: "cycle", severity: "critical", nodeKey: key, verified: true, message: `Application ownership cycle includes ${appNodes.get(key)?.name || key}` });

  const rootKeys = [...appNodes.keys()].filter(key => !(ownership.get(key) || []).some(parent => appNodes.has(parent.parentKey)));
  const descendantKeys = key => {
    const result = new Set();
    const visit = current => {
      for (const child of appNodes.get(current)?.children || []) {
        if (child === key || result.has(child)) continue;
        result.add(child);
        visit(child);
      }
    };
    visit(key);
    return result;
  };
  for (const [key, node] of appNodes) {
    const descendants = descendantKeys(key);
    node.directDescendants = node.children.length;
    node.totalDescendants = descendants.size;
    const children = [...descendants].map(child => appNodes.get(child)).filter(Boolean);
    node.descendantStatus = {
      healthy: children.filter(child => child.health === "Healthy" && child.sync === "Synced").length,
      degraded: children.filter(child => child.health === "Degraded").length,
      outOfSync: children.filter(child => child.sync === "OutOfSync").length,
      problematic: children.filter(child => child.health === "Degraded" || child.sync === "OutOfSync").length,
      unknown: children.filter(child => child.health === "Unknown" || child.sync === "Unknown").length,
    };
  }

  const privilegedOwners = options.privilegedProjectOwners || {};
  const projectManagerNames = new Set(options.projectManagerNames || []);
  for (const [key, node] of appNodes) {
    const expectedOwner = privilegedOwners[node.project];
    if (expectedOwner && node.name !== expectedOwner) {
      violations.push({ type: "privileged-project-usage", severity: "critical", nodeKey: key, verified: true, message: `${node.name} uses privileged project ${node.project}; expected root is ${expectedOwner}` });
    }
  }
  for (const [projectName, owners] of projectOwners) {
    const expectedOwner = privilegedOwners[projectName];
    if (expectedOwner && owners.some(owner => appNodes.get(owner)?.name !== expectedOwner)) {
      violations.push({ type: "unauthorized-project-manager", severity: "critical", nodeKey: owners[0], verified: true, message: `AppProject ${projectName} is managed by an Application other than ${expectedOwner}` });
    }
    if (projectManagerNames.size && owners.some(owner => !projectManagerNames.has(appNodes.get(owner)?.name))) {
      violations.push({ type: "unauthorized-project-manager", severity: "critical", nodeKey: owners.find(owner => !projectManagerNames.has(appNodes.get(owner)?.name)), verified: true, message: `AppProject ${projectName} is managed by an Application outside the authorized root set` });
    }
    if (owners.length > 1 && !violations.some(item => item.type === "conflicting-project-owners" && item.message.includes(projectName))) {
      violations.push({ type: "conflicting-project-owners", severity: "critical", nodeKey: owners[0], verified: true, message: `AppProject ${projectName} is listed as managed by ${owners.length} Applications` });
    }
  }

  const rootsForApp = key => {
    const found = new Set();
    const visiting = new Set();
    const visit = current => {
      if (visiting.has(current)) return;
      visiting.add(current);
      const appParents = (ownership.get(current) || []).map(item => item.parentKey).filter(parent => appNodes.has(parent));
      const setParents = edges.filter(edge => edge.source.startsWith("appset:") && edge.target === `app:${current}`).map(edge => edge.source.slice(7));
      if (!appParents.length && !setParents.length && rootKeys.includes(current)) found.add(current);
      for (const parent of appParents) visit(parent);
      for (const setKey of setParents) {
        const owner = edges.find(edge => edge.target === `appset:${setKey}` && edge.source.startsWith("app:"));
        if (owner) visit(owner.source.slice(4));
      }
      visiting.delete(current);
    };
    visit(key);
    return found;
  };
  for (const [key, node] of appNodes) {
    const roots = rootsForApp(key);
    if (roots.size > 1) violations.push({ type: "cross-root-ownership", severity: "critical", nodeKey: key, verified: true, message: `${node.name} is reachable from ${roots.size} distinct root Applications` });
  }

  return { apps: appNodes, projects: projectNodes, applicationSets: applicationSetNodes, edges, roots: rootKeys, violations };
}

function findCycleNodes(nodes) {
  const visiting = new Set();
  const visited = new Set();
  const cycles = new Set();
  const stack = [];
  function visit(key) {
    if (visiting.has(key)) {
      const start = stack.indexOf(key);
      for (const item of stack.slice(start)) cycles.add(item);
      return;
    }
    if (visited.has(key)) return;
    visiting.add(key);
    stack.push(key);
    for (const child of nodes.get(key)?.children || []) visit(child);
    stack.pop();
    visiting.delete(key);
    visited.add(key);
  }
  for (const key of nodes.keys()) visit(key);
  return cycles;
}

function selectSubtree(forest, selectedKey) {
  if (!selectedKey || !forest.apps.has(selectedKey)) return new Set(forest.apps.keys());
  const result = new Set();
  const visit = key => {
    if (result.has(key)) return;
    result.add(key);
    for (const child of forest.apps.get(key)?.children || []) visit(child);
  };
  visit(selectedKey);
  return result;
}

function ancestry(forest, key) {
  const chain = [];
  const seen = new Set();
  let current = key;
  while (current && !seen.has(current)) {
    seen.add(current);
    chain.unshift(current);
    current = forest.apps.get(current)?.parentKeys?.find(parent => forest.apps.has(parent));
  }
  return chain;
}

module.exports = { buildApplicationForest, selectSubtree, ancestry, findCycleNodes };
