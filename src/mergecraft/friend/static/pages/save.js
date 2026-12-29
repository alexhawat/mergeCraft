/**
 * Screen S3: review the two files and choose where the save goes. The page
 * holds no validity rule of its own: it draws the diff and the issues the
 * server returns, disables the button on an error, and shows the target's
 * reason when it cannot be used. The stale answer keeps the two choices the
 * old save dialog offered. The credentials section can ask for the workflow to
 * be wired and can submit one key before the save runs.
 */

import { saveButtonLabel, saveEnabled } from "../credentials.js";
import { classifyDiffLines } from "../diff.js";
import { saveSections } from "../extensions.js";
import { validName } from "../library.js";
import { chooseHashes, openPath, saveFailure, savedMessage, targetLabel } from "../repos.js";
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
  const credentialState = {};

  const section = element("section");
  const head = element("div", "card page-head");
  head.appendChild(element("h1", null, "Review and save"));
  head.appendChild(
    element("p", "muted", workspace.repo ? workspace.repo : "the local checkout"),
  );
  section.appendChild(head);

  const error = element("p", "error");
  const layout = element("div", "save-layout");
  const left = element("div", "save-diff");
  const right = element("aside", "save-targets");
  layout.appendChild(left);
  layout.appendChild(right);
  section.appendChild(layout);
  section.appendChild(error);

  let files = [];
  let issues = Array.isArray(data.issues) ? data.issues : [];
  let errors = issues.filter((item) => item.severity === "error");
  let chosen = null;

  const button = element("button", null, "Save");
  button.type = "button";
  const primary = button;

  function renderLeft() {
    left.replaceChildren();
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
  }

  let previewSequence = 0;
  let previewReady = false;
  async function refreshPreview() {
    const sequence = ++previewSequence;
    previewReady = false;
    primary.disabled = true;
    try {
      const preview = await api(`${pipelinePath}/preview`, {
        method: "POST",
        body: {
          document,
          wireWorkflow: Boolean(credentialState.wireWorkflow && credentialState.wireWorkflow()),
        },
      });
      if (sequence !== previewSequence) return false;
      previewReady = true;
      files = preview.files || [];
      issues = preview.issues || [];
      errors = issues.filter((item) => item.severity === "error");
      renderLeft();
      setPrimaryState();
      return true;
    } catch (failure) {
      if (sequence !== previewSequence) return false;
      error.textContent = failure.message || "The preview could not be built.";
      primary.disabled = true;
      return false;
    }
  }

  const targets = await api(`/api/workspaces/${workspaceId}/targets`);
  const group = element("fieldset");
  group.appendChild(element("legend", null, "Where should this go?"));

  function baseLabel() {
    return chosen ? targetLabel({ target: chosen, branch: workspace.defaultBranch }) : null;
  }

  let reviewing = false;
  let libraryVersion = null;
  let libraryRequest = 0;
  function setPrimaryState() {
    const label = baseLabel();
    const keyEntered = Boolean(credentialState.hasKey && credentialState.hasKey());
    primary.textContent =
      label === null ? "No target is available" : keyEntered ? saveButtonLabel(label) : label;
    const missingName = chosen === "library" && !validName(currentName());
    const awaitingVersion = chosen === "library" && overwriteInput.checked && libraryVersion === null;
    primary.disabled = reviewing || !previewReady || awaitingVersion || !saveEnabled({ files, errors, target: chosen, keyEntered }) || missingName;
  }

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
        syncLibraryFields();
      }
    });
    group.appendChild(label);
  }
  right.appendChild(group);

  credentialState.onKeyChange = setPrimaryState;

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
    if (library && !nameInput.value) {
      nameInput.value = workspace.kind === "library" ? workspace.label || "" : "";
    }
    nameFeedback.textContent =
      library && !validName(currentName()) ? "Use lower-case letters, digits and hyphens." : "";
    setPrimaryState();
  }

  nameInput.addEventListener("input", () => {
    ++libraryRequest;
    libraryVersion = null;
    overwriteInput.checked = false;
    syncLibraryFields();
  });
  overwriteInput.addEventListener("change", async () => {
    const request = ++libraryRequest;
    const name = currentName();
    libraryVersion = null;
    setPrimaryState();
    if (!overwriteInput.checked || !validName(name)) return;
    try {
      const opened = await api(`/api/library/${encodeURIComponent(name)}`);
      if (request !== libraryRequest) return;
      libraryVersion = opened.hashes.library;
      error.textContent = "";
    } catch (failure) {
      if (request !== libraryRequest) return;
      error.textContent = failure.message;
    }
    setPrimaryState();
  });
  syncLibraryFields();
  for (const extra of saveSections) {
    extra.render(right, {
      api,
      workspaceId,
      document,
      issues,
      workspace,
      credentials: credentialState,
      onWireWorkflowChange: refreshPreview,
    });
  }
  right.appendChild(primary);

  const result = element("div", "save-result");
  right.appendChild(result);

  // The credentials section has now set its default wire state, so the first
  // preview shows the wiring the checked box promises.
  await refreshPreview();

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
      if (workspace.kind === "local" && chosen === "clone") {
        const review = element("button", "secondary", "Review latest files");
        review.type = "button";
        review.addEventListener("click", async () => {
          reviewing = true;
          review.disabled = true;
          setPrimaryState();
          try {
            const fresh = await api(pipelinePath);
            if (!await refreshPreview()) {
              review.disabled = false;
              return;
            }
            error.textContent = "Review the updated diff. Saving your draft can replace changes on disk.";
            const confirm = element("button", null, "Use my draft");
            confirm.type = "button";
            confirm.addEventListener("click", () => {
              hashes = fresh.hashes;
              reviewing = false;
              result.replaceChildren();
              error.textContent = "Save to apply this draft if the files have not changed again.";
              setPrimaryState();
            });
            review.replaceWith(confirm);
          } catch (failure) {
            error.textContent = failure.message;
            review.disabled = false;
          }
        });
        result.appendChild(review);
      }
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
      const keyEntered = Boolean(credentialState.hasKey && credentialState.hasKey());
      if (keyEntered) {
        await credentialState.submit();
      }
      const changed = files.some((file) => file.before !== file.after);
      if (!changed) {
        result.replaceChildren(element("p", "muted", "Secret set."));
        setPrimaryState();
        return;
      }
      const body = {
        document,
        hashes,
        wireWorkflow: Boolean(credentialState.wireWorkflow && credentialState.wireWorkflow()),
        target: chosen,
      };
      if (chosen === "library") {
        body.name = currentName();
        body.overwrite = overwriteInput.checked === true;
        if (body.overwrite) body.hashes = { ...hashes, library: libraryVersion };
      }
      const answer = await api(`/api/workspaces/${workspaceId}/save`, {
        method: "POST",
        body,
      });
      result.replaceChildren();
      result.appendChild(element("p", "save-done", savedMessage(answer.target || chosen)));
      if (answer.url) {
        const link = element("a", null, "Open it on GitHub");
        link.setAttribute("href", answer.url);
        link.setAttribute("target", "_blank");
        link.setAttribute("rel", "noopener noreferrer");
        result.appendChild(link);
      } else if (answer.path) {
        result.appendChild(element("p", "muted", answer.path));
      }
      if (answer.target === "library") {
        if (body.name === currentName() && overwriteInput.checked) {
          libraryVersion = answer.hashes?.library ?? null;
        }
        if (workspace.kind !== "library" || body.name !== workspace.label) {
          setPrimaryState();
          return;
        }
        hashes = { ...hashes, config: answer.hashes.library };
      } else {
        hashes = answer.hashes || hashes;
      }
      rememberHashes(workspaceId, hashes);
      if (store) {
        store.saved(document);
      }
      setPrimaryState();
    } catch (failure) {
      showStale(failure);
      setPrimaryState();
    }
  }

  primary.addEventListener("click", save);
  return section;
}
