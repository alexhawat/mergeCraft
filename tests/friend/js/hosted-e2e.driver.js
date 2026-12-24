/**
 * The hosted page's end-to-end driver.
 *
 * It is not named `*.test.js`, so a run over the test files does not pick it up.
 * `tests/friend/hosted/test_page_end_to_end.py` plays a session against the real
 * hosted app, writes every request and answer to the file named by
 * `FRIEND_HOSTED_TRANSCRIPT`, and runs this driver with `node --test`. The fake
 * host answers a request by its name, and only when a recorded entry pins the
 * body only an identical body matches.
 */

import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { installDom, allElements, textOf } from "./dom-stub.js";
import { createFakeHost, flush, prepareHostedPage } from "./fake-host.js";

const ORIGIN = "http://localhost:8787";

function control(root, labelText) {
  const label = allElements(root).find(
    (element) => element.tagName === "LABEL" && textOf(element).includes(labelText),
  );
  if (label) {
    const nested = label.querySelector("input, select, textarea");
    if (nested) {
      return nested;
    }
    const sibling = label.parentElement
      ? label.parentElement.querySelector("input, select, textarea")
      : null;
    if (sibling) {
      return sibling;
    }
  }
  const field = allElements(root).find(
    (element) => element.hasAttribute("data-field") && textOf(element).includes(labelText),
  );
  return field ? field.querySelector("input, select, textarea") : null;
}

function byAria(root, label) {
  return allElements(root).find((element) => element.getAttribute("aria-label") === label);
}

function byAriaPrefix(root, prefix) {
  return allElements(root).filter((element) =>
    String(element.getAttribute("aria-label") || "").startsWith(prefix),
  );
}

function buttonByText(root, text) {
  return allElements(root).find(
    (element) => (element.tagName === "BUTTON" || element.tagName === "A") && textOf(element) === text,
  );
}

function saveButton(root, needle) {
  return allElements(root).find(
    (element) =>
      (element.tagName === "BUTTON" || element.tagName === "A") &&
      textOf(element).toLowerCase().includes(needle.toLowerCase()),
  );
}

function modelControl(root) {
  return allElements(root).find(
    (element) =>
      (element.tagName === "INPUT" || element.tagName === "SELECT") &&
      element.value === "openai/gpt-5",
  );
}

test("the page plays the recorded session and sends the two saves", async () => {
  const path = process.env.FRIEND_HOSTED_TRANSCRIPT;
  assert.ok(path, "FRIEND_HOSTED_TRANSCRIPT must name the recorded transcript");
  const recorded = JSON.parse(readFileSync(path, "utf8"));

  const dom = installDom();
  const page = createFakeHost({
    origin: ORIGIN,
    answers: { transcript: recorded.messages },
    hash: "#/pipeline",
  });
  globalThis.window = page;
  const copy = prepareHostedPage({ origin: ORIGIN });
  try {
    await copy.import("hosted.js");
    await flush();
    const app = () => globalThis.document.getElementById("app");
    assert.deepEqual(page.violations, []);

    // ---- the preview panel reads a plan and asks my-ci to run it ----------
    page.location.hash = "#/save";
    await flush();
    const pull = byAria(app(), "Pull request");
    assert.ok(pull, "the preview panel offers the open pull requests");
    pull.value = "41";
    pull.fire("change");
    await flush();
    const planText = textOf(app());
    assert.ok(planText.includes("reviewer-2"), planText);
    assert.ok(planText.includes("anthropic/claude-sonnet"), planText);

    const run = buttonByText(app(), "Run the saved pipeline on this pull request");
    assert.ok(run, "the preview panel offers the try button");
    assert.equal(run.disabled, false, "the draft is clean, so try is enabled");
    run.fire("click");
    await flush();
    assert.ok(textOf(app()).includes(recorded.expected.run), textOf(app()));

    // ---- a template with a name per slot, then a parallel reviewer --------
    page.location.hash = "#/pipeline";
    await flush();
    buttonByText(app(), "Templates").fire("click");
    await flush();
    const template = byAria(app(), "Starter template");
    assert.ok(template, "the pipeline page offers the starter templates");
    template.value = "two-reviewers";
    template.fire("change");
    await flush();
    const names = byAriaPrefix(app(), "Credential for");
    assert.equal(names.length, 2, "the template asks for one name per slot");
    const credentials = ["OPENAI_API_KEY", "TEAM_B_API_KEY"];
    names.forEach((input, index) => {
      input.value = credentials[index];
      input.fire("change");
    });
    await flush();
    const apply = buttonByText(app(), "Apply template");
    assert.ok(apply, "the template entry has its Apply button");
    assert.equal(apply.disabled, false, "every slot has a name");
    apply.fire("click");
    await flush();

    const applied = page.sent("effective").at(-1).payload.pipeline;
    assert.equal(applied.length, 2);
    assert.deepEqual(applied.map((reviewer) => reviewer.after), [null, null]);
    assert.deepEqual(
      applied.map((reviewer) => reviewer.chain[0].credential),
      credentials,
    );

    const second = app().querySelector('[data-node="reviewer-2"]');
    assert.ok(second, "the second reviewer is drawn");
    second.fire("click");
    await flush();
    const inspector = app().querySelector(".inspector-pane");
    assert.ok(inspector, "the inspector is drawn");
    for (const label of ["Runs after", "Lens", "Required", "Timeout"]) {
      assert.ok(control(inspector, label), `the inspector has a ${label} control`);
    }
    const after = control(inspector, "Runs after");
    after.value = "reviewer";
    after.fire("change");
    await flush();
    assert.equal(page.sent("effective").at(-1).payload.pipeline[1].after, "reviewer");
    after.value = "";
    after.fire("change");
    await flush();
    assert.equal(page.sent("effective").at(-1).payload.pipeline[1].after, null);

    // ---- the two saves ---------------------------------------------------
    page.location.hash = "#/save";
    await flush();
    const text = textOf(app());
    assert.ok(text.includes("takes effect at the next run or retry"), text);

    const myCi = saveButton(app(), "my-ci");
    assert.ok(myCi, "the my-ci group is drawn");
    myCi.fire("click");
    await flush();
    const sentMyCi = page.sent("save-my-ci").at(-1);
    assert.ok(sentMyCi, "save-my-ci was sent");
    assert.deepEqual(sentMyCi.payload.settings, recorded.expected.settings);
    assert.equal(sentMyCi.payload.pipeline.length, 2);

    assert.deepEqual(page.violations, []);
  } finally {
    copy.cleanup();
    delete globalThis.window;
  }
});
