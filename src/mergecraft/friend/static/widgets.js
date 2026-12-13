/**
 * The small DOM builders the two pipeline pages share: elements, notices, issue
 * lists, toolbar entries, the YAML diff and the dialog helpers. They are pure
 * builders of plain data into elements and read no page state.
 */

import { classifyDiffLines } from "./diff.js";
import { motionAllowed } from "./motion.js";

/** Return a new element of *tag* with an optional class and text. */
export function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) {
    node.className = className;
  }
  if (text !== undefined) {
    node.textContent = text;
  }
  return node;
}

/** Return a one-line notice paragraph. */
export function notice(text) {
  return element("p", "notice", text);
}

/** Return the list of issues, or "No issues." when there are none. */
export function issueList(issues) {
  if (!issues.length) {
    return element("p", "muted", "No issues.");
  }
  const list = element("ul", "issues");
  for (const issue of issues) {
    const item = element("li", "issue");
    item.setAttribute("data-severity", issue.severity);
    item.appendChild(element("div", null, `${issue.severity}: ${issue.code}`));
    if (issue.path) {
      item.appendChild(element("div", "mono muted", issue.path));
    }
    item.appendChild(element("div", null, issue.message));
    list.appendChild(item);
  }
  return list;
}

/** Return the issues that belong to *selection*, or every issue without one. */
export function issuesFor(issues, selection, view) {
  if (!selection) {
    return issues;
  }
  if (selection.kind === "agent") {
    const prefix = `agents.${selection.id}`;
    return issues.filter(
      (issue) => issue.path === prefix || issue.path.startsWith(`${prefix}.`),
    );
  }
  const stage = (view.stages || []).find((item) => item.id === selection.id);
  const keys = (stage && stage.keys) || [];
  return issues.filter((issue) =>
    keys.some((key) => issue.path === key || issue.path.startsWith(`${key}.`)),
  );
}

/** Return one toolbar entry as a link or a button. */
export function toolbarNode(entry, context) {
  if (entry.href) {
    const link = element("a", "toolbar-item", entry.label);
    link.setAttribute("href", entry.href(context));
    return link;
  }
  const button = element("button", "toolbar-item", entry.label);
  button.type = "button";
  const disabled = typeof entry.disabled === "function" ? entry.disabled(context) : false;
  if (disabled) {
    button.disabled = true;
    button.setAttribute("title", String(disabled));
  }
  button.addEventListener("click", () => entry.onClick(context));
  return button;
}

/** Open *dialog* modally where the platform supports it. */
export function openDialog(dialog) {
  dialog.classList.add("motion-dialog");
  if (typeof dialog.showModal === "function") {
    dialog.showModal();
  } else {
    dialog.open = true;
  }
}

/** Close *dialog*. */
export function closeDialog(dialog) {
  if (typeof dialog.close === "function") {
    dialog.close();
  } else {
    dialog.open = false;
  }
}

/** Draw the YAML diff of *file* into *container*, with *warning* above it. */
export function renderDiff(container, file, warning) {
  container.replaceChildren();
  container.appendChild(element("h3", null, "YAML diff"));
  if (warning) {
    container.appendChild(element("p", "warning-line", warning.message));
  }
  if (!file || !file.diff) {
    container.appendChild(element("p", "muted", "No changes to save."));
    return;
  }
  const block = element("div", "diff-block motion-reveal");
  const lines = classifyDiffLines(file.diff);
  lines.forEach((line, index) => {
    const row = element("div", `diff-line diff-${line.kind}`, line.text || " ");
    if (motionAllowed() && index < 24) {
      row.style.animationDelay = `${Math.min(index, 12) * 18}ms`;
    }
    block.appendChild(row);
  });
  container.appendChild(block);
}
