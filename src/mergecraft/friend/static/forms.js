/**
 * Schema-driven stage forms. `fieldModels`, `issuesFor` and `unmatched` are
 * pure functions on plain data; `renderForm` is the only function that touches
 * the DOM. No settings field list, default or bound lives here: every one comes
 * from the schema the server sends.
 */

import { explain } from "./widgets.js";
import { getPath } from "./doc.js";

const MAX_GROUP_DEPTH = 3;

function hasOwn(value, key) {
  return Object.prototype.hasOwnProperty.call(value, key);
}

/**
 * Turn a settings key into words: `someSettingKey` → "Some setting key".
 */
export function humanise(key) {
  const words = String(key)
    .replace(/[_-]+/g, " ")
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .replace(/([A-Z]+)([A-Z][a-z])/g, "$1 $2")
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .map((word) => (/^[A-Z0-9]+$/.test(word) && word.length > 1 ? word : word.toLowerCase()));
  if (!words.length) {
    return String(key);
  }
  words[0] = words[0].charAt(0).toUpperCase() + words[0].slice(1);
  return words.join(" ");
}

function labelFor(path, schema) {
  const parts = path.split(".");
  const key = parts[parts.length - 1] || path;
  // The schema's generated title is the key with its capitals flattened
  // ("Somesettingkey"), which reads worse than the key itself. Keep a title
  // only when someone wrote one.
  if (typeof schema.title === "string" && schema.title) {
    const flattened = schema.title.replace(/[\s_-]+/g, "").toLowerCase();
    if (flattened !== key.replace(/[_-]+/g, "").toLowerCase()) {
      return schema.title;
    }
  }
  return humanise(key);
}

function formatDefault(value) {
  if (value === null) {
    return "null";
  }
  if (typeof value === "string") {
    return value;
  }
  if (Array.isArray(value) || typeof value === "object") {
    return JSON.stringify(value);
  }
  return String(value);
}

function nullAlternative(schema) {
  const alternatives = Array.isArray(schema.anyOf)
    ? schema.anyOf
    : Array.isArray(schema.oneOf)
      ? schema.oneOf
      : null;
  if (!alternatives) {
    return null;
  }
  const isNull = (item) => Boolean(item) && (item.type === "null" || item.const === null);
  if (alternatives.length === 2 && alternatives.some(isNull)) {
    return alternatives.find((item) => !isNull(item)) || {};
  }
  return null;
}

function constantOptions(schema) {
  const alternatives = Array.isArray(schema.anyOf)
    ? schema.anyOf
    : Array.isArray(schema.oneOf)
      ? schema.oneOf
      : null;
  if (!alternatives) {
    return null;
  }
  const values = alternatives.map((item) => {
    if (item && hasOwn(item, "const")) {
      return item.const;
    }
    if (item && Array.isArray(item.enum) && item.enum.length === 1) {
      return item.enum[0];
    }
    return undefined;
  });
  return values.every((value) => value !== undefined) ? values : null;
}

function fieldKind(schema, depth, constants) {
  if (constants) {
    return "select";
  }
  if (Array.isArray(schema.enum)) {
    return "select";
  }
  if (hasOwn(schema, "const")) {
    return "select";
  }
  if (schema.type === "boolean") {
    return "boolean";
  }
  if (schema.type === "integer" || schema.type === "number") {
    return "number";
  }
  if (schema.type === "string") {
    return "text";
  }
  if (schema.type === "array") {
    const items = schema.items || {};
    return items.type === "string" && !items.enum ? "list" : "yaml";
  }
  if (schema.type === "object" && schema.properties && depth < MAX_GROUP_DEPTH) {
    return "group";
  }
  return "yaml";
}

function fieldModel(schema, value, path, depth) {
  const raw = schema && typeof schema === "object" ? schema : {};
  const nullableSchema = nullAlternative(raw);
  const nullable = nullableSchema !== null;
  const resolved = nullable
    ? {
        ...nullableSchema,
        title: raw.title ?? nullableSchema.title,
        description: raw.description ?? nullableSchema.description,
        default: raw.default,
      }
    : raw;
  const constants = constantOptions(raw);
  const kind = fieldKind(resolved, depth, constants);
  const model = {
    path,
    label: labelFor(path, { ...raw, ...resolved }),
    description: typeof resolved.description === "string" ? resolved.description : "",
    kind,
    value,
    default: resolved.default,
    isDefault: value === undefined,
    nullable,
    placeholder: "",
    minimum: resolved.minimum,
    maximum: resolved.maximum,
    options: [],
    children: [],
    depth,
    text: "",
  };
  if (model.isDefault && hasOwn(resolved, "default")) {
    model.placeholder = `${formatDefault(resolved.default)} (default)`;
  }
  if (kind === "select") {
    const options = constants || (Array.isArray(resolved.enum) ? resolved.enum : []);
    model.options = options.map((option) => String(option));
  }
  if (kind === "group") {
    const childValue =
      value && typeof value === "object" && !Array.isArray(value) ? value : {};
    model.children = Object.entries(resolved.properties).map(([key, child]) =>
      fieldModel(child, childValue[key], `${path}.${key}`, depth + 1),
    );
  }
  return model;
}

/**
 * Return the field models for *schema*: one per top-level stage key when *path*
 * is empty, otherwise one model for the value at *path*.
 */
export function fieldModels(schema, value, path = "") {
  const raw = schema && typeof schema === "object" ? schema : {};
  if (path === "" && raw.properties) {
    return Object.entries(raw.properties).map(([key, child]) =>
      fieldModel(child, getPath(value, key), key, 0),
    );
  }
  return [fieldModel(raw, value, path, 0)];
}

function under(issuePath, path) {
  return issuePath === path || issuePath.startsWith(`${path}.`);
}

/**
 * Return the issues whose path is *path* or a key below it.
 */
export function issuesFor(issues, path) {
  return (Array.isArray(issues) ? issues : []).filter((issue) =>
    under(typeof issue.path === "string" ? issue.path : "", path),
  );
}

/**
 * Return the issues that match none of *paths*.
 */
export function unmatched(issues, paths) {
  const roots = Array.isArray(paths) ? paths : [];
  return (Array.isArray(issues) ? issues : []).filter((issue) => {
    const issuePath = typeof issue.path === "string" ? issue.path : "";
    return !roots.some((root) => under(issuePath, root));
  });
}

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

function issueLine(issue) {
  const line = element("p", issue.severity === "error" ? "field-error" : "field-warning");
  line.textContent = `${issue.severity === "error" ? "Error" : "Warning"}: ${issue.message}`;
  return line;
}

function appendIssues(container, issues) {
  for (const issue of issues) {
    container.appendChild(issueLine(issue));
  }
}

function issueBlock(issues) {
  const list = element("ul", "issues");
  for (const issue of issues) {
    const item = element("li", "issue");
    item.setAttribute("data-severity", issue.severity);
    item.appendChild(issueLine(issue));
    list.appendChild(item);
  }
  return list;
}

function controlId(path) {
  return `field-${path.replace(/[^A-Za-z0-9_-]/g, "-")}`;
}

function addNullableToggle(wrapper, model, handlers) {
  if (!model.nullable) {
    return;
  }
  const label = element("label", "field-notset");
  label.setAttribute("for", `${controlId(model.path)}-unset`);
  const toggle = element("input");
  toggle.type = "checkbox";
  toggle.id = `${controlId(model.path)}-unset`;
  toggle.checked = model.value === null || model.value === undefined;
  toggle.addEventListener("change", () => {
    if (toggle.checked) {
      handlers.onUnset(model.path);
    } else {
      handlers.onChange(model.path, model.default ?? "");
    }
  });
  explain(toggle, "unset." + model.path, "Not set", {
    text: "Remove this setting to inherit its default. Entering the default explicitly keeps the setting.",
  });
  label.appendChild(toggle);
  label.appendChild(document.createTextNode(" not set"));
  wrapper.appendChild(label);
}

function controlNode(model, handlers, wrapper) {
  const id = controlId(model.path);
  if (model.kind === "boolean") {
    const input = element("input");
    input.type = "checkbox";
    input.id = id;
    input.checked = model.value === true;
    input.addEventListener("change", () => handlers.onChange(model.path, input.checked));
    return input;
  }
  if (model.kind === "select") {
    const select = element("select");
    select.id = id;
    if (model.nullable) {
      const unset = element("option", null, "not set");
      unset.value = "";
      select.appendChild(unset);
    }
    for (const option of model.options) {
      const label =
        typeof handlers.optionLabel === "function"
          ? handlers.optionLabel(model.path, option)
          : option;
      const node = element("option", null, label);
      node.value = option;
      select.appendChild(node);
    }
    select.value = model.value === null || model.value === undefined ? "" : String(model.value);
    select.addEventListener("change", () => {
      if (select.value === "") {
        handlers.onUnset(model.path);
      } else {
        handlers.onChange(model.path, select.value);
      }
    });
    return select;
  }
  if (model.kind === "number") {
    const input = element("input");
    input.type = "number";
    input.id = id;
    input.value = model.value === null || model.value === undefined ? "" : String(model.value);
    input.placeholder = model.placeholder;
    if (model.minimum !== undefined) {
      input.setAttribute("min", String(model.minimum));
    }
    if (model.maximum !== undefined) {
      input.setAttribute("max", String(model.maximum));
    }
    input.addEventListener("change", () => {
      if (input.value === "") {
        handlers.onUnset(model.path);
      } else {
        handlers.onChange(model.path, Number(input.value));
      }
    });
    addNullableToggle(wrapper, model, handlers);
    return input;
  }
  if (model.kind === "list") {
    const area = element("textarea");
    area.id = id;
    area.rows = 3;
    area.placeholder = model.placeholder;
    area.value = Array.isArray(model.value) ? model.value.join("\n") : "";
    area.addEventListener("change", () => {
      const lines = area.value
        .split("\n")
        .map((line) => line.trim())
        .filter((line) => line !== "");
      handlers.onChange(model.path, lines);
    });
    addNullableToggle(wrapper, model, handlers);
    return area;
  }
  if (model.kind === "yaml") {
    const area = element("textarea");
    area.id = id;
    area.rows = 6;
    area.className = "yaml-area";
    area.value = model.text || "";
    area.addEventListener("change", async () => {
      try {
        await handlers.onYaml(model.path, area.value);
      } catch (error) {
        wrapper.appendChild(issueLine({ severity: "error", message: error.message }));
      }
    });
    addNullableToggle(wrapper, model, handlers);
    return area;
  }
  const input = element("input");
  input.type = "text";
  input.id = id;
  input.value = model.value === null || model.value === undefined ? "" : String(model.value);
  input.placeholder = model.placeholder;
  input.addEventListener("change", () => {
    if (input.value === "" && model.nullable) {
      handlers.onUnset(model.path);
    } else {
      handlers.onChange(model.path, input.value);
    }
  });
  addNullableToggle(wrapper, model, handlers);
  return input;
}

const SETTING_HELP = {
  review: "Turn mergeCraft review on or off for this repository.",
  ciRequiresReview: "Wait for the review result before completing CI.",
  timeoutSeconds: "Maximum review time in seconds. For example, 600 allows ten minutes.",
  tokenCeiling: "Limit the number of tokens a review may consume.",
  publishWorkflowReview: "Publish a review from the workflow on the pull request.",
  runBotPrs: "Include pull requests opened by bots.",
  skipPaths: "Skip review when every changed path matches these patterns.",
};

const THRESHOLD_HELP = {
  minor: "Minor, major and critical findings fail the review.",
  major: "Major and critical findings fail the review.",
  critical: "Only critical findings fail the review.",
  trivial: "Any finding fails the review.",
};

const OPTION_HELP = {
  selfReview: {
    off: "Keep the normal untrusted review restrictions.",
    analyzers: "Allow trusted-tier analyzers only.",
    full: "Also grant authority trust. Requires explicit confirmation.",
  },
  agentSandbox: {
    never: "Keep Codex sandboxed on every run.",
    "merged-only": "Allow an exception only for a head commit on the default branch.",
    dispatch: "Allow the exception on manual dispatch for a non-fork head.",
    "same-repo": "Allow the exception for any non-fork head. Fork heads always refuse.",
  },
  frequency: {
    everyPush: "Review each push to the pull request.",
    oncePerPr: "Start automatic review once per pull request.",
    onRequest: "Wait for an explicit review request.",
  },
  rosterRequired: {
    all: "Any reviewer failure or timeout makes the run inconclusive.",
    marked: "Only required reviewers must succeed. Other failures are recorded as degradation.",
  },
};
const GATE_HELP = { shadow: "Record the decision without enforcing it.", enforce: "Apply the decision to the run." };

function fieldHelp(wrapper, control, model, handlers) {
  const key = model.path.split(".").at(-1);
  const threshold = key === "failureThreshold";
  const effect = (value) => {
    if (threshold && Object.hasOwn(THRESHOLD_HELP, value)) return THRESHOLD_HELP[value];
    if (Object.hasOwn(SETTING_HELP, key)) return SETTING_HELP[key];
    if (key === "thermostat") return model.description;
    const choices = model.path.startsWith("gates.") ? GATE_HELP : OPTION_HELP[key];
    if (choices && Object.hasOwn(choices, value)) return choices[value];
    if (model.kind === "select" && value) return "No description available for " + value + ". " + model.description;
    return model.description || `Custom setting for ${model.label}. Check the configuration reference for supported values.`;
  };
  const short = element("p", "field-description", effect(model.value ?? model.default));
  short.id = controlId(model.path) + "-help";
  control.setAttribute("aria-describedby", short.id);
  if (model.kind === "select") {
    short.setAttribute("role", "status");
    control.addEventListener("input", () => {
      short.textContent = control.value ? effect(control.value) : "Inherit the default.";
    });
  }
  wrapper.appendChild(short);
  const details = element("details", "field-help");
  const summary = element("summary", null, `About ${model.label}`);
  details.appendChild(summary);
  if (threshold) {
    details.appendChild(element("p", null, "CI waits for review only when the separate CI requires review setting is enabled."));
  }
  for (const value of model.options) {
    const label = handlers.optionLabel?.(model.path, value) ?? value;
    details.appendChild(element("p", null, `${label} — ${effect(value)}`));
  }
  const facts = [];
  if (model.default !== undefined) facts.push(`Default: ${JSON.stringify(model.default)}`);
  if (model.minimum !== undefined) facts.push(`Minimum: ${model.minimum}`);
  if (model.maximum !== undefined) facts.push(`Maximum: ${model.maximum}`);
  if (model.locked) facts.push(model.locked.reason);
  else facts.push(`Destination: ${handlers.destination || "configuration file"}`);
  explain(control, "setting." + model.path, model.label, {
    text: [threshold ? "Choose which findings fail review. CI waiting is independent." :
      model.description || effect(model.value), ...facts].join(" "),
    choice: (value) => value ? effect(value) : "Inherit the default.",
  });
  details.appendChild(element("p", "muted", facts.join(" · ")));
  details.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!details.open) return;
    event.preventDefault?.();
    details.open = false;
    summary.focus?.();
    event.stopPropagation?.();
  });
  wrapper.appendChild(details);
}

function fieldNode(model, handlers) {
  const wrapper = element("div", "field");
  wrapper.setAttribute("data-field", model.path);
  if (model.kind === "group") {
    const fieldset = element("fieldset", "field-group");
    fieldset.appendChild(element("legend", null, model.label));
    if (model.description) {
      fieldset.appendChild(element("p", "field-description", model.description));
    }
    for (const child of model.children) {
      fieldset.appendChild(fieldNode(child, handlers));
    }
    wrapper.appendChild(fieldset);
    return wrapper;
  }
  const label = element("label", "field-label", model.label);
  label.setAttribute("for", controlId(model.path));
  wrapper.appendChild(label);
  const control = controlNode(model, handlers, wrapper);
  wrapper.appendChild(control);
  if (model.locked && model.locked.reason) {
    control.disabled = true;
    wrapper.appendChild(element("p", "field-locked", model.locked.reason));
  }
  fieldHelp(wrapper, control, model, handlers);
  if (model.isDefault && model.placeholder) {
    wrapper.appendChild(element("span", "field-default", "default"));
  }
  const issues = issuesFor(handlers.issues, model.path);
  if (issues.some((issue) => issue.severity === "error")) {
    const errors = element("div", "field-errors");
    errors.id = controlId(model.path) + "-errors";
    control.setAttribute("aria-invalid", "true");
    control.setAttribute("aria-describedby", controlId(model.path) + "-help " + errors.id);
    appendIssues(errors, issues);
    wrapper.appendChild(errors);
  } else {
    appendIssues(wrapper, issues);
  }
  return wrapper;
}

/**
 * Draw *models* as native labelled controls inside *container*.
 *
 * `handlers` names `onChange(path, value)`, `onUnset(path)`, `onYaml(path, text)`
 * and optionally holds the current `issues`.
 */
export function renderForm(container, models, handlers) {
  const issues = Array.isArray(handlers.issues) ? handlers.issues : [];
  const paths = models.map((model) => model.path);
  const orphans = unmatched(issues, paths);
  if (orphans.length) {
    container.appendChild(issueBlock(orphans));
  }
  for (const model of models) {
    container.appendChild(fieldNode(model, handlers));
  }
}
