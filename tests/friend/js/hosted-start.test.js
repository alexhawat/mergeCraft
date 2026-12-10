import test from "node:test";
import assert from "node:assert/strict";

import { installDom, allElements, textOf } from "./dom-stub.js";
import { createFakeHost, flush, PAGE_CONTRACT, prepareHostedPage } from "./fake-host.js";

const ORIGIN = "http://localhost:8787";
const READY = { contract: PAGE_CONTRACT, theme: "light", repo: "o/r", readOnly: false };

function stopAfterReady() {
  return { refuse: { load: { code: "cancelled", message: "stop here" } } };
}

async function start({ answers = {}, hash = "#/pipeline", insideFrame = true } = {}) {
  const dom = installDom();
  const page = createFakeHost({ origin: ORIGIN, answers, hash });
  if (!insideFrame) {
    page.parent = page;
  }
  globalThis.window = page;
  const copy = prepareHostedPage({ origin: ORIGIN });
  try {
    await copy.import("hosted.js");
    await flush();
  } catch (error) {
    copy.cleanup();
    delete globalThis.window;
    throw error;
  }
  return {
    page,
    dom,
    copy,
    done() {
      copy.cleanup();
      delete globalThis.window;
    },
  };
}

test("outside a frame the page draws the notice and posts nothing", async () => {
  const running = await start({ insideFrame: false, answers: { ready: READY } });
  try {
    assert.equal(running.page.messages().length, 0);
    assert.ok(textOf(running.dom.app).includes("This page works only inside my-ci"));
  } finally {
    running.done();
  }
});

test("the first message is ready with the contract the page speaks", async () => {
  const running = await start({ answers: { ready: READY, ...stopAfterReady() } });
  try {
    const first = running.page.messages()[0];
    assert.deepEqual(first, {
      friend: 1,
      id: 1,
      type: "ready",
      payload: { contract: PAGE_CONTRACT },
    });
    assert.equal(running.page.messages()[1].type, "load");
  } finally {
    running.done();
  }
});

test("a reply with another contract number draws a notice naming both numbers", async () => {
  const running = await start({
    answers: { ready: { ...READY, contract: PAGE_CONTRACT + 1 } },
  });
  try {
    const text = textOf(running.dom.app);
    assert.ok(text.includes(String(PAGE_CONTRACT)), text);
    assert.ok(text.includes(String(PAGE_CONTRACT + 1)), text);
    assert.equal(running.page.sent("load").length, 0);
  } finally {
    running.done();
  }
});

test("a ready refusal draws a notice", async () => {
  const running = await start({
    answers: { refuse: { ready: { code: "read-only", message: "this repository is not reviewable" } } },
  });
  try {
    const text = textOf(running.dom.app);
    assert.ok(text.includes("this repository is not reviewable"), text);
    assert.equal(running.page.sent("load").length, 0);
  } finally {
    running.done();
  }
});

test("a ready timeout draws a notice", async () => {
  const dom = installDom();
  const page = createFakeHost({ origin: ORIGIN, answers: {} });
  page.withhold();
  globalThis.window = page;
  const realSetTimeout = globalThis.setTimeout;
  const realClearTimeout = globalThis.clearTimeout;
  globalThis.setTimeout = (fn, ms, ...rest) => {
    if (ms === 20000) {
      queueMicrotask(fn);
      return 1;
    }
    return realSetTimeout(fn, ms, ...rest);
  };
  globalThis.clearTimeout = () => {};
  const copy = prepareHostedPage({ origin: ORIGIN });
  try {
    await copy.import("hosted.js");
    await flush();
    assert.ok(textOf(dom.app).length > 0);
    assert.equal(page.sent("load").length, 0);
  } finally {
    globalThis.setTimeout = realSetTimeout;
    globalThis.clearTimeout = realClearTimeout;
    copy.cleanup();
    delete globalThis.window;
  }
});

test("a theme reply and a theme event set the class, an unknown theme sets none", async () => {
  const running = await start({
    answers: { ready: { ...READY, theme: "dark" }, ...stopAfterReady() },
  });
  try {
    assert.equal(running.dom.documentElement.classList.contains("theme-dark"), true);

    running.page.forge({ data: { friend: 1, type: "theme", payload: { theme: "light" } } });
    await flush();
    assert.equal(running.dom.documentElement.classList.contains("theme-light"), true);
    assert.equal(running.dom.documentElement.classList.contains("theme-dark"), false);

    running.page.forge({ data: { friend: 1, type: "theme", payload: { theme: "sepia" } } });
    await flush();
    assert.equal(running.dom.documentElement.classList.contains("theme-light"), false);
    assert.equal(running.dom.documentElement.classList.contains("theme-dark"), false);
  } finally {
    running.done();
  }
});

test("a repository name holding markup is drawn as text", async () => {
  const markup = "o/<img onerror=alert(1)>";
  const running = await start({
    answers: { ready: { ...READY, repo: markup }, ...stopAfterReady() },
  });
  try {
    assert.ok(textOf(running.dom.app).includes(markup), textOf(running.dom.app));
    const images = allElements(running.dom.app).filter((element) => element.tagName === "IMG");
    assert.deepEqual(images, []);
  } finally {
    running.done();
  }
});

test("a ready reply without readOnly is a bad reply", async () => {
  const { readOnly: _drop, ...withoutReadOnly } = READY;
  const running = await start({ answers: { ready: withoutReadOnly } });
  try {
    assert.ok(textOf(running.dom.app).toLowerCase().includes("reply"));
    assert.equal(running.page.sent("load").length, 0);
  } finally {
    running.done();
  }
});

test("a ready reply with a fifth key is a bad reply", async () => {
  const running = await start({
    answers: { ready: { ...READY, extra: true } },
  });
  try {
    assert.ok(textOf(running.dom.app).toLowerCase().includes("reply"));
    assert.equal(running.page.sent("load").length, 0);
  } finally {
    running.done();
  }
});
