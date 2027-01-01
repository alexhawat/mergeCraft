import test from "node:test";
import assert from "node:assert/strict";

import { installDom, textOf } from "./dom-stub.js";

const FORMS = "../../../src/mergecraft/friend/static/forms.js";

const THRESHOLD_SCHEMA = {
  type: "object",
  properties: {
    failureThreshold: {
      type: "string",
      enum: ["major", "minor", "trivial"],
      title: "Failure threshold",
    },
  },
};

const WORDS = {
  major: "Major or Critical",
  minor: "Minor and above",
  trivial: "Any finding",
};

test("a locked field is disabled and shows its reason as text", async () => {
  installDom();
  const { fieldModels, renderForm } = await import(FORMS);
  const models = fieldModels(THRESHOLD_SCHEMA, { failureThreshold: "major" }, "");
  models[0].locked = { reason: "Set by my-ci; change it in the my-ci panel" };

  const container = document.createElement("div");
  renderForm(container, models, {
    issues: [],
    onChange() {},
    onUnset() {},
    onYaml() {},
  });

  const control = container.querySelector("select");
  assert.ok(control, "the enum is drawn as a select");
  assert.equal(control.disabled, true);
  assert.ok(textOf(container).includes("Set by my-ci; change it in the my-ci panel"));
});

test("optionLabel changes the text and not the value", async () => {
  installDom();
  const { fieldModels, renderForm } = await import(FORMS);
  const models = fieldModels(THRESHOLD_SCHEMA, { failureThreshold: "major" }, "");

  const container = document.createElement("div");
  renderForm(container, models, {
    issues: [],
    optionLabel: (path, value) => (path === "failureThreshold" ? WORDS[value] : value),
    onChange() {},
    onUnset() {},
    onYaml() {},
  });

  const select = container.querySelector("select");
  const options = select.children.filter((child) => child.tagName === "OPTION");
  assert.deepEqual(
    options.map((option) => option.value),
    ["major", "minor", "trivial"],
  );
  assert.deepEqual(
    options.map((option) => option.textContent),
    ["Major or Critical", "Minor and above", "Any finding"],
  );
});

test("without optionLabel or a lock the form is the base form", async () => {
  installDom();
  const { fieldModels, renderForm } = await import(FORMS);
  const models = fieldModels(THRESHOLD_SCHEMA, { failureThreshold: "minor" }, "");

  const container = document.createElement("div");
  renderForm(container, models, {
    issues: [],
    onChange() {},
    onUnset() {},
    onYaml() {},
  });

  const select = container.querySelector("select");
  const options = select.children.filter((child) => child.tagName === "OPTION");
  assert.deepEqual(
    options.map((option) => option.value),
    ["major", "minor", "trivial"],
  );
  assert.deepEqual(
    options.map((option) => option.textContent),
    ["major", "minor", "trivial"],
  );
  assert.equal(select.disabled, false);
});

test("every threshold explains its consequence separately from waiting, even when locked", async () => {
  installDom();
  const { fieldModels, renderForm } = await import(FORMS);
  const [model] = fieldModels(THRESHOLD_SCHEMA, { failureThreshold: "major" }, "");
  model.locked = { reason: "Managed by host policy" };
  const root = document.createElement("div");
  renderForm(root, [model], { issues: [] });
  const control = root.querySelector("select");
  assert.match(control.getAttribute("aria-description") || "", /Managed by host policy/);
  const help = Object.fromEntries(control.children.map((opt) =>
    [opt.getAttribute("data-help-id"), opt.getAttribute("title")]));
  assert.match(help["setting.failureThreshold.major"], /Major and critical findings fail/);
  assert.match(help["setting.failureThreshold.minor"], /Minor, major and critical findings fail/);
  assert.match(help["setting.failureThreshold.trivial"], /Any finding fails/);
  assert.match(textOf(root), /CI waits for review only when the separate/);
});
