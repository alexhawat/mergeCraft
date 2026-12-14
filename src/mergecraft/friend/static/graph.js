/**
 * The graph layer: pure model builders (`nodeModels`, `edgeModels`) and the DOM
 * renderer. Positions, sizes and path points come from the server's layout; this
 * module only turns them into elements and writes repository text with
 * `textContent`.
 */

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
    const details = [role, `chain ${chain || "empty"}`, ...extra].join(", ");
    models.push({
      id: agent.name,
      kind: "agent",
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
  const top = 216;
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
  const height = Number.parseFloat(button.style.height) || 0;
  return {
    x: left + width,
    y: top + Math.floor(height / 2),
  };
}

/**
 * Start a pointer connection from one agent's handle; drop on an agent button.
 */
function startConnect(event, sourceId, canvas, svg, handlers) {
  if (event.preventDefault) {
    event.preventDefault();
  }
  const start = connectAnchor(canvas, sourceId);
  if (!start) {
    return;
  }
  const preview = svgElement("path", "edge edge-preview");
  svg.appendChild(preview);
  const point = (pointerEvent) => {
    const rect =
      typeof canvas.getBoundingClientRect === "function"
        ? canvas.getBoundingClientRect()
        : { left: 0, top: 0 };
    return {
      x: Math.round(pointerEvent.clientX - rect.left),
      y: Math.round(pointerEvent.clientY - rect.top),
    };
  };
  const move = (moveEvent) => {
    const current = point(moveEvent);
    preview.setAttribute("d", `M ${start.x} ${start.y} L ${current.x} ${current.y}`);
  };
  const finish = (upEvent) => {
    if (typeof document.removeEventListener === "function") {
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", finish);
      document.removeEventListener("pointercancel", cancel);
    }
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
    if (!target) {
      return;
    }
    const targetId = target.getAttribute("data-node");
    if (targetId && targetId !== sourceId && handlers.connect) {
      handlers.connect(sourceId, targetId);
    }
  };
  const cancel = () => finish({ type: "pointercancel" });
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
  button.setAttribute("data-node", model.id);
  button.setAttribute("data-kind", model.kind);
  applyBoxStyle(button, model.box);
  button.appendChild(element("span", "node-title", model.title));
  for (const line of model.lines) {
    button.appendChild(element("span", "node-line", line));
  }
  button.addEventListener("click", () => handlers.select?.(model.id));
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

  ensureFitTools(mount, pane);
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
  mount.appendChild(canvas);

  const tools = element("div", "graph-tools");
  const fit = element("button", "graph-tool graph-tool-fit", "Fit");
  fit.type = "button";
  const reset = element("button", "graph-tool graph-tool-reset", "100%");
  reset.type = "button";
  tools.appendChild(fit);
  tools.appendChild(reset);
  mount.appendChild(tools);

  mount._layout = layout;
  ensureFitTools(mount, pane);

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
    container.appendChild(createGraphMount(container, layout, view, selectedId, handlers));
    return;
  }
  syncGraphMount(mount, layout, view, selectedId, handlers, container);
}
