/**
 * Screen S3: review the two files and choose where the save goes. The page
 * holds no validity rule of its own: it draws the diff and the issues the
 * server returns, disables the button on an error, and shows the target's
 * reason when it cannot be used. The stale answer keeps the two choices the
 * old save dialog offered.
 */

import { classifyDiffLines } from "../diff.js";
import { saveSections } from "../extensions.js";
import { validName } from "../library.js";
import { chooseHashes, openPath, saveFailure, targetLabel } from "../repos.js";
import { forgetStore, hashesFor, rememberHashes, storeFor } from "./pipeline.js";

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

function diffBlock(file) {
  const block = element("div", "diff-block");
  for (const line of classifyDiffLines(file.diff || "")) {
    block.appendChild(element("div", `diff-line diff-${line.kind}`, line.text || " "));
  }
  return block;
}

export async function render({ api, session, workspaceId, reload }) {
  if (!workspaceId) {
    return notice("No workspace is open. Start `mergecraft friend` inside a git checkout.");
  }
  const pipelinePath = `/api/workspaces/${workspaceId}/pipeline`;
  const data = await api(pipelinePath);
  const store = storeFor(workspaceId);
  const document = store ? store.current() : data.document || {};
  let hashes = chooseHashes(hashesFor(workspaceId), data.hashes || {});
  const workspace =
    ((session && session.workspaces) || []).find((item) => item.id === workspaceId) || {
      kind: "local",
    };

  const section = element("section");
  const head = element("div", "card page-head");
  head.appendChild(element("h1", null, "Review and save"));
  head.appendChild(
    element(
      "p",
      "muted",
      workspace.repo ? workspace.repo : "the local checkout",
    ),
  );
  section.appendChild(head);

  const error = element("p", "error");
  const preview = await api(`${pipelinePath}/preview`, {
    method: "POST",
    body: { document },
  });
  const files = preview.files || [];
  const issues = preview.issues || [];
  const errors = issues.filter((item) => item.severity === "error");

  const layout = element("div", "save-layout");
  const left = element("div", "save-diff");
  const changed = files.filter((file) => file.before !== file.after);
  if (!changed.length) {
    left.appendChild(notice("No changes to save."));
  }
  for (const file of changed) {
    left.appendChild(element("h2", null, file.path));
    left.appendChild(diffBlock(file));
  }
  left.appendChild(
    element(
      "p",
      errors.length ? "error" : "muted",
      errors.length
        ? `${errors.length} error${errors.length === 1 ? "" : "s"} must be fixed before saving.`
        : "No errors.",
    ),
  );
  for (const issue of issues) {
    left.appendChild(
      element("p", issue.severity === "error" ? "error" : "warning-line", issue.message),
    );
  }
  layout.appendChild(left);

  const right = element("aside", "save-targets");
  const targets = await api(`/api/workspaces/${workspaceId}/targets`);
  const group = element("fieldset");
  group.appendChild(element("legend", null, "Where should this go?"));
  let chosen = null;
  for (const target of targets) {
    const label = element("label", "target");
    const radio = element("input");
    radio.type = "radio";
    radio.name = "target";
    radio.value = target.target;
    radio.disabled = !target.available;
    if (target.available && chosen === null) {
      chosen = target.target;
      radio.checked = true;
    }
    label.appendChild(radio);
    const name = element(
      "span",
      "target-name",
      targetLabel({ target: target.target, branch: workspace.defaultBranch }),
    );
    label.appendChild(name);
    if (!target.available && target.reason) {
      label.appendChild(element("span", "muted", target.reason));
    }
    radio.addEventListener("change", () => {
      if (radio.checked) {
        chosen = target.target;
        primary.textContent = targetLabel({
          target: chosen,
          branch: workspace.defaultBranch,
        });
        syncLibraryFields();
      }
    });
    group.appendChild(label);
  }
  right.appendChild(group);

  const libraryFields = element("div", "library-fields");
  const nameLabel = element("label", "field");
  nameLabel.appendChild(element("span", "field-label", "Pipeline name"));
  const nameInput = element("input");
  nameInput.type = "text";
  nameInput.setAttribute("aria-label", "Saved pipeline name");
  nameLabel.appendChild(nameInput);
  libraryFields.appendChild(nameLabel);
  const overwriteLabel = element("label", "field checkbox");
  const overwriteInput = element("input");
  overwriteInput.type = "checkbox";
  overwriteInput.setAttribute("aria-label", "Replace an existing saved pipeline");
  overwriteLabel.appendChild(overwriteInput);
  overwriteLabel.appendChild(
    element("span", null, "Replace an existing pipeline with this name"),
  );
  libraryFields.appendChild(overwriteLabel);
  const nameFeedback = element("p", "muted");
  libraryFields.appendChild(nameFeedback);
  right.appendChild(libraryFields);

  function currentName() {
    return String(nameInput.value || "").trim();
  }

  function syncLibraryFields() {
    const library = chosen === "library";
    libraryFields.hidden = !library;
    if (!library) {
      return;
    }
    if (!nameInput.value) {
      nameInput.value = workspace.kind === "library" ? workspace.label || "" : "";
    }
    nameFeedback.textContent = validName(currentName())
      ? ""
      : "Use lower-case letters, digits and hyphens.";
    syncPrimary();
  }

  const button = element("button", null, "Save");
  button.type = "button";
  const primary = button;
  primary.textContent = chosen
    ? targetLabel({ target: chosen, branch: workspace.defaultBranch })
    : "No target is available";

  function syncPrimary() {
    const missingName = chosen === "library" && !validName(currentName());
    primary.disabled = errors.length > 0 || chosen === null || changed.length === 0 || missingName;
  }

  nameInput.addEventListener("input", syncLibraryFields);
  overwriteInput.addEventListener("change", syncPrimary);
  syncPrimary();
  syncLibraryFields();

  for (const extra of saveSections) {
    extra.render(right, { api, workspaceId, document });
  }
  right.appendChild(primary);

  const result = element("div", "save-result");
  right.appendChild(result);
  layout.appendChild(right);
  section.appendChild(layout);
  section.appendChild(error);

  function showStale(failure) {
    const advice = saveFailure(failure, workspace);
    error.textContent = advice.message;
    result.replaceChildren();
    if (!advice.choices.length) {
      return;
    }
    if (advice.choices.includes("reload")) {
      const reloadNow = element("button", null, "Reload");
      reloadNow.type = "button";
      reloadNow.addEventListener("click", () => {
        forgetStore(workspaceId);
        reload();
      });
      result.appendChild(reloadNow);
    }
    if (advice.choices.includes("keep")) {
      const keep = element("button", "secondary", "Keep my version open");
      keep.type = "button";
      keep.addEventListener("click", () => {
        error.textContent = "Nothing was written. The document is still open in this page.";
      });
      result.appendChild(keep);
    }
    if (advice.choices.includes("reload-remote")) {
      const reloadRemote = element("button", null, "Reload from GitHub");
      reloadRemote.type = "button";
      reloadRemote.addEventListener("click", async () => {
        const path = openPath(workspace, true);
        if (path) {
          try {
            await api(path, { method: "POST" });
            forgetStore(workspaceId);
          } catch (failure) {
            error.textContent = failure.message || "GitHub could not be read again.";
            return;
          }
        }
        reload();
      });
      result.appendChild(reloadRemote);
    }
  }

  async function save() {
    error.textContent = "";
    primary.disabled = true;
    try {
      const body = {
        document,
        hashes,
        wireWorkflow: false,
        target: chosen,
      };
      if (chosen === "library") {
        body.name = currentName();
        body.overwrite = overwriteInput.checked === true;
      }
      const answer = await api(`/api/workspaces/${workspaceId}/save`, {
        method: "POST",
        body,
      });
      result.replaceChildren();
      if (answer.url) {
        const link = element("a", null, "Open it on GitHub");
        link.setAttribute("href", answer.url);
        result.appendChild(link);
      } else if (answer.path) {
        result.appendChild(element("p", "muted", `Written to ${answer.path}`));
      } else {
        result.appendChild(element("p", "muted", "Saved."));
      }
      hashes = answer.hashes || hashes;
      rememberHashes(workspaceId, hashes);
      if (store) {
        store.saved(document);
      }
      primary.disabled = false;
    } catch (failure) {
      showStale(failure);
      primary.disabled = false;
    }
  }

  primary.addEventListener("click", save);
  return section;
}
