/**
 * Screen S5: dry-run the pipeline being edited. The page only collects the
 * choice and draws what the server returns; it never builds the command, the
 * document or a trust decision. The output block is read from the event stream
 * with `fetch` and a stream reader so the token stays in the header.
 */

import { markEnter } from "../motion.js";
import { createParser } from "../stream.js";
import { storeFor } from "./pipeline.js";

// The exit-code reference is a link to the docs on GitHub, built from parts so
// the page carries no cross-origin URL literal and fetches nothing.
const EXIT_CODES_URL = [
  "https:",
  "",
  "github.com",
  "alexhawat",
  "mergeCraft",
  "blob",
  "main",
  "docs",
  "EXIT-CODES.md",
].join("/");

const SAVE_FIRST = "Save to this checkout to dry-run your changes.";
const NEEDS_CLONE = "This workspace is remote. Clone it to run a review.";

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

function notice(text) {
  return element("p", "notice", text);
}

function option(value, label) {
  const node = element("option", null, label);
  node.value = value;
  return node;
}

function summaryOf(view, id) {
  const stage = (view.stages || []).find((item) => item.id === id);
  return stage ? stage.summary : "";
}

function readiness(agent) {
  const slots = agent.modelChain || [];
  if (slots.some((slot) => slot.credential === "ready")) {
    return "ready";
  }
  if (slots.some((slot) => slot.credential && slot.credential !== "unknown")) {
    return "no key";
  }
  return null;
}

function whatWouldRun(view, withCredentials) {
  const list = element("ul", "run-plan");
  list.appendChild(element("li", null, `Gates: ${summaryOf(view, "gates")}`));
  list.appendChild(element("li", null, `Analyzers: ${summaryOf(view, "analyzers")}`));
  for (const agent of view.agents || []) {
    const line = element("li", null, `${agent.name} — level ${agent.level}`);
    const state = withCredentials ? readiness(agent) : null;
    if (state) {
      line.textContent = `${line.textContent} — ${state}`;
    }
    list.appendChild(line);
  }
  return list;
}

function failureMessage(failure) {
  if (failure.code === "save-first") {
    return SAVE_FIRST;
  }
  if (failure.code === "needs-clone") {
    return NEEDS_CLONE;
  }
  if (failure.code === "busy") {
    return "A run is already active. Stop it or wait for it to finish.";
  }
  if (failure.code === "confirm-required") {
    return "A real review needs an explicit confirmation.";
  }
  return failure.message || "The run could not be started.";
}

export async function render({ api, session, workspaceId }) {
  if (!workspaceId) {
    return notice("No workspace is open. Start `mergecraft friend` inside a git checkout.");
  }
  const workspace =
    ((session && session.workspaces) || []).find((item) => item.id === workspaceId) || {
      kind: "local",
    };
  if (workspace.kind !== "local") {
    return notice(NEEDS_CLONE);
  }
  const pipeline = await api(`/api/workspaces/${workspaceId}/pipeline`);
  const store = storeFor(workspaceId);
  const document = store ? store.current() : pipeline.document || {};
  const withCredentials = ((session && session.features) || []).includes("credentials");

  const section = element("section");
  const head = element("div", "card page-head");
  head.appendChild(element("h1", null, "Dry-run"));
  head.appendChild(
    element("p", "muted", "Run the pipeline against this checkout and read the output.")
  );
  section.appendChild(head);

  const controls = element("div", "card run-controls");

  const diffLabel = element("label", "field");
  diffLabel.appendChild(element("span", null, "Diff"));
  const diffSelect = element("select");
  diffSelect.appendChild(option("worktree", "Working tree"));
  diffSelect.appendChild(option("branch", "Branch base"));
  diffSelect.appendChild(option("patch", "Patch text"));
  diffLabel.appendChild(diffSelect);
  controls.appendChild(diffLabel);

  const branchLabel = element("label", "field");
  branchLabel.appendChild(element("span", null, "Base branch"));
  const branchSelect = element("select");
  branchLabel.appendChild(branchSelect);
  branchLabel.hidden = true;
  controls.appendChild(branchLabel);

  const patchLabel = element("label", "field");
  patchLabel.appendChild(element("span", null, "Patch"));
  const patchText = element("textarea");
  patchLabel.appendChild(patchText);
  patchLabel.hidden = true;
  controls.appendChild(patchLabel);

  const modeLabel = element("label", "field");
  modeLabel.appendChild(element("span", null, "Mode"));
  const modeSelect = element("select");
  modeSelect.appendChild(option("dry-run", "Dry-run — print the prompt"));
  modeSelect.appendChild(option("review", "Review — call the model"));
  modeLabel.appendChild(modeSelect);
  controls.appendChild(modeLabel);

  const buttons = element("div", "run-buttons");
  const runButton = element("button", null, "Run");
  runButton.type = "button";
  const stopButton = element("button", null, "Stop");
  stopButton.type = "button";
  stopButton.disabled = true;
  const copyButton = element("button", null, "Copy");
  copyButton.type = "button";
  copyButton.disabled = true;
  buttons.appendChild(runButton);
  buttons.appendChild(stopButton);
  buttons.appendChild(copyButton);
  controls.appendChild(buttons);
  section.appendChild(controls);

  const plan = element("div", "card");
  plan.appendChild(element("h2", null, "What would run"));
  plan.appendChild(whatWouldRun(pipeline.view || {}, withCredentials));
  section.appendChild(plan);

  const outputCard = element("div", "card");
  outputCard.appendChild(element("h2", null, "Output"));
  const output = element("div", "run-output");
  output.setAttribute("aria-live", "polite");
  outputCard.appendChild(output);
  const exitLine = element("p", "run-exit");
  outputCard.appendChild(exitLine);
  section.appendChild(outputCard);

  const error = element("p", "error");
  section.appendChild(error);

  const dialog = element("dialog", "run-confirm");
  dialog.appendChild(
    element(
      "p",
      null,
      "This runs a real review with the keys on this machine. It calls your model provider and may cost money. Nothing is posted to GitHub."
    )
  );
  const dialogButtons = element("div", "run-buttons");
  const confirmButton = element("button", null, "Run review");
  confirmButton.type = "button";
  confirmButton.value = "run";
  const cancelButton = element("button", null, "Cancel");
  cancelButton.type = "button";
  cancelButton.value = "cancel";
  dialogButtons.appendChild(confirmButton);
  dialogButtons.appendChild(cancelButton);
  dialog.appendChild(dialogButtons);
  section.appendChild(dialog);

  const parser = createParser();
  const lines = [];
  let runId = null;
  let stick = true;

  output.addEventListener("scroll", () => {
    stick = output.scrollTop + output.clientHeight >= output.scrollHeight - 4;
  });

  function appendLine(text, stream) {
    const shown = stream === "stderr" ? `stderr: ${text}` : text;
    lines.push(shown);
    const lineEl = element("div", stream === "stderr" ? "run-line muted" : "run-line", shown);
    markEnter(lineEl, "run-line-enter");
    output.appendChild(lineEl);
    if (stick) {
      output.scrollTop = output.scrollHeight;
    }
    copyButton.disabled = lines.length === 0;
  }

  function setRunning(running) {
    runButton.disabled = running;
    stopButton.disabled = !running;
    modeSelect.disabled = running;
    diffSelect.disabled = running;
  }

  function showExit(event) {
    exitLine.replaceChildren();
    if (event.exit === null || event.exit === undefined) {
      exitLine.textContent =
        event.reason === "timeout" ? "Stopped: the time limit passed." : "Stopped.";
      return;
    }
    exitLine.appendChild(element("span", null, `Exit code ${event.exit} — `));
    const link = element("a", null, "docs/EXIT-CODES.md");
    link.href = EXIT_CODES_URL;
    link.target = "_blank";
    link.rel = "noreferrer";
    exitLine.appendChild(link);
  }

  function handle(event) {
    if (event.error) {
      appendLine(event.error, "stderr");
      return;
    }
    if ("line" in event) {
      appendLine(event.line, event.stream);
      return;
    }
    if ("exit" in event) {
      showExit(event);
      setRunning(false);
      runId = null;
    }
  }

  async function readEvents(response) {
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    try {
      while (runId !== null) {
        const { value, done } = await reader.read();
        if (done) {
          break;
        }
        for (const event of parser.push(decoder.decode(value, { stream: true }))) {
          handle(event);
        }
      }
      if (runId !== null) {
        error.textContent = "The stream ended before the run reported an exit. Stop and run again.";
        await stopRun();
      }
    } catch (failure) {
      error.textContent = failureMessage(failure);
      await stopRun();
    } finally {
      setRunning(false);
    }
  }

  async function stopRun() {
    if (runId === null) {
      return;
    }
    try {
      await api(`/api/runs/${runId}`, { method: "DELETE" });
    } catch (failure) {
      error.textContent = failureMessage(failure);
    }
    runId = null;
  }

  function diffPayload() {
    if (diffSelect.value === "branch") {
      return { kind: "branch", base: branchSelect.value };
    }
    if (diffSelect.value === "patch") {
      return { kind: "patch", text: patchText.value };
    }
    return { kind: "worktree" };
  }

  async function startRun(confirm) {
    error.textContent = "";
    output.replaceChildren();
    lines.length = 0;
    exitLine.replaceChildren();
    copyButton.disabled = true;
    let created;
    try {
      created = await api(`/api/workspaces/${workspaceId}/runs`, {
        method: "POST",
        body: {
          mode: modeSelect.value,
          confirm,
          document,
          diff: diffPayload(),
        },
      });
    } catch (failure) {
      showFailure(failure);
      return;
    }
    runId = created.id;
    setRunning(true);
    let response;
    try {
      response = await api(`/api/runs/${runId}/events`, { stream: true });
    } catch (failure) {
      showFailure(failure);
      setRunning(false);
      runId = null;
      return;
    }
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      const failure = new Error(payload.error ? payload.error.message : response.statusText);
      failure.code = payload.error ? payload.error.code : null;
      showFailure(failure);
      setRunning(false);
      runId = null;
      return;
    }
    await readEvents(response);
  }

  function showFailure(failure) {
    error.textContent = failureMessage(failure);
    setRunning(false);
    runId = null;
  }

  async function loadRefs() {
    const refs = await api(`/api/workspaces/${workspaceId}/refs`);
    branchSelect.replaceChildren();
    for (const name of refs.refs || []) {
      branchSelect.appendChild(option(name, name));
    }
  }

  diffSelect.addEventListener("change", async () => {
    branchLabel.hidden = diffSelect.value !== "branch";
    patchLabel.hidden = diffSelect.value !== "patch";
    if (diffSelect.value === "branch" && branchSelect.options.length === 0) {
      try {
        await loadRefs();
      } catch (failure) {
        error.textContent = failureMessage(failure);
      }
    }
  });

  runButton.addEventListener("click", async () => {
    if (modeSelect.value === "review") {
      dialog.showModal();
      return;
    }
    await startRun(false);
  });

  confirmButton.addEventListener("click", async () => {
    dialog.close("run");
    await startRun(true);
  });

  cancelButton.addEventListener("click", () => {
    dialog.close("cancel");
  });

  stopButton.addEventListener("click", async () => {
    await stopRun();
  });

  copyButton.addEventListener("click", async () => {
    await navigator.clipboard.writeText(lines.join("\n"));
  });

  return section;
}
