/**
 * Screen S1's stage panels: one panel per editable stage, drawn from the
 * settings schema the server sends and edited through the page's document
 * loop. `panelState` is pure; `load` is the only DOM entry point and it is
 * registered through `extensions.js`.
 */

import { setPath, unsetPath } from "./doc.js";
import { fieldModels, renderForm, unmatched } from "./forms.js";

const EDITABLE_STAGES = ["trust", "gates", "analyzers", "verdict", "publish"];
const CHECK_DEBOUNCE_MS = 250;
const TRUST_NOTE = "These settings decide what an untrusted pull request may do.";
const TRUST_REFUSAL =
  "This configuration file has comments, so the trust block can only be edited by hand.";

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

/**
 * Decide whether a panel is read-only. Trust is read-only on a commented file
 * (the writer refuses to rewrite that block); every other stage is editable.
 */
export function panelState(stage, pipeline) {
  const commented = Boolean(pipeline && pipeline.commented);
  if (stage !== "trust" || !commented) {
    return { readOnly: false };
  }
  const issues = pipeline && Array.isArray(pipeline.issues) ? pipeline.issues : [];
  const refusal = issues.find((issue) => {
    const path = typeof issue.path === "string" ? issue.path : "";
    return (
      (issue.code === "settings" || issue.code === "writer") &&
      (path === "" || path === "trust" || path.startsWith("trust."))
    );
  });
  return {
    readOnly: true,
    reason: refusal ? refusal.message : TRUST_REFUSAL,
  };
}

function stageView(stage, context) {
  const stages = (context.state && context.state.view && context.state.view.stages) || [];
  return stages.find((item) => item.id === stage) || null;
}

function pipelineBase(context) {
  return `/api/workspaces/${context.workspaceId}/pipeline`;
}

async function prepareYaml(models, context) {
  for (const model of models) {
    if (model.kind === "group") {
      await prepareYaml(model.children, context);
      continue;
    }
    if (model.kind !== "yaml" || model.value === undefined) {
      continue;
    }
    const answer = await context.api("/api/stages/render", {
      method: "POST",
      body: { value: model.value },
    });
    model.text = answer.text;
  }
}

function panelBody(stage, context, body, readOnly) {
  const view = stageView(stage, context);
  const panelError = element("p", "error");
  body.appendChild(panelError);

  let timer = null;
  let latest = 0;

  function fail(error) {
    panelError.textContent = error.message || "The document could not be checked.";
  }

  async function runCheck(document, ticket) {
    const seq = context.store.begin();
    try {
      const answer = await context.api(`${pipelineBase(context)}/check`, {
        method: "POST",
        body: { document },
      });
      if (ticket !== latest || !context.store.accept(seq)) {
        return;
      }
      context.store.push(document);
      context.state.view = answer.view;
      context.state.issues = answer.issues;
      context.redraw();
      context.scheduleDiff();
    } catch (error) {
      if (ticket === latest) {
        fail(error);
      }
    }
  }

  function schedule(document) {
    if (timer !== null) {
      clearTimeout(timer);
    }
    latest += 1;
    const ticket = latest;
    timer = setTimeout(() => {
      timer = null;
      runCheck(document, ticket);
    }, CHECK_DEBOUNCE_MS);
  }

  function applyValue(path, value, unset) {
    panelError.textContent = "";
    try {
      const next = unset
        ? unsetPath(context.store.current(), path)
        : setPath(context.store.current(), path, value);
      schedule(next);
    } catch (error) {
      fail(error);
    }
  }

  async function parseYaml(path, text) {
    const answer = await context.api("/api/stages/parse", {
      method: "POST",
      body: { text },
    });
    applyValue(path, answer.value, false);
  }

  async function build() {
    let answer;
    try {
      answer = await context.api(`/api/stages/${stage}/schema`);
    } catch (error) {
      body.replaceChildren(panelError);
      fail(error);
      return;
    }
    const schema = answer.schema || { type: "object", properties: {} };
    const models = fieldModels(schema, context.store.current(), "");
    try {
      await prepareYaml(models, context);
    } catch (error) {
      body.replaceChildren(panelError);
      fail(error);
      return;
    }
    body.replaceChildren(panelError);
    const issues = context.state && context.state.issues ? context.state.issues : [];
    const paths = models.map((model) => model.path);
    const orphans = unmatched(issues, paths);
    if (orphans.length) {
      const list = element("ul", "issues");
      for (const issue of orphans) {
        const item = element("li", "issue");
        item.setAttribute("data-severity", issue.severity);
        item.appendChild(element("p", null, `${issue.severity}: ${issue.message}`));
        list.appendChild(item);
      }
      body.appendChild(list);
    }
    renderForm(body, models, {
      issues,
      onChange: (path, value) => applyValue(path, value, false),
      onUnset: (path) => applyValue(path, undefined, true),
      onYaml: (path, text) => parseYaml(path, text),
    });
  }

  if (readOnly.readOnly) {
    const warning = element("div", "panel-readonly");
    warning.appendChild(element("p", "warning-line", readOnly.reason));
    warning.appendChild(
      element(
        "p",
        "muted",
        "Edit the trust block by hand in .mergecraft/config.yaml.",
      ),
    );
    body.appendChild(warning);
    return;
  }
  build().catch(fail);
}

function renderPanel(stage, context) {
  const panel = element("section", "stage-panel");
  panel.setAttribute("data-stage", stage);
  const view = stageView(stage, context);
  panel.appendChild(element("h2", null, view ? view.title : stage));
  if (stage === "trust") {
    panel.appendChild(element("p", "stage-note", TRUST_NOTE));
    if (view && view.doc) {
      const link = element("a", "stage-doc-link", "Trust policy");
      link.setAttribute("href", view.doc);
      panel.appendChild(link);
    }
  }
  const body = element("div", "stage-panel-body");
  panel.appendChild(body);
  const state = panelState(stage, {
    commented: context.state && context.state.commented,
    issues: context.state && context.state.issues,
  });
  panelBody(stage, context, body, state);
  return panel;
}

export const stagePanelEntries = EDITABLE_STAGES.map((stage) => ({
  stage,
  load: (context) => renderPanel(stage, context),
}));
