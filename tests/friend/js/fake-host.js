/**
 * A fake host for the hosted page tests (the message-bridge counterpart).
 *
 * `createFakeHost({origin, answers})` returns the window the page sees. Its
 * `parent.postMessage` records every `(message, targetOrigin)` and answers
 * through the `message` listener the page registered, exactly as the host page
 * would. An answer that is a function is called with the message payload and the
 * count of messages of that type so far (the first is 1); `answers.compute` is
 * called with the compute name, the body and the same count. It can withhold an
 * answer, forge one from another window or origin, add a key or deliver twice.
 * With `answers.transcript` it answers a request only when its name equals a
 * recorded entry's and the entry's recorded body (when it has one) equals the
 * request's, and records a violation otherwise; an entry without a body matches
 * any body.
 *
 * `prepareHostedPage({origin})` copies the static modules beside a generated
 * `host-origin.js`, which is the one module the hosted app generates at run
 * time rather than shipping. Tests import the page from the copy.
 */

import { cpSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = join(HERE, "..", "..", "..");
const STATIC = join(REPO, "src", "mergecraft", "friend", "static");
const HOSTED_INIT = join(REPO, "src", "mergecraft", "friend", "hosted", "__init__.py");

/**
 * The contract number the page speaks, read from the product so a test says
 * nothing the product does not. A fixture answers `ready` with this number.
 */
export const PAGE_CONTRACT = Number(
  /CONTRACT_VERSION\s*=\s*(\d+)/.exec(readFileSync(HOSTED_INIT, "utf8"))[1],
);

/** Return the chain of reviewer *index*, in either pipeline shape. */
export function chainAt(pipeline, index) {
  const reviewer = (pipeline || [])[index];
  if (!reviewer) {
    return [];
  }
  return Array.isArray(reviewer) ? reviewer : reviewer.chain || [];
}

/** Return slot *slotIndex* of reviewer *index*, in either pipeline shape. */
export function slotAt(pipeline, index, slotIndex = 0) {
  return chainAt(pipeline, index)[slotIndex];
}

const COMPUTE_PATHS = {
  check: "/api/hosted/check",
  edit: "/api/hosted/edit",
  view: "/api/hosted/view",
  route: "/api/hosted/route",
  "stage-schema": "/api/hosted/stages/schema",
  "stage-render": "/api/hosted/stages/render",
  "stage-parse": "/api/hosted/stages/parse",
};

function deepEqual(left, right) {
  if (left === right) {
    return true;
  }
  if (Array.isArray(left) || Array.isArray(right)) {
    if (!Array.isArray(left) || !Array.isArray(right) || left.length !== right.length) {
      return false;
    }
    return left.every((item, index) => deepEqual(item, right[index]));
  }
  if (left && right && typeof left === "object" && typeof right === "object") {
    const leftKeys = Object.keys(left).sort();
    const rightKeys = Object.keys(right).sort();
    if (!deepEqual(leftKeys, rightKeys)) {
      return false;
    }
    return leftKeys.every((key) => deepEqual(left[key], right[key]));
  }
  return false;
}

function messageName(message) {
  if (message.type === "compute") {
    return message.payload && message.payload.name;
  }
  return message.type;
}

function messageBody(message) {
  if (message.type === "compute") {
    return message.payload && message.payload.body;
  }
  return message.payload;
}

function findIn(values, predicate) {
  return (values || []).find(predicate);
}

/**
 * Build a window-like object the page can run against, plus the host behind it.
 */
export function createFakeHost({ origin, answers = {}, hash = "#/pipeline" } = {}) {
  const posted = [];
  const violations = [];
  const listeners = new Map();
  const calls = new Map();
  let holding = false;

  function emit(name, event) {
    for (const handler of listeners.get(name) || []) {
      handler(event);
    }
  }

  const page = {
    origin,
    posted,
    violations,
    location: {
      pathname: "/",
      search: "",
      _hash: hash,
      get hash() {
        return this._hash;
      },
      set hash(value) {
        this._hash = String(value);
        emit("hashchange", { type: "hashchange", target: page.location });
      },
    },
    history: {
      replaceState(_state, _title, url) {
        const index = String(url).indexOf("#");
        page.location._hash = index >= 0 ? String(url).slice(index) : "";
      },
      pushState(_state, _title, url) {
        const index = String(url).indexOf("#");
        page.location._hash = index >= 0 ? String(url).slice(index) : "";
      },
    },
    addEventListener(name, handler) {
      const current = listeners.get(name) || [];
      current.push(handler);
      listeners.set(name, current);
    },
    removeEventListener(name, handler) {
      listeners.set(
        name,
        (listeners.get(name) || []).filter((item) => item !== handler),
      );
    },
    withhold() {
      holding = true;
    },
    resume() {
      holding = false;
    },
    messages() {
      return posted.map((entry) => entry.message);
    },
    sent(type) {
      return posted.map((entry) => entry.message).filter((message) => message.type === type);
    },
    deliver(event) {
      emit("message", {
        source: page.parent,
        origin,
        data: undefined,
        ...event,
      });
    },
    reply(message, overrides = {}) {
      page.deliver({
        data: { friend: 1, id: message.id, ok: true, payload: {}, ...overrides.data },
        ...overrides,
      });
    },
    forge(overrides = {}) {
      page.deliver({
        source: overrides.source === undefined ? page.parent : overrides.source,
        origin: overrides.origin === undefined ? origin : overrides.origin,
        data: overrides.data,
      });
    },
  };

  const host = {
    postMessage(message, targetOrigin) {
      posted.push({ message, targetOrigin });
      if (targetOrigin !== origin) {
        violations.push({
          kind: "target-origin",
          message,
          targetOrigin,
        });
      }
      if (holding) {
        return;
      }
      setImmediate(() => respond(message));
    },
  };
  page.parent = host;

  function transcriptEntry(message) {
    const name = messageName(message);
    const body = messageBody(message);
    return findIn(answers.transcript, (entry) => {
      if (entry.name !== name) {
        return false;
      }
      return entry.body === undefined || deepEqual(entry.body, body);
    });
  }

  function recordedStatus(entry) {
    return typeof entry.status === "number" ? entry.status : 200;
  }

  function answerFor(message) {
    const count = (calls.get(message.type) || 0) + 1;
    calls.set(message.type, count);
    if (answers.refuse && answers.refuse[message.type]) {
      return { ok: false, error: answers.refuse[message.type] };
    }
    if (Array.isArray(answers.transcript)) {
      const entry = transcriptEntry(message);
      if (!entry) {
        violations.push({
          kind: "unrecorded-request",
          name: messageName(message),
          body: messageBody(message),
        });
        return {
          ok: false,
          error: {
            code: "no-recorded-answer",
            message: `no recorded answer for ${messageName(message)}`,
          },
        };
      }
      if (recordedStatus(entry) >= 400) {
        const error = (entry.answer && entry.answer.error) || {
          code: "recorded-error",
          message: "recorded refusal",
        };
        return { ok: false, error };
      }
      return { ok: true, payload: entry.answer };
    }
    if (message.type === "compute") {
      const name = message.payload && message.payload.name;
      if (typeof answers.compute === "function") {
        const payload = answers.compute(name, message.payload.body, count);
        if (payload && payload.__refuse) {
          return { ok: false, error: payload.__refuse };
        }
        return { ok: true, payload };
      }
      if (answers.compute && answers.compute[name] !== undefined) {
        return { ok: true, payload: answers.compute[name] };
      }
      violations.push({
        kind: "no-compute-answer",
        name,
        body: message.payload && message.payload.body,
      });
      return {
        ok: false,
        error: { code: "no-recorded-answer", message: `no answer for ${name}` },
      };
    }
    if (answers[message.type] !== undefined) {
      const value = answers[message.type];
      const payload = typeof value === "function" ? value(message.payload, count) : value;
      return { ok: true, payload };
    }
    if (message.type === "ready") {
      return {
        ok: true,
        payload: { contract: PAGE_CONTRACT, theme: "light", repo: "o/r", readOnly: false },
      };
    }
    if (message.type === "load") {
      return {
        ok: true,
        payload: {
          settings: {},
          pipeline: [],
          revision: "r1",
          baseText: null,
          base: { branch: "main", commit: "0".repeat(40), present: true, error: null },
          secretNames: [],
        },
      };
    }
    if (message.type === "effective") {
      return { ok: true, payload: answers.effective || {} };
    }
    if (message.type === "save-my-ci") {
      return { ok: true, payload: { revision: "r2" } };
    }
    if (message.type === "save-base") {
      return { ok: true, payload: { url: "https://example.invalid/pull/1", number: 1 } };
    }
    if (message.type === "set-key") {
      return { ok: true, payload: { stored: true } };
    }
    if (message.type === "open" || message.type === "dirty") {
      return { ok: true, payload: {} };
    }
    return { ok: false, error: { code: "unknown-type", message: message.type } };
  }

  function respond(message) {
    const answer = answerFor(message);
    page.deliver({
      source: page.parent,
      origin,
      data: {
        friend: 1,
        id: message.id,
        ok: answer.ok,
        ...(answer.ok ? { payload: answer.payload } : { error: answer.error }),
      },
    });
  }

  return page;
}

/** Copy the static modules and generate the host-origin module into a temp dir. */
export function prepareHostedPage({ origin } = {}) {
  const root = mkdtempSync(join(tmpdir(), "friend-hosted-"));
  const directory = join(root, "static");
  cpSync(STATIC, directory, { recursive: true });
  writeFileSync(
    join(directory, "host-origin.js"),
    `export const HOST_ORIGIN = ${JSON.stringify(origin)};\n`,
    "utf8",
  );
  let counter = 0;
  return {
    directory,
    file(relative) {
      return join(directory, relative);
    },
    async import(relative = "hosted.js") {
      counter += 1;
      const url = pathToFileURL(join(directory, relative));
      url.searchParams.set("case", String(counter));
      return import(url.href);
    },
    cleanup() {
      rmSync(root, { recursive: true, force: true });
    },
  };
}

/** Let every queued microtask and setImmediate answer run. */
export async function flush(rounds = 25) {
  for (let index = 0; index < rounds; index += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

/** The compute path a message name is sent to, when one is recorded. */
export function computePath(name) {
  return COMPUTE_PATHS[name] || null;
}
