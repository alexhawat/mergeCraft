/**
 * The hosted page's draft model and reply checks: pure functions on plain data,
 * tested with `node --test`. Every reply the host sends is checked here by shape
 * before the page uses any part of it; a failure is a refusal with the code
 * `bad-reply`, and the draft is left alone.
 */

//: The most bytes a base configuration text may hold (contract 1, §4).
const BASE_TEXT_MAX = 512 * 1024;
//: The most chains and the most slots per chain contract 1 carries.
export const PIPELINE_LIMITS = { reviewers: 16, slots: 3 };
//: Where an item of the effective config comes from.
const ORIGINS = ["base", "my-ci", "fixed"];
//: The my-ci settings keys contract 1 carries.
const SETTINGS_KEYS = [
  "ciRequiresReview",
  "failureThreshold",
  "publishWorkflowReview",
  "review",
  "runBotPrs",
  "timeoutSeconds",
  "tokenCeiling",
];

function badReply(what) {
  const error = new Error(`my-ci's ${what} reply does not have the shape this page expects`);
  error.code = "bad-reply";
  return error;
}

function isObject(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function hasExactKeys(value, keys) {
  if (!isObject(value)) {
    return false;
  }
  const actual = Object.keys(value).sort();
  const expected = [...keys].sort();
  return actual.length === expected.length && actual.every((key, index) => key === expected[index]);
}

function isText(value, max) {
  return typeof value === "string" && value.length <= max;
}

function isRepoName(value) {
  if (!isText(value, 2000)) {
    return false;
  }
  const parts = value.split("/");
  return parts.length === 2 && parts[0].length > 0 && parts[1].length > 0;
}

function isBaseRevision(value) {
  return (
    hasExactKeys(value, ["branch", "commit", "error", "present"]) &&
    isText(value.branch, 200) &&
    typeof value.commit === "string" &&
    /^[0-9a-f]{40}$/.test(value.commit) &&
    typeof value.present === "boolean" &&
    (value.error === null || isText(value.error, 2000))
  );
}

function isEffectiveBase(value) {
  return (
    hasExactKeys(value, ["branch", "commit", "present"]) &&
    isText(value.branch, 200) &&
    typeof value.commit === "string" &&
    /^[0-9a-f]{40}$/.test(value.commit) &&
    typeof value.present === "boolean"
  );
}

function isOrigins(value) {
  if (!hasExactKeys(value, ["agents", "keys"])) {
    return false;
  }
  for (const table of [value.agents, value.keys]) {
    if (!isObject(table)) {
      return false;
    }
    for (const origin of Object.values(table)) {
      if (!ORIGINS.includes(origin)) {
        return false;
      }
    }
  }
  return true;
}

function isFixed(value) {
  if (!Array.isArray(value) || value.length > 64) {
    return false;
  }
  return value.every(
    (entry) => hasExactKeys(entry, ["key", "reason", "value"]) && isText(entry.reason, 2000),
  );
}

function isBlocker(value) {
  if (!isObject(value)) {
    return false;
  }
  const keys = Object.keys(value).sort();
  if (!keys.every((key) => ["agent", "code", "message", "slot"].includes(key))) {
    return false;
  }
  const agent = value.agent;
  const slot = value.slot;
  return (
    isText(value.code, 200) &&
    isText(value.message, 2000) &&
    (agent === undefined || agent === null || isText(agent, 200)) &&
    (slot === undefined || slot === null || Number.isInteger(slot))
  );
}

function isSecretNames(value) {
  return (
    Array.isArray(value) &&
    value.length <= 1000 &&
    value.every((name) => isText(name, 101) && /^[A-Z][A-Z0-9_]{0,100}$/.test(name))
  );
}

function checkEffective(payload) {
  if (
    !hasExactKeys(payload, [
      "base",
      "blockers",
      "config",
      "fixed",
      "origins",
      "secretNames",
    ])
  ) {
    throw badReply("effective");
  }
  if (
    !isObject(payload.config) ||
    !isOrigins(payload.origins) ||
    !isEffectiveBase(payload.base) ||
    !isFixed(payload.fixed) ||
    !isSecretNames(payload.secretNames)
  ) {
    throw badReply("effective");
  }
  if (!Array.isArray(payload.blockers) || payload.blockers.length > 200) {
    throw badReply("effective");
  }
  if (!payload.blockers.every(isBlocker)) {
    throw badReply("effective");
  }
  return payload;
}

function checkCheck(payload) {
  if (!hasExactKeys(payload, ["document", "issues"])) {
    throw badReply("check");
  }
  if (!Array.isArray(payload.issues)) {
    throw badReply("check");
  }
  if (payload.document !== null && !isObject(payload.document)) {
    throw badReply("check");
  }
  return payload;
}

function checkView(payload) {
  if (!isObject(payload)) {
    throw badReply("view");
  }
  for (const key of ["agents", "issues", "stages"]) {
    if (!Array.isArray(payload[key])) {
      throw badReply("view");
    }
  }
  if (!isObject(payload.layout) || !isObject(payload.layout.nodes)) {
    throw badReply("view");
  }
  return payload;
}

function checkReady(payload) {
  if (!hasExactKeys(payload, ["contract", "readOnly", "repo", "theme"])) {
    throw badReply("ready");
  }
  if (typeof payload.contract !== "number" || typeof payload.readOnly !== "boolean") {
    throw badReply("ready");
  }
  if (!["light", "dark"].includes(payload.theme) || !isRepoName(payload.repo)) {
    throw badReply("ready");
  }
  return payload;
}

function checkLoad(payload) {
  if (
    !hasExactKeys(payload, [
      "base",
      "baseText",
      "pipeline",
      "revision",
      "secretNames",
      "settings",
    ])
  ) {
    throw badReply("load");
  }
  if (payload.baseText !== null && !isText(payload.baseText, BASE_TEXT_MAX)) {
    throw badReply("load");
  }
  if (!isBaseRevision(payload.base)) {
    throw badReply("load");
  }
  if (!isSettings(payload.settings) || !isPipeline(payload.pipeline)) {
    throw badReply("load");
  }
  if (!isSecretNames(payload.secretNames) || !isText(payload.revision, 2000)) {
    throw badReply("load");
  }
  return payload;
}

function isSettings(value) {
  if (!hasExactKeys(value, SETTINGS_KEYS)) {
    return false;
  }
  return (
    typeof value.review === "boolean" &&
    ["major", "minor", "trivial"].includes(value.failureThreshold) &&
    typeof value.ciRequiresReview === "boolean" &&
    Number.isInteger(value.timeoutSeconds) &&
    value.timeoutSeconds >= 60 &&
    value.timeoutSeconds <= 3000 &&
    (value.tokenCeiling === null ||
      (Number.isInteger(value.tokenCeiling) &&
        value.tokenCeiling >= 1 &&
        value.tokenCeiling <= 100000000)) &&
    typeof value.publishWorkflowReview === "boolean" &&
    typeof value.runBotPrs === "boolean"
  );
}

function isSlot(value) {
  if (!hasExactKeys(value, ["credential", "label", "model"])) {
    return false;
  }
  const label = typeof value.label === "string" ? value.label.trim() : "";
  return (
    label.length >= 1 &&
    label.length <= 80 &&
    isText(value.model, 180) &&
    value.model.length > 0 &&
    isText(value.credential, 101) &&
    /^(?:[A-Z][A-Z0-9_]*_)?API_KEY$/.test(value.credential)
  );
}

function isPipeline(value) {
  if (!Array.isArray(value) || value.length > PIPELINE_LIMITS.reviewers) {
    return false;
  }
  return value.every(
    (chain) =>
      Array.isArray(chain) &&
      chain.length >= 1 &&
      chain.length <= PIPELINE_LIMITS.slots &&
      chain.every(isSlot),
  );
}

/**
 * Check one reply's payload by shape; return it unchanged or throw a
 * `bad-reply` error.
 */
export function checkReply(type, payload) {
  if (type === "ready") {
    return checkReady(payload);
  }
  if (type === "load") {
    return checkLoad(payload);
  }
  if (type === "effective") {
    return checkEffective(payload);
  }
  if (type === "check") {
    return checkCheck(payload);
  }
  if (type === "view") {
    return checkView(payload);
  }
  throw badReply(type);
}

function badOperation(message) {
  const error = new Error(message);
  error.code = "bad-op";
  return error;
}

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

/** Return the index a my-ci agent name has in the draft's pipeline. */
export function chainIndexFor(name) {
  if (name === "reviewer") {
    return 0;
  }
  const match = /^reviewer-(\d+)$/.exec(String(name));
  if (!match) {
    return -1;
  }
  return Number(match[1]) - 1;
}

function chainFor(pipeline, name) {
  const index = chainIndexFor(name);
  if (index < 0 || index >= pipeline.length) {
    throw badOperation(`no reviewer named ${name}`);
  }
  return index;
}

/**
 * Apply one my-ci pipeline operation to *pipeline*; return a new pipeline and
 * leave *pipeline* unchanged. An out-of-range index is a `bad-op` refusal.
 */
export function applyPipelineOperation(pipeline, operation) {
  const next = clone(pipeline || []);
  const kind = operation && operation.kind;
  if (kind === "pipeline.add") {
    if (!Number.isInteger(operation.index) || operation.index < 0 || operation.index > next.length) {
      throw badOperation("pipeline.add is out of range");
    }
    next.splice(operation.index, 0, clone(operation.chain || []));
    return next;
  }
  if (kind === "pipeline.remove") {
    if (!Number.isInteger(operation.index) || operation.index < 0 || operation.index >= next.length) {
      throw badOperation("pipeline.remove is out of range");
    }
    next.splice(operation.index, 1);
    return next;
  }
  if (kind === "pipeline.move") {
    if (
      !Number.isInteger(operation.from) ||
      !Number.isInteger(operation.to) ||
      operation.from < 0 ||
      operation.to < 0 ||
      operation.from >= next.length ||
      operation.to >= next.length
    ) {
      throw badOperation("pipeline.move is out of range");
    }
    const [chain] = next.splice(operation.from, 1);
    next.splice(operation.to, 0, chain);
    return next;
  }
  if (kind === "slot.set") {
    const index = chainFor(next, operation.reviewer);
    const chain = next[index];
    if (!Number.isInteger(operation.index) || operation.index < 0 || operation.index > chain.length) {
      throw badOperation("slot.set is out of range");
    }
    chain.splice(operation.index, operation.index === chain.length ? 0 : 1, clone(operation.slot));
    return next;
  }
  if (kind === "slot.remove") {
    const index = chainFor(next, operation.reviewer);
    const chain = next[index];
    if (
      !Number.isInteger(operation.index) ||
      operation.index < 0 ||
      operation.index >= chain.length ||
      chain.length === 1
    ) {
      throw badOperation("slot.remove would leave an empty chain");
    }
    chain.splice(operation.index, 1);
    return next;
  }
  if (kind === "slot.move") {
    const index = chainFor(next, operation.reviewer);
    const chain = next[index];
    if (
      !Number.isInteger(operation.from) ||
      !Number.isInteger(operation.to) ||
      operation.from < 0 ||
      operation.to < 0 ||
      operation.from >= chain.length ||
      operation.to >= chain.length
    ) {
      throw badOperation("slot.move is out of range");
    }
    const [slot] = chain.splice(operation.from, 1);
    chain.splice(operation.to, 0, slot);
    return next;
  }
  if (kind === "agent.convert") {
    next.push(clone(operation.chain || []));
    return next;
  }
  throw badOperation(`unknown pipeline operation ${kind}`);
}

/** Apply one my-ci settings operation to *settings*; return a new object. */
export function applySettingsOperation(settings, operation) {
  const next = clone(settings || {});
  if (!operation || operation.kind !== "settings.set") {
    throw badOperation(`unknown settings operation ${operation && operation.kind}`);
  }
  const parts = String(operation.path || "").split(".");
  if (!parts.length || parts.some((part) => part === "")) {
    throw badOperation("settings.set needs a path");
  }
  let node = next;
  for (const part of parts.slice(0, -1)) {
    if (!isObject(node[part])) {
      node[part] = {};
    }
    node = node[part];
  }
  node[parts[parts.length - 1]] = operation.value === undefined ? null : clone(operation.value);
  return next;
}

function longestKeyOrigin(path, keys) {
  const parts = String(path || "").split(".");
  for (let length = parts.length; length > 0; length -= 1) {
    const prefix = parts.slice(0, length).join(".");
    if (Object.prototype.hasOwnProperty.call(keys, prefix)) {
      return keys[prefix];
    }
  }
  return "base";
}

/**
 * Return who owns *operation* (§6.2), from the last `Effective`'s origins.
 */
export function ownerOf(operation, origins) {
  const kind = operation && operation.kind;
  const agents = (origins && origins.agents) || {};
  const keys = (origins && origins.keys) || {};
  if (kind === "pipeline.add" || kind === "pipeline.remove" || kind === "pipeline.move") {
    return "my-ci";
  }
  if (kind === "slot.set" || kind === "slot.remove" || kind === "slot.move") {
    return "my-ci";
  }
  if (kind === "settings.set" || kind === "agent.convert") {
    return "my-ci";
  }
  if (kind === "skipPaths.set") {
    return "base";
  }
  if (kind === "stage.set") {
    return longestKeyOrigin(operation.path, keys);
  }
  if (typeof kind === "string" && kind.startsWith("agent.")) {
    const name = operation.name;
    return Object.prototype.hasOwnProperty.call(agents, name) ? agents[name] : "base";
  }
  if (typeof kind === "string" && kind.startsWith("chain.")) {
    const name = operation.name;
    return Object.prototype.hasOwnProperty.call(agents, name) ? agents[name] : "base";
  }
  return "unknown";
}

/**
 * Run *run* at most once at a time; while one runs, keep only the newest draft.
 * A dropped draft's promise resolves `undefined` so its caller never hangs.
 */
export function createRefresher(run) {
  let running = false;
  let pending = null;

  function pump() {
    if (running || pending === null) {
      return;
    }
    const entry = pending;
    pending = null;
    running = true;
    let result;
    try {
      result = run(entry.draft);
    } catch (error) {
      running = false;
      entry.reject(error);
      pump();
      return;
    }
    Promise.resolve(result)
      .then(
        (value) => entry.resolve(value),
        (error) => entry.reject(error),
      )
      .finally(() => {
        running = false;
        pump();
      });
  }

  return function schedule(draft) {
    return new Promise((resolve, reject) => {
      if (pending !== null) {
        pending.resolve(undefined);
      }
      pending = { draft, resolve, reject };
      pump();
    });
  };
}

function lockReason(path, effective) {
  const keys = (effective.origins && effective.origins.keys) || {};
  const origin = longestKeyOrigin(path, keys);
  if (origin === "fixed") {
    const entry = (effective.fixed || []).find(
      (item) => item.key === path || path.startsWith(`${item.key}.`),
    );
    return { reason: entry ? entry.reason : "my-ci fixes this setting" };
  }
  if (origin === "my-ci") {
    return { reason: "Set by my-ci; change it in the my-ci panel" };
  }
  return null;
}

function lockModel(model, effective) {
  if (model.kind === "group") {
    return { ...model, children: model.children.map((child) => lockModel(child, effective)) };
  }
  const locked = lockReason(model.path, effective);
  return locked ? { ...model, locked } : model;
}

/**
 * Return *models* with a `locked` reason for the keys my-ci fixes or owns.
 */
export function lockFields(models, effective) {
  return (models || []).map((model) => lockModel(model, effective));
}

/**
 * Return the credential names draft slots use that the host does not store.
 */
export function missingKeys(draft) {
  const stored = new Set((draft && draft.secretNames) || []);
  const missing = [];
  for (const chain of (draft && draft.pipeline) || []) {
    for (const slot of chain || []) {
      if (slot && slot.credential && !stored.has(slot.credential) && !missing.includes(slot.credential)) {
        missing.push(slot.credential);
      }
    }
  }
  return missing;
}
