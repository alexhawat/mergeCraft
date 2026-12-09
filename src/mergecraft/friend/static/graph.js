/**
 * The graph layer: pure model builders (`nodeModels`, `edgeModels`) and the DOM
 * renderer. Positions, sizes and path points come from the server's layout; this
 * module only turns them into elements and writes repository text with
 * `textContent`.
 */

const SVG_NS = "http://www.w3.org/2000/svg";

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

/**
 * Return one plain edge model per layout path: an SVG path string and its kind.
 */
export function edgeModels(view) {
  const paths = (view.layout && view.layout.paths) || [];
  return paths.map((path) => {
    const [first, ...rest] = path.points;
    const d = `M ${first[0]} ${first[1]}${rest
      .map(([x, y]) => ` L ${x} ${y}`)
      .join("")}`;
    return { d, kind: path.kind };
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

/**
 * Start a pointer connection from one agent's handle; drop on an agent button.
 */
function startConnect(event, model, canvas, svg, handlers) {
  if (event.preventDefault) {
    event.preventDefault();
  }
  const preview = svgElement("path", "edge edge-preview");
  svg.appendChild(preview);
  const start = {
    x: model.box.x + model.box.w,
    y: model.box.y + Math.floor(model.box.h / 2),
  };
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
    if (targetId && targetId !== model.id && handlers.connect) {
      handlers.connect(model.id, targetId);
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

/**
 * Draw the graph into *container* and call *handlers.select* when a node is chosen.
 */
export function renderGraph(container, view, selectedId, handlers = {}) {
  const layout = view.layout;
  const canvas = element("div", "graph-canvas");
  canvas.style.width = `${layout.width}px`;
  canvas.style.height = `${layout.height}px`;

  const region = rosterRegion(view);
  if (region) {
    const roster = element("div", "roster-region");
    roster.style.left = `${region.x}px`;
    roster.style.top = `${region.y}px`;
    roster.style.width = `${region.w}px`;
    roster.style.height = `${region.h}px`;
    roster.appendChild(element("span", "roster-label", "Agent roster"));
    canvas.appendChild(roster);
  }

  const svg = svgElement("svg", "graph-edges");
  svg.setAttribute("width", String(layout.width));
  svg.setAttribute("height", String(layout.height));
  svg.setAttribute("viewBox", `0 0 ${layout.width} ${layout.height}`);
  const defs = svgElement("defs");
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
  svg.appendChild(defs);
  for (const edge of edgeModels(view)) {
    const path = svgElement("path", `edge edge-${edge.kind}`);
    path.setAttribute("d", edge.d);
    path.setAttribute("marker-end", `url(#edge-head-${edge.kind === "after" ? "after" : "flow"})`);
    path.setAttribute("data-kind", edge.kind);
    svg.appendChild(path);
  }
  canvas.appendChild(svg);

  for (const model of nodeModels(view, selectedId)) {
    const button = element(
      "button",
      `graph-node graph-node-${model.kind}${model.selected ? " selected" : ""}`,
    );
    button.type = "button";
    button.setAttribute("aria-label", model.label);
    button.setAttribute("title", model.label);
    button.setAttribute("data-node", model.id);
    button.setAttribute("data-kind", model.kind);
    button.style.left = `${model.box.x}px`;
    button.style.top = `${model.box.y}px`;
    button.style.width = `${model.box.w}px`;
    button.style.height = `${model.box.h}px`;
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
      handle.setAttribute("aria-label", `Connect ${model.id} to another agent`);
      handle.setAttribute("title", `Drag to an agent that ${model.id} should run after`);
      handle.style.left = `${model.box.x + model.box.w - 18}px`;
      handle.style.top = `${model.box.y - 10}px`;
      handle.addEventListener("pointerdown", (event) =>
        startConnect(event, model, canvas, svg, handlers),
      );
      canvas.appendChild(handle);
    }
  }

  canvas.style.transformOrigin = "top left";
  container.appendChild(canvas);

  const tools = element("div", "graph-tools");
  const fit = element("button", "graph-tool", "Fit");
  fit.type = "button";
  fit.addEventListener("click", () => {
    canvas.style.transform = `scale(${fitScale(container, layout.width, layout.height)})`;
  });
  const reset = element("button", "graph-tool", "100%");
  reset.type = "button";
  reset.addEventListener("click", () => {
    canvas.style.transform = "none";
  });
  tools.appendChild(fit);
  tools.appendChild(reset);
  container.appendChild(tools);
}
