/**
 * The hosted page's only way out: a fixed message set to the parent window at
 * the one origin the server generated. It posts nothing elsewhere, and it
 * compares the source and the origin of every message before it reads the data,
 * so a reply from another window or another site changes nothing. A reply is
 * accepted only while its id is pending and only in the shape the contract
 * names; anything else is dropped silently.
 */

import { checkReply } from "./hosted-model.js";

//: The message kind every message carries (contract 1).
const FRIEND = 1;
//: How long a compute request waits for its answer, in milliseconds.
const TIMEOUT_MS = 20000;
//: The requests that wait on a person in the host and so never time out.
const NO_TIMEOUT = new Set(["save-my-ci", "save-base", "set-key", "try"]);
//: The host events the page listens for.
const HOST_EVENTS = new Set(["theme", "reload", "closing"]);
//: The stage paths the page may ask the compute API for.
const STAGE_PATHS = [
  { pattern: /^\/api\/stages\/([^/]+)\/schema$/, name: "stage-schema" },
  { pattern: /^\/api\/stages\/render$/, name: "stage-render" },
  { pattern: /^\/api\/stages\/parse$/, name: "stage-parse" },
];

function refusal(code, message) {
  const error = new Error(message);
  error.code = code;
  return error;
}

function exactKeys(value, keys) {
  if (!value || typeof value !== "object") {
    return false;
  }
  const actual = Object.keys(value).sort();
  const expected = [...keys].sort();
  return actual.length === expected.length && actual.every((key, index) => key === expected[index]);
}

function isReply(data) {
  if (!exactKeys(data, data.ok === true ? ["friend", "id", "ok", "payload"] : ["error", "friend", "id", "ok"])) {
    return false;
  }
  if (data.friend !== FRIEND) {
    return false;
  }
  if (data.ok === false) {
    const error = data.error;
    if (!exactKeys(error, ["code", "message"])) {
      return false;
    }
    return typeof error.code === "string" && typeof error.message === "string";
  }
  return typeof data.id === "number";
}

function isHostEvent(data) {
  return (
    exactKeys(data, ["friend", "type", "payload"]) &&
    data.friend === FRIEND &&
    typeof data.type === "string" &&
    HOST_EVENTS.has(data.type)
  );
}

/**
 * Create the bridge over *windowLike*, posting only to its parent at
 * *hostOrigin*. *timers* exists so tests can drive the clock.
 */
export function createBridge(windowLike, hostOrigin, timers = {}) {
  const clock = {
    setTimeout: (callback, ms) => globalThis.setTimeout(callback, ms),
    clearTimeout: (handle) => globalThis.clearTimeout(handle),
    ...timers,
  };
  const pending = new Map();
  const hostListeners = [];
  let nextId = 0;
  let workspaceReady = false;
  let closed = false;

  function settle(id, data) {
    const entry = pending.get(id);
    if (!entry) {
      return;
    }
    if (entry.type === "workspace" && data.ok !== false &&
        (data.ok !== true || !exactKeys(data.payload, ["handled"]) || data.payload.handled !== true)) {
      return;
    }
    if (entry.type === "ready" && data.ok === true && !closed) {
      try {
        workspaceReady = checkReply("ready", data.payload).contract === entry.contract;
      } catch {
        workspaceReady = false;
      }
    }
    pending.delete(id);
    if (entry.timer !== undefined) {
      clock.clearTimeout(entry.timer);
    }
    if (data.ok) {
      entry.resolve(data.payload);
    } else {
      entry.reject(refusal(data.error.code, data.error.message));
    }
  }

  windowLike.addEventListener("message", (event) => {
    if (event.source !== windowLike.parent || event.origin !== hostOrigin) {
      return;
    }
    const data = event.data;
    if (isReply(data)) {
      settle(data.id, data);
      return;
    }
    if (isHostEvent(data)) {
      if (data.type === "closing") {
        closed = true;
        workspaceReady = false;
        for (const [id, entry] of pending) {
          if (entry.type === "workspace") {
            settle(id, { ok: false, error: { code: "closing", message: "Session closed" } });
          }
        }
      }
      for (const listener of hostListeners) {
        listener(data);
      }
    }
  });

  function request(type, payload) {
    if (type === "ready") workspaceReady = false;
    if (type === "workspace") {
      if (!workspaceReady || !exactKeys(payload, ["action"]) ||
          !["search", "expand", "restore"].includes(payload.action)) {
        return Promise.reject(refusal("bad-request", "Invalid workspace request"));
      }
      payload = { action: payload.action };
    }
    nextId += 1;
    const id = nextId;
    const message = { friend: FRIEND, id, type, payload };
    const promise = new Promise((resolve, reject) => {
      const entry = { type, contract: payload?.contract, resolve, reject, timer: undefined };
      pending.set(id, entry);
      if (!NO_TIMEOUT.has(type)) {
        entry.timer = clock.setTimeout(() => {
          if (pending.delete(id)) {
            reject(refusal("host-timeout", `my-ci did not answer ${type} in 20 s`));
          }
        }, TIMEOUT_MS);
      }
    });
    windowLike.parent.postMessage(message, hostOrigin);
    return promise;
  }

  function onHostEvent(listener) {
    hostListeners.push(listener);
  }

  return { call: stageApi(request), request, onHostEvent };
}


/** Restrict shared stage forms to the same compute routes on either host. */
export function stageApi(request) {
  return function call(path, options = {}) {
    for (const entry of STAGE_PATHS) {
      const match = entry.pattern.exec(path);
      if (!match) {
        continue;
      }
      const body = options.body === undefined ? {} : { ...options.body };
      if (entry.name === "stage-schema") {
        return request("compute", { name: entry.name, body: { id: match[1] } });
      }
      return request("compute", { name: entry.name, body });
    }
    return Promise.reject(
      refusal("not-in-hosted-mode", `${path} is not a hosted compute route`),
    );
  };
}
