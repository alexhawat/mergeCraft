/**
 * The hosted entry page: handshake with the host, then the two routed screens
 * (the pipeline and the review-and-save page), inside the host's frame. It
 * talks only through `bridge.js`, keeps no key value and draws every string the
 * host sends as text.
 */

import { HOST_ORIGIN } from "./host-origin.js";
import { createBridge } from "./bridge.js";
import { checkReply } from "./hosted-model.js";
import { matchRoute } from "./router.js";
import { element, notice } from "./widgets.js";
import { render as renderPipeline } from "./pages/hosted-pipeline.js";
import { render as renderSave } from "./pages/hosted-save.js";

const ROUTES = [
  { path: "/pipeline", render: renderPipeline },
  { path: "/save", render: renderSave },
];
const OUTSIDE_FRAME = "This page works only inside my-ci";
const READ_ONLY = "my-ci does not run this repository; nothing can be saved from here";
const THEMES = ["light", "dark"];

const main = document.getElementById("app");
const bridge = createBridge(window, HOST_ORIGIN);
let readOnly = false;

function drawText(tag, className, text) {
  const node = element(tag, className);
  node.textContent = text;
  return node;
}

/** Set the theme class from a value the host sent; an unknown one sets none. */
function setTheme(value) {
  for (const theme of THEMES) {
    document.documentElement.classList.remove(`theme-${theme}`);
  }
  if (THEMES.includes(value)) {
    document.documentElement.classList.add(`theme-${value}`);
  }
}

/** Draw the shell: the repository, the base revision and a content slot. */
function drawShell(repo) {
  const shell = element("section", "hosted-shell");
  const header = element("header", "card page-head");
  header.appendChild(drawText("h1", "repo-name", repo));
  shell.appendChild(header);
  if (readOnly) {
    shell.appendChild(notice(READ_ONLY));
  }
  const content = element("div", "hosted-content");
  shell.appendChild(content);
  main.replaceChildren(shell);
  return { header, content };
}

function drawBaseLine(header, base) {
  const line = element("p", "base-revision");
  if (base.present) {
    line.textContent = `Base config: ${base.branch} @ ${base.commit.slice(0, 7)}`;
  } else {
    line.textContent = `No \`.mergecraft/config.yaml\` on ${base.branch}`;
  }
  header.appendChild(line);
  if (base.error) {
    header.appendChild(drawText("p", "error", base.error));
  }
}

async function draw(load) {
  const shell = drawShell(load.repo);
  drawBaseLine(shell.header, load.base);
  const matched = matchRoute(ROUTES, window.location.hash || "#/pipeline");
  if (!matched) {
    shell.content.replaceChildren(notice("Unknown page."));
    return;
  }
  const context = {
    mode: "hosted",
    host: bridge,
    api: bridge.call,
    readOnly,
    reload: draw,
  };
  try {
    const page = await matched.route.render(load, context);
    shell.content.replaceChildren(page);
  } catch (error) {
    shell.content.replaceChildren(notice(error.message));
  }
}

async function loadAndDraw(repo) {
  let load;
  try {
    load = checkReply("load", await bridge.request("load", {}));
  } catch (error) {
    const shell = drawShell(repo);
    shell.content.replaceChildren(notice(error.message));
    return;
  }
  await draw({ ...load, repo });
}

async function start() {
  if (window.parent === window) {
    main.replaceChildren(notice(OUTSIDE_FRAME));
    return;
  }
  let ready;
  try {
    ready = checkReply("ready", await bridge.request("ready", { contract: 1 }));
  } catch (error) {
    main.replaceChildren(notice(error.message));
    return;
  }
  if (ready.contract !== 1) {
    main.replaceChildren(
      notice(`This page speaks contract 1; my-ci speaks contract ${ready.contract}.`),
    );
    return;
  }
  readOnly = ready.readOnly;
  setTheme(ready.theme);
  bridge.onHostEvent((event) => {
    if (event.type === "theme") {
      setTheme(event.payload.theme);
    }
  });
  // Draw the repository before the load answers so a refusal still names it.
  drawShell(ready.repo);
  await loadAndDraw(ready.repo);
  window.addEventListener("hashchange", () => {
    loadAndDraw(ready.repo);
  });
}

start();
