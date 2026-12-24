/**
 * The hosted page's end-to-end driver.
 *
 * It is not named `*.test.js`, so a run over the test files does not pick it up.
 * `tests/friend/hosted/test_page_end_to_end.py` plays a session against the real
 * hosted app, writes every request and answer to the file named by
 * `FRIEND_HOSTED_TRANSCRIPT`, and runs this driver with `node --test`. The fake
 * host answers only a request whose name and body equal a recorded one.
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

function saveButton(root, needle) {
  return allElements(root).find(
    (element) =>
      (element.tagName === "BUTTON" || element.tagName === "A") &&
      textOf(element).toLowerCase().includes(needle.toLowerCase()),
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

    const reviewer = app().querySelector('[data-node="reviewer"]');
    assert.ok(reviewer, "the reviewer node is drawn");
    reviewer.fire("click");
    await flush();
    const model = allElements(app()).find(
      (element) => element.tagName === "INPUT" && element.value === "openai/gpt-5",
    );
    assert.ok(model, "the reviewer's model input is drawn");
    model.value = "anthropic/claude-sonnet";
    model.fire("change");
    await flush();

    const verifier = app().querySelector('[data-node="verifier"]');
    assert.ok(verifier, "the verifier node is drawn");
    verifier.fire("click");
    await flush();
    const required = control(app(), "Required");
    assert.ok(required, "the verifier's Required control is drawn");
    required.checked = true;
    required.fire("change");
    await flush();

    page.location.hash = "#/save";
    await flush();
    const text = textOf(app());
    assert.ok(text.includes("takes effect at the next run or retry"), text);
    assert.ok(text.includes("takes effect after the pull request merges"), text);

    const myCi = saveButton(app(), "my-ci");
    assert.ok(myCi, "the my-ci group is drawn");
    myCi.fire("click");
    await flush();
    const sentMyCi = page.sent("save-my-ci").at(-1);
    assert.ok(sentMyCi, "save-my-ci was sent");
    assert.deepEqual(sentMyCi.payload.settings, recorded.expected.settings);
    assert.deepEqual(sentMyCi.payload.pipeline, recorded.expected.pipeline);

    const base = saveButton(app(), "pull request");
    assert.ok(base, "the base group is still drawn after a cancelled save");
    base.fire("click");
    await flush();
    const sentBase = page.sent("save-base").at(-1);
    assert.ok(sentBase, "save-base was sent");
    assert.equal(sentBase.payload.configText, recorded.expected.configText);
    assert.equal(sentBase.payload.baseCommit, recorded.expected.baseCommit);

    assert.deepEqual(page.violations, []);
  } finally {
    copy.cleanup();
    delete globalThis.window;
  }
});
