/**
 * The graph layer: pure model builders (`nodeModels`, `edgeModels`) and the DOM
 * renderer. Positions, sizes and path points come from the server's layout; this
 * module only turns them into elements and writes repository text with
 * `textContent`.
 */

import { explain, workspaceShortcutAllowed } from "./widgets.js";
import { animateMotion, markEnter, motionAllowed, motionMs } from "./motion.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const MOUNT_ATTR = "data-graph-mount";

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) {
    node.className = className;
  }
  if (text !== undefined) {
    node.textContent = text;
  }
  return node;
}

function svgElement(tag, className) {
  const node = document.createElementNS(SVG_NS, tag);
  if (className) {
    node.setAttribute("class", className);
  }
  return node;
}

//: The words the graph uses for where an item comes from.
const ORIGIN_WORDS = {
  base: "base config",
  "my-ci": "my-ci",
  fixed: "fixed by my-ci",
};

function originLines(agent) {
  if (!agent.origin) {
    return [];
  }
  const lines = [];
  const origin = ORIGIN_WORDS[agent.origin];
  if (origin) {
    lines.push(origin);
  }
  for (const entry of agent.modelChain || []) {
    if (entry.credential === "stored") {
      lines.push("key stored");
    } else if (entry.credential === "missing") {
      const name = typeof entry.credentialName === "string" ? entry.credentialName.trim() : "";
      lines.push(name ? `key missing: ${name}` : "key missing");
    }
  }
  return lines;
}

function blockedSlots(agent, view) {
  const blocked = new Set();
  const prefix = `agents.${agent.name}.modelChain.`;
  for (const issue of view.issues || []) {
    if (issue.code !== "provider-not-api-key" || typeof issue.path !== "string") {
      continue;
    }
    if (issue.path.startsWith(prefix)) {
      blocked.add(issue.path.slice(prefix.length));
    }
  }
  return blocked;
}

/**
 * Return one plain model per stage and agent the layout gives a box.
 */
export function nodeModels(view, selectedId = null) {
  const layout = view.layout || { nodes: {} };
  const boxes = layout.nodes || {};
  const models = [];
  for (const stage of view.stages || []) {
    const box = boxes[stage.id];
    if (!box) {
      continue;
    }
    // The document keys a stage owns are listed in the inspector; on the card
    // they would be a third line the box has no room for.
    const lines = [stage.summary];
    models.push({
      id: stage.id,
      kind: "stage",
      box,
      title: stage.title,
      lines,
      label: `${stage.title} (stage): ${stage.summary}`,
      selected: stage.id === selectedId,
    });
  }
  for (const agent of view.agents || []) {
    const box = boxes[agent.name];
    if (!box) {
      continue;
    }
    const descriptor = agent.lens ? `lens: ${agent.lens}` : `role: ${agent.role}`;
    const lines = [descriptor];
    if (agent.reviewerLabel && agent.reviewerLabel !== agent.name) lines.unshift(agent.reviewerLabel);
    for (const entry of agent.modelChain || []) {
      lines.push(`${entry.slot} ${entry.slug}`);
    }
    if (agent.required) {
      lines.push("required");
    }
    if (!agent.explicit) {
      lines.push("implicit");
    }
    const extra = originLines(agent);
    if (extra.length) {
      if (agent.origin === "my-ci") {
        const timeout = agent.timeoutS ? agent.timeoutS + "s" : "default";
        const count = Math.max(0, (agent.modelChain || []).length - 1);
        extra.unshift(`${count} fallback${count === 1 ? "" : "s"} · timeout ${timeout}`);
        if (!agent.required) extra.push("optional");
      }
      const blocked = blockedSlots(agent, view);
      for (const entry of agent.modelChain || []) {
        if (blocked.has(String(entry.slot).replace(/^p/, "")) || blocked.has(entry.slot)) {
          extra.push("not usable with an API key");
        }
      }
      lines.push(...extra);
    }
    const chain = (agent.modelChain || []).map((entry) => entry.slug).join(", ");
    const role = agent.lens ? `lens ${agent.lens}` : `role ${agent.role}`;
    const details = [agent.reviewerLabel, role, `chain ${chain || "empty"}`, ...extra].filter(Boolean).join(", ");
    models.push({
      id: agent.name,
      kind: "agent",
      role: agent.role,
      box,
      title: agent.name,
      lines,
      label: `${agent.name}, ${details}`,
      selected: agent.name === selectedId,
    });
  }
  return models;
}

function edgeId(path, index) {
  if (path.from != null && path.to != null) {
    return `${path.from}|${path.to}|${path.kind || "flow"}`;
  }
  return `path-${index}`;
}

/**
 * Return one plain edge model per layout path: an SVG path string and its kind.
 */
export function edgeModels(view) {
  const paths = (view.layout && view.layout.paths) || [];
  return paths.map((path, index) => {
    const [first, ...rest] = path.points;
    const d = `M ${first[0]} ${first[1]}${rest
      .map(([x, y]) => ` L ${x} ${y}`)
      .join("")}`;
    return { id: edgeId(path, index), d, kind: path.kind };
  });
}

function rosterRegion(view) {
  const boxes = (view.layout && view.layout.nodes) || {};
  const agentBoxes = (view.agents || [])
    .map((agent) => boxes[agent.name])
    .filter((box) => box);
  if (!agentBoxes.length) {
    return null;
  }
  const left = Math.min(...agentBoxes.map((box) => box.x)) - 24;
  const right = Math.max(...agentBoxes.map((box) => box.x + box.w));
  const top = 216 + (view.layout.topGrowth || 0);
  const bottom = Math.max(...agentBoxes.map((box) => box.y + box.h));
  return { x: left, y: top, w: right - left + 48, h: bottom - top + 24 };
}

function connectAnchor(canvas, sourceId) {
  const button = canvas.querySelector(`[data-node="${sourceId}"]`);
  if (!button) {
    return null;
  }
  const left = Number.parseFloat(button.style.left) || 0;
  const top = Number.parseFloat(button.style.top) || 0;
  const width = Number.parseFloat(button.style.width) || 0;
  const height = button.offsetHeight || Number.parseFloat(button.style.height) || 0;
  return {
    x: left + width,
    y: top + Math.floor(height / 2),
  };
}

/**
 * Start a pointer connection from one agent's handle; drop on an agent button.
 */
function startConnect(event, sourceId, canvas, svg, handlers) {
  if (event.button !== undefined && event.button !== 0) return;
  event.preventDefault?.();
  const start = connectAnchor(canvas, sourceId);
  if (!start) {
    return;
  }
  const targets = handlers.connectionError
    ? [...canvas.querySelectorAll(".graph-node")].filter(
        (node) => !handlers.connectionError(sourceId, node.getAttribute("data-node")),
      )
    : [];
  for (const target of targets) target.classList.add("connection-target");
  const preview = svgElement("path", "edge edge-preview");
  svg.appendChild(preview);
  const point = (pointerEvent) => {
    const rect =
      typeof canvas.getBoundingClientRect === "function"
        ? canvas.getBoundingClientRect()
        : { left: 0, top: 0 };
    return {
      x: Math.round((pointerEvent.clientX - rect.left) / (handlers.presentation?.scale || 1)),
      y: Math.round((pointerEvent.clientY - rect.top) / (handlers.presentation?.scale || 1)),
    };
  };
  const move = (moveEvent) => {
    if (moveEvent.pointerId !== event.pointerId) return;
    const current = point(moveEvent);
    preview.setAttribute("d", `M ${start.x} ${start.y} L ${current.x} ${current.y}`);
  };
  const finish = (upEvent) => {
    if (upEvent.pointerId !== event.pointerId) return;
    if (typeof document.removeEventListener === "function") {
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", finish);
      document.removeEventListener("pointercancel", cancel);
    }
    for (const target of targets) target.classList.remove("connection-target");
    if (typeof preview.remove === "function") {
      preview.remove();
    }
    if (upEvent.type === "pointercancel") {
      return;
    }
    if (typeof document.elementFromPoint !== "function") {
      return;
    }
    let target = document.elementFromPoint(upEvent.clientX, upEvent.clientY);
    while (target && !(target.getAttribute && target.getAttribute("data-node"))) {
      target = target.parentElement;
    }
    if (!target || canvas.isConnected === false) {
      return;
    }
    const targetId = target.getAttribute("data-node");
    if (targetId && (targetId !== sourceId || handlers.connectionError) && handlers.connect) {
      handlers.connect(sourceId, targetId);
    }
  };
  const cancel = finish;
  if (typeof document.addEventListener === "function") {
    document.addEventListener("pointermove", move);
    document.addEventListener("pointerup", finish);
    document.addEventListener("pointercancel", cancel);
  }
}

function fitScale(container, width, height) {
  const availableWidth = container.clientWidth || width;
  const availableHeight = container.clientHeight || height;
  if (!availableWidth || !availableHeight) {
    return 1;
  }
  return Math.min(1, availableWidth / width, availableHeight / height);
}

function edgeMarker(endKind) {
  return `url(#edge-head-${endKind === "after" ? "after" : "flow"})`;
}

function graphEdgePaths(svg) {
  return [...svg.querySelectorAll("path")].filter((path) => path.getAttribute("data-edge"));
}

function ensureEdgeDefs(svg) {
  let defs = svg.querySelector("defs");
  if (defs) {
    return defs;
  }
  defs = svgElement("defs");
  for (const kind of ["flow", "after"]) {
    const marker = svgElement("marker", `edge-head edge-head-${kind}`);
    marker.setAttribute("id", `edge-head-${kind}`);
    marker.setAttribute("viewBox", "0 0 8 8");
    marker.setAttribute("refX", "7");
    marker.setAttribute("refY", "4");
    marker.setAttribute("markerWidth", "7");
    marker.setAttribute("markerHeight", "7");
    marker.setAttribute("orient", "auto");
    const head = svgElement("path");
    head.setAttribute("d", "M0 0 L8 4 L0 8 Z");
    marker.appendChild(head);
    defs.appendChild(marker);
  }
  if (svg.firstChild) {
    svg.insertBefore(defs, svg.firstChild);
  } else {
    svg.appendChild(defs);
  }
  return defs;
}

function applyBoxStyle(node, box) {
  node.style.left = `${box.x}px`;
  node.style.top = `${box.y}px`;
  node.style.width = `${box.w}px`;
  node.style.height = `${box.h}px`;
}

function syncNodeLines(button, model) {
  const title = button.querySelector(".node-title");
  if (title) {
    title.textContent = model.title;
  }
  const lines = button.querySelectorAll(".node-line");
  for (let index = 0; index < model.lines.length; index += 1) {
    if (lines[index]) {
      lines[index].textContent = model.lines[index];
    } else {
      button.appendChild(element("span", "node-line", model.lines[index]));
    }
  }
  for (let index = model.lines.length; index < lines.length; index += 1) {
    lines[index].remove();
  }
}

function nodeClass(model) {
  return `graph-node graph-node-${model.kind}${model.selected ? " selected" : ""}`;
}

function createNodeButton(model, canvas, svg, handlers) {
  const button = element("button", nodeClass(model));
  button.type = "button";
  button.setAttribute("aria-label", model.label);
  button.setAttribute("title", model.label);
  const roles = {
    reviewer: "Checks changes and reports findings.",
    verifier: "Checks the evidence for reported findings.",
    orchestrator: "Coordinates review work.",
    recall: "Retrieves relevant review history.",
    judge: "Evaluates the review evidence.",
    classifier: "Classifies changes to guide review.",
  };
  const purpose = model.role ? roles[model.role] || "Custom agent role." : "Inspect this stage.";
  explain(button, (model.role ? "role." + model.role : "stage." + model.id), model.title,
    { text: purpose });
  button.setAttribute("data-node", model.id);
  button.setAttribute("data-kind", model.kind);
  applyBoxStyle(button, model.box);
  button.appendChild(element("span", "node-title", model.title));
  for (const line of model.lines) {
    button.appendChild(element("span", "node-line", line));
  }
  button.addEventListener("click", (event) => {
    if (button._dragged && event.detail) return;
    handlers.select?.(model.id, event);
  });
  button.addEventListener("focus", () => handlers.focus?.(model.id));
  canvas.appendChild(button);
  if (model.kind === "agent") {
    const handle = element("button", "node-handle", "⇢");
    handle.type = "button";
    handle.setAttribute("data-handle-for", model.id);
    handle.setAttribute("aria-label", `Connect ${model.id} to another agent`);
    handle.setAttribute("title", `Drag to an agent that ${model.id} should run after`);
    handle.style.left = `${model.box.x + model.box.w - 18}px`;
    handle.style.top = `${model.box.y - 10}px`;
    handle.addEventListener("pointerdown", (event) =>
      startConnect(event, model.id, canvas, svg, handlers),
    );
    explain(handle, "graph.connect", "Connect " + model.id);
    canvas.appendChild(handle);
  }
  return button;
}

function clearEdgeDash(path) {
  path.style.strokeDasharray = "";
  path.style.strokeDashoffset = "";
}

function animateEdgeDraw(path) {
  if (!motionAllowed() || typeof path.getTotalLength !== "function") {
    return;
  }
  const length = path.getTotalLength();
  if (!length) {
    return;
  }
  path.style.strokeDasharray = String(length);
  path.style.strokeDashoffset = String(length);
  animateMotion(path, { strokeDashoffset: 0 }, { duration: motionMs("--motion-duration-medium", 220) });
}

function setEdgePath(path, d) {
  clearEdgeDash(path);
  path.setAttribute("d", d);
  if (motionAllowed()) {
    animateMotion(path, { opacity: 0.55 }, { duration: motionMs("--motion-duration-fast", 150) }).finished.then(
      () => {
        animateMotion(path, { opacity: 1 }, { duration: motionMs("--motion-duration-fast", 150) });
      },
    );
  }
}

function removeGraphNode(canvas, button) {
  const id = button.getAttribute("data-node");
  const handle = canvas.querySelector(`[data-handle-for="${id}"]`);
  const nodes = [button, handle].filter(Boolean);
  if (!motionAllowed()) {
    for (const node of nodes) {
      node.remove();
    }
    return;
  }
  for (const node of nodes) {
    animateMotion(node, { opacity: 0 }, { duration: motionMs("--motion-duration-fast", 150) }).finished.then(
      () => node.remove(),
    );
  }
}

function syncRoster(canvas, view) {
  const region = rosterRegion(view);
  let roster = canvas.querySelector(".roster-region");
  if (!region) {
    roster?.remove();
    return;
  }
  if (!roster) {
    roster = element("div", "roster-region");
    roster.appendChild(element("span", "roster-label", "Agent roster"));
    canvas.insertBefore(roster, canvas.firstChild);
  }
  roster.style.left = `${region.x}px`;
  roster.style.top = `${region.y}px`;
  roster.style.width = `${region.w}px`;
  roster.style.height = `${region.h}px`;
}

function ensureFitTools(mount, pane) {
  if (mount._fitTools) {
    return;
  }
  const canvas = mount.querySelector(".graph-canvas");
  const fit = mount.querySelector(".graph-tool-fit");
  const reset = mount.querySelector(".graph-tool-reset");
  if (!canvas || !fit || !reset) {
    return;
  }
  mount._fitTools = true;
  fit.addEventListener("click", () => {
    const current = mount._layout;
    if (!current) {
      return;
    }
    canvas.style.transform = `scale(${fitScale(pane, current.width, current.height)})`;
  });
  reset.addEventListener("click", () => {
    canvas.style.transform = "none";
  });
}

function syncGraphMount(mount, layout, view, selectedId, handlers, pane) {
  mount._layout = layout;
  const canvas = mount.querySelector(".graph-canvas");
  const svg = canvas.querySelector("svg");
  canvas.style.width = `${layout.width}px`;
  canvas.style.height = `${layout.height}px`;
  svg.setAttribute("width", String(layout.width));
  svg.setAttribute("height", String(layout.height));
  svg.setAttribute("viewBox", `0 0 ${layout.width} ${layout.height}`);
  ensureEdgeDefs(svg);

  syncRoster(canvas, view);

  const edges = edgeModels(view);
  const edgeById = new Map(edges.map((edge) => [edge.id, edge]));
  for (const path of graphEdgePaths(svg)) {
    const id = path.getAttribute("data-edge");
    const next = id ? edgeById.get(id) : null;
    if (!next) {
      if (!motionAllowed()) {
        path.remove();
      } else {
        animateMotion(path, { opacity: 0 }, { duration: motionMs("--motion-duration-fast", 150) }).finished.then(
          () => path.remove(),
        );
      }
      continue;
    }
    if (path.getAttribute("d") !== next.d) {
      setEdgePath(path, next.d);
    }
    path.setAttribute("class", `edge edge-${next.kind}`);
    path.setAttribute("marker-end", edgeMarker(next.kind));
    path.setAttribute("data-kind", next.kind);
    edgeById.delete(id);
  }
  for (const edge of edgeById.values()) {
    const path = svgElement("path", `edge edge-${edge.kind}`);
    path.setAttribute("d", edge.d);
    path.setAttribute("data-edge", edge.id);
    path.setAttribute("marker-end", edgeMarker(edge.kind));
    path.setAttribute("data-kind", edge.kind);
    if (motionAllowed()) {
      path.style.opacity = "0";
    }
    svg.appendChild(path);
    if (motionAllowed()) {
      animateMotion(path, { opacity: 1 }, { duration: motionMs("--motion-duration-fast", 150) });
    }
    animateEdgeDraw(path);
  }

  const models = nodeModels(view, selectedId);
  const modelById = new Map(models.map((model) => [model.id, model]));
  for (const button of [...canvas.querySelectorAll(".graph-node")]) {
    const id = button.getAttribute("data-node");
    const next = id ? modelById.get(id) : null;
    if (!next) {
      removeGraphNode(canvas, button);
      continue;
    }
    button.className = nodeClass(next);
    button.setAttribute("aria-label", next.label);
    button.setAttribute("title", next.label);
    syncNodeLines(button, next);
    const box = next.box;
    const moved =
      button.style.left !== `${box.x}px` ||
      button.style.top !== `${box.y}px` ||
      button.style.width !== `${box.w}px` ||
      button.style.height !== `${box.h}px`;
    if (moved && motionAllowed()) {
      animateMotion(
        button,
        { left: box.x, top: box.y, width: box.w, height: box.h },
        { duration: motionMs("--motion-duration-medium", 220) },
      );
      const handle = canvas.querySelector(`[data-handle-for="${id}"]`);
      if (handle) {
        animateMotion(
          handle,
          { left: box.x + box.w - 18, top: box.y - 10 },
          { duration: motionMs("--motion-duration-medium", 220) },
        );
      }
    } else {
      applyBoxStyle(button, box);
      const handle = canvas.querySelector(`[data-handle-for="${id}"]`);
      if (handle) {
        handle.style.left = `${box.x + box.w - 18}px`;
        handle.style.top = `${box.y - 10}px`;
      }
    }
    modelById.delete(id);
  }
  for (const model of modelById.values()) {
    const button = createNodeButton(model, canvas, svg, handlers);
    if (motionAllowed()) {
      button.style.opacity = "0";
      animateMotion(button, { opacity: 1 }, { duration: motionMs("--motion-duration-fast", 150) });
      const handle = canvas.querySelector(`[data-handle-for="${model.id}"]`);
      if (handle) {
        handle.style.opacity = "0";
        animateMotion(handle, { opacity: 1 }, { duration: motionMs("--motion-duration-fast", 150) });
      }
    }
    markEnter(button, "graph-node-enter");
  }

  if (!handlers.presentation) ensureFitTools(mount, pane);
}

function createGraphMount(pane, layout, view, selectedId, handlers) {
  const mount = element("div", "graph-mount");
  mount.setAttribute(MOUNT_ATTR, "");

  const canvas = element("div", "graph-canvas");
  canvas.style.width = `${layout.width}px`;
  canvas.style.height = `${layout.height}px`;
  canvas.style.transformOrigin = "top left";

  syncRoster(canvas, view);

  const svg = svgElement("svg", "graph-edges");
  svg.setAttribute("width", String(layout.width));
  svg.setAttribute("height", String(layout.height));
  svg.setAttribute("viewBox", `0 0 ${layout.width} ${layout.height}`);
  ensureEdgeDefs(svg);
  for (const edge of edgeModels(view)) {
    const path = svgElement("path", `edge edge-${edge.kind}`);
    path.setAttribute("d", edge.d);
    path.setAttribute("data-edge", edge.id);
    path.setAttribute("marker-end", edgeMarker(edge.kind));
    path.setAttribute("data-kind", edge.kind);
    svg.appendChild(path);
  }
  canvas.appendChild(svg);

  for (const model of nodeModels(view, selectedId)) {
    createNodeButton(model, canvas, svg, handlers);
  }
  if (handlers.presentation) {
    const viewport = element("div", "graph-viewport");
    viewport.tabIndex = 0;
    viewport.setAttribute("role", "region");
    viewport.setAttribute("aria-label", "Pipeline graph");
    viewport.appendChild(canvas);
    mount.appendChild(viewport);
  } else {
    mount.appendChild(canvas);
  }

  const tools = element("div", "graph-tools");
  const fit = element("button", "graph-tool graph-tool-fit", "Fit");
  fit.type = "button";
  const reset = element("button", "graph-tool graph-tool-reset", "100%");
  reset.type = "button";
  explain(fit, "graph.fit", "Fit");
  explain(reset, "graph.reset", "100%");
  tools.appendChild(fit);
  tools.appendChild(reset);
  mount.appendChild(tools);

  mount._layout = layout;
  if (!handlers.presentation) ensureFitTools(mount, pane);

  if (motionAllowed()) {
    for (const path of graphEdgePaths(svg)) {
      animateEdgeDraw(path);
    }
    for (const button of canvas.querySelectorAll(".graph-node")) {
      markEnter(button, "graph-node-enter");
    }
  }
  return mount;
}

/**
 * Draw the graph into *container* and call *handlers.select* when a node is chosen.
 */
export function renderGraph(container, view, selectedId, handlers = {}) {
  const layout = view.layout;
  if (!layout) {
    container.replaceChildren();
    return;
  }
  const mount = container.querySelector(`[${MOUNT_ATTR}]`);
  if (!mount) {
    container.replaceChildren();
    const created = createGraphMount(container, layout, view, selectedId, handlers);
    container.appendChild(created);
    if (handlers.presentation) hostedTools(container, created, view, selectedId, handlers);
    return;
  }
  syncGraphMount(mount, layout, view, selectedId, handlers, container);
}

/**
 * Preserve the server's horizontal lanes. Wrapped cards and manual spacing push
 * later cards in the same column down. Extend the existing right-angle routes
 * to the new ports, keeping the cross-column corridor below the last card.
 */
export function reflowCards(view, heights, offsets) {
  const { layout } = view;
  const nodes = Object.fromEntries(
    Object.entries(layout.nodes).map(([id, box]) => [
      id, { ...box, h: Math.max(box.h, heights.get(id) || 0) },
    ]),
  );
  const agents = (view.agents || []).map((agent) => agent.name).filter((id) => nodes[id]);
  const stages = (view.stages || []).map((stage) => stage.id).filter((id) => nodes[id]);
  const terminal = (id) => id === "publish" || id === "verdict";
  const topGrowth = Math.max(0, ...stages.filter((id) => !terminal(id))
    .map((id) => nodes[id].h - layout.nodes[id].h));
  const columns = new Map();
  let bottomGrowth = topGrowth;
  for (const id of agents.sort((a, b) => nodes[a].y - nodes[b].y)) {
    const box = nodes[id];
    const delta = (columns.get(box.x) ?? topGrowth) + (offsets.get(id) || 0);
    box.y += delta;
    const growth = delta + box.h - layout.nodes[id].h;
    columns.set(box.x, growth);
    bottomGrowth = Math.max(bottomGrowth, growth);
  }
  for (const id of stages.filter(terminal)) nodes[id].y += bottomGrowth;
  const paths = (layout.paths || []).map((path) => {
    const points = path.points.map(([x, y]) => [x, y]);
    const last = points.length - 1;
    const start = nodes[path.from];
    const end = nodes[path.to];
    const center = (box) => box.y + Math.floor(box.h / 2);
    if (start && points[0][0] === points[1][0]) {
      points[0][1] = start.y + start.h;
      points[1][1] += topGrowth;
      points[2][1] += topGrowth;
    } else if (start) {
      points[0][1] = center(start);
      if (last > 1) points[1][1] = center(start);
    }
    if (end && points[last][0] === points[last - 1][0]) {
      points[last][1] = end.y;
    } else if (end) {
      points[last][1] = center(end);
      if (last > 1) points[last - 1][1] = center(end);
    }
    if (last === 5) {
      points[2][1] += bottomGrowth;
      points[3][1] += bottomGrowth;
    }
    return { ...path, points };
  });
  // Publish can sit left of x=0 on a one-column run. Translate the entire
  // drawing, including its ports, so that native scrolling reaches it.
  const boxes = Object.values(nodes);
  const points = paths.flatMap((path) => path.points);
  const shift = Math.max(0, ...boxes.map((b) => 24 - b.x), ...points.map(([x]) => 12 - x));
  for (const box of boxes) box.x += shift;
  for (const point of points) point[0] += shift;
  const width = Math.max(layout.width + shift, ...boxes.map((b) => b.x + b.w + 24),
    ...points.map(([x]) => x + 12));
  const height = Math.max(layout.height, ...boxes.map((b) => b.y + b.h + 48),
    ...points.map(([, y]) => y + 12));
  return { ...layout, nodes, paths, width, height, topGrowth };
}

// The SVG paths remain the source of geometry. Wide transparent strokes
// follow the visible lines through zoom, reflow and manual repositioning.
function edgeControls(svg, paths, buttons, edges, handlers) {
  const highlight = (id) => {
    for (const [direction, source, target] of [
      ["upstream", "to", "from"], ["downstream", "from", "to"],
    ]) {
      const reached = new Set(id ? [id] : []);
      for (const current of reached) {
        for (const edge of edges) {
          if (edge[source] === current && edge[target]) reached.add(edge[target]);
        }
      }
      edges.forEach((edge, index) => {
        paths[index].classList.toggle("path-" + direction, reached.has(edge[source]));
      });
    }
  };
  for (const button of buttons) {
    const show = () => highlight(button.getAttribute("data-node"));
    button.addEventListener("mouseenter", show);
    button.addEventListener("focus", show);
    button.addEventListener("mouseleave", () => highlight(document.activeElement?.getAttribute("data-node")));
    button.addEventListener("blur", () => highlight(null));
  }
  return edges.map((edge, index) => {
    const hit = svgElement("path", "edge-hit edge-hit-" + edge.kind);
    const title = svgElement("title");
    title.textContent = edgeLabel(edge);
    hit.appendChild(title);
    hit.setAttribute("d", paths[index].getAttribute("d"));
    hit.addEventListener("mouseenter", () => paths[index].classList.add("edge-hover"));
    hit.addEventListener("mouseleave", () => paths[index].classList.remove("edge-hover"));
    const inspect = (event) => {
      event.preventDefault();
      handlers.edgeMenu(edge, buttons.find((node) => node.getAttribute("data-node") === edge.to));
    };
    hit.addEventListener("click", inspect);
    hit.addEventListener("contextmenu", inspect);
    svg.appendChild(hit);
    return hit;
  });
}

export function edgeLabel(edge) {
  return edge.kind === "after" ? edge.to + " runs after " + edge.from
    : edge.from + " → " + edge.to + " (fixed flow)";
}

function hostedTools(pane, mount, view, selected, handlers) {
  const presentation = handlers.presentation;
  const viewport = mount.querySelector(".graph-viewport");
  const canvas = mount.querySelector(".graph-canvas");
  const tools = mount.querySelector(".graph-tools");
  const svg = canvas.querySelector("svg");
  const buttons = [...canvas.querySelectorAll(".graph-node")];
  const handles = new Map([...canvas.querySelectorAll(".node-handle")]
    .map((handle) => [handle.getAttribute("data-handle-for"), handle]));
  const menus = new Map();
  const paths = graphEdgePaths(svg);
  const edges = view.layout.paths || [];
  const hits = handlers.edgeMenu ? edgeControls(svg, paths, buttons, edges, handlers) : [];
  const zoom = (scale) => {
    presentation.scale = scale;
    canvas.style.zoom = String(scale);
  };
  const position = () => {
    // At small scales keep titles and warning counts legible. The full
    // accessible name, Find and the 100% view always use the complete card.
    const measure = (compact) => {
      canvas.classList.toggle("graph-compact", compact);
      const heights = new Map(buttons.map((button) => [
        button.getAttribute("data-node"), button.offsetHeight,
      ]));
      return reflowCards(view, heights, presentation.offsets);
    };
    const compact = presentation.fit
      ? fitScale(viewport, view.layout.width, view.layout.height) < 0.8
      : presentation.scale < 0.8;
    let layout = measure(compact);
    if (presentation.fit && !compact && fitScale(viewport, layout.width, layout.height) < 0.8) {
      layout = measure(true);
    }
    mount._layout = layout;
    canvas.style.width = layout.width + "px";
    svg.setAttribute("width", String(layout.width));
    canvas.style.height = layout.height + "px";
    svg.setAttribute("height", String(layout.height));
    svg.setAttribute("viewBox", `0 0 ${layout.width} ${layout.height}`);
    const adjusted = { ...view, layout };
    syncRoster(canvas, adjusted);
    edgeModels(adjusted).forEach((edge, index) => {
      const path = paths[index];
      path.setAttribute("d", edge.d);
      hits[index]?.setAttribute("d", edge.d);
      const { from, to } = layout.paths[index];
      path.classList.toggle("edge-selected", Boolean(selected && [from, to].includes(selected)));
    });
    for (const button of buttons) {
      const id = button.getAttribute("data-node");
      const box = layout.nodes[id];
      button.style.left = box.x + "px";
      button.style.top = box.y + "px";
      const actions = menus.get(id);
      actions.style.left = box.x + 2 + "px";
      actions.style.top = box.y + 2 + "px";
      const handle = handles.get(id);
      if (handle) {
        handle.style.left = box.x + box.w - 34 + "px";
        handle.style.top = box.y + 2 + "px";
      }
    }
    if (presentation.fit) {
      zoom(Math.max(0.5, fitScale(viewport, layout.width, layout.height)));
    }
  };
  const reveal = (card) => {
    card.focus();
    card.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  };
  const tool = (id, label, action, text) => {
    const button = element("button", "graph-tool graph-tool-" + id, label);
    button.type = "button";
    button.addEventListener("click", action);
    explain(button, "graph." + id, label, { text });
    tools.appendChild(button);
  };
  const search = element("input", "graph-tool-find");
  search.type = "search";
  search.placeholder = "Find a card";
  search.setAttribute("aria-label", "Find a card");
  const find = () => {
    const query = search.value.trim().toLowerCase();
    const card = buttons.find((node) => node.getAttribute("aria-label").toLowerCase().includes(query));
    if (card) reveal(card);
    else {
      search.setCustomValidity("No matching cards");
      search.reportValidity();
    }
  };
  search.addEventListener("input", () => search.setCustomValidity(""));
  search.addEventListener("keydown", (event) => {
    if (event.key === "Enter") find();
  });
  explain(search, "graph.find", "Find a card");
  tools.appendChild(search);
  tool("search", "Find", find);
  const current = buttons.find((node) => node.getAttribute("data-node") === selected);
  if (current) tool("reveal", "Reveal selection", () => reveal(current));
  for (const [id, label, step] of [["in", "Zoom in", 0.25], ["out", "Zoom out", -0.25]]) {
    tool(id, label, () => {
      presentation.fit = false;
      zoom(Math.min(3, Math.max(0.5, (presentation.scale || 1) + step)));
      position();
    });
  }
  mount.querySelector(".graph-tool-fit").addEventListener("click", () => {
    presentation.fit = true;
    position();
    viewport.scrollTo?.(0, 0);
  });
  mount.querySelector(".graph-tool-reset").addEventListener("click", () => {
    presentation.fit = false;
    zoom(1);
    position();
  });
  if (handlers.dependencies) {
    tool("dependencies", "Dependencies", (event) => handlers.dependencies(edges, event.currentTarget),
      "Inspect arrows or edit dependencies. A → B means B runs after A.");
  }
  tool("layout", "Auto-layout", () => {
    presentation.offsets.clear();
    position();
  });
  const expand = element("button", "graph-tool", "Expand graph");
  expand.type = "button";
  expand.setAttribute("aria-pressed", "false");
  const full = (on) => {
    if (on === pane.classList.contains("graph-full")) return;
    if (on && pane.showPopover) {
      pane.popover = "manual";
      pane.showPopover();
    } else if (!on && pane.hidePopover) {
      pane.hidePopover();
      pane.removeAttribute("popover");
    }
    pane.classList.toggle("graph-full", on);
    handlers.workspace?.(on ? "expand" : "restore");
    expand.focus();
    expand.setAttribute("aria-pressed", String(on));
    expand.textContent = on ? "Exit expanded graph" : "Expand graph";
  };
  expand.addEventListener("click", () => full(!pane.classList.contains("graph-full")));
  pane.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || event.ctrlKey || event.metaKey ||
        !workspaceShortcutAllowed(event)) return;
    full(false);
  });
  explain(expand, "graph.expand", "Expand graph");
  tools.appendChild(expand);
  for (const node of buttons) {
    const id = node.getAttribute("data-node");
    const warnings = [...node.querySelectorAll(".node-line")].filter((line) =>
      line.textContent.startsWith("key missing") || line.textContent === "not usable with an API key");
    if (warnings.length) {
      const badge = element("span", "node-warning", warnings.length === 1 ? "1 warning" : warnings.length + " warnings");
      node.appendChild(badge);
    }
    node.style.minHeight = node.style.height;
    node.style.height = "auto";
    node.setAttribute("aria-pressed", String(id === selected));
    const edit = (event) => {
      event.preventDefault?.();
      handlers.expand(id);
    };
    const menu = (event) => {
      event.preventDefault?.();
      handlers.menu?.(id, node, () => {
        presentation.offsets.delete(id);
        position();
      });
    };
    const actions = element("button", "node-actions", "⋯");
    actions.type = "button";
    actions.setAttribute("data-actions-for", id);
    actions.setAttribute("aria-label", "Actions for " + id);
    actions.setAttribute("aria-haspopup", "menu");
    explain(actions, "graph.actions", "Card actions", { text: "Open card actions (Shift+F10)." });
    actions.addEventListener("click", menu);
    canvas.appendChild(actions);
    menus.set(id, actions);
    node.addEventListener("contextmenu", menu);
    node.addEventListener("dblclick", edit);
    const handle = handles.get(id);
    node.setAttribute("aria-keyshortcuts", handle
      ? "F2 Shift+F10 Alt+ArrowUp Alt+ArrowDown" : "F2 Shift+F10");
    node.addEventListener("keydown", (event) => {
      if (event.key === "F2") return edit(event);
      if (event.shiftKey && event.key === "F10") return menu(event);
      if (!handle || !event.altKey || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
      event.preventDefault();
      move((presentation.offsets.get(id) || 0) + (event.key === "ArrowDown" ? 32 : -32));
    });
    if (!handle) continue;
    handle.addEventListener("click", (event) => {
      if (event.detail === 0) edit(event);
    });
    const move = (offset) => {
      presentation.offsets.set(id, Math.max(0, Math.min(800, offset)));
      position();
    };
    node.addEventListener("pointerdown", (event) => {
      node._dragged = false;
      if (event.button !== 0 || event.pointerType === "touch") return;
      const start = presentation.offsets.get(id) || 0;
      const drag = (next) => {
        if (next.pointerId !== event.pointerId) return;
        const dy = next.clientY - event.clientY;
        if (Math.abs(dy) > 4) {
          node._dragged = true;
          node.setPointerCapture(event.pointerId);
          move(start + Math.round(dy / (presentation.scale || 1)));
        }
      };
      const end = () => {
        document.removeEventListener("pointermove", drag);
        document.removeEventListener("pointerup", end);
        document.removeEventListener("pointercancel", end);
      };
      document.addEventListener("pointermove", drag);
      document.addEventListener("pointerup", end);
      document.addEventListener("pointercancel", end);
    });
  }
  zoom(presentation.scale || 1);
  if (typeof ResizeObserver !== "undefined") {
    requestAnimationFrame(() => {
      if (!mount.isConnected) return;
      position();
      if (current && current === document.activeElement) reveal(current);
    });
    document.fonts?.ready.then(() => {
      if (mount.isConnected) position();
    });
    const observer = new ResizeObserver(() => {
      if (!mount.isConnected) {
        observer.disconnect();
        if (pane.classList.contains("graph-full")) handlers.workspace?.("restore");
        return;
      }
      position();
    });
    for (const button of buttons) observer.observe(button);
    observer.observe(viewport);
    observer.observe(tools);
  }
}
