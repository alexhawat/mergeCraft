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

export function isCredentialName(value) {
  return isText(value, 101) && /^(?:[A-Z][A-Z0-9_]*_)?API_KEY$/.test(value);
}

export function isSlot(value) {
  if (!hasExactKeys(value, ["credential", "label", "model"])) {
    return false;
  }
  const label = typeof value.label === "string" ? value.label.trim() : "";
  return (
    label.length >= 1 &&
    label.length <= 80 &&
    isText(value.model, 180) &&
    value.model.length > 0 &&
    isCredentialName(value.credential)
  );
}

//: The words a plan row may carry for whether it runs.
const RUNS = ["yes", "decided-at-run-time"];
//: The keys one contract 2 reviewer carries.
const REVIEWER_KEYS = [
  "after",
  "chain",
  "label",
  "lens",
  "name",
  "required",
  "timeoutSeconds",
];
//: The keys one plan row carries.
const PLAN_ROW_KEYS = [
  "agent",
  "credential",
  "firstModel",
  "lens",
  "origin",
  "required",
  "runs",
];

function isChain(value) {
  return (
    Array.isArray(value) &&
    value.length >= 1 &&
    value.length <= PIPELINE_LIMITS.slots &&
    value.every(isSlot)
  );
}

function isReviewer(value) {
  if (!hasExactKeys(value, REVIEWER_KEYS)) {
    return false;
  }
  const name = value.name;
  if (name !== null && !(isText(name, 32) && /^[a-z][a-z0-9_-]{0,31}$/.test(name))) {
    return false;
  }
  const label = typeof value.label === "string" ? value.label.trim() : "";
  if (label.length < 1 || label.length > 80) {
    return false;
  }
  if (value.after !== null && !isText(value.after, 32)) {
    return false;
  }
  if (value.lens !== null && !isText(value.lens, 80)) {
    return false;
  }
  if (typeof value.required !== "boolean") {
    return false;
  }
  if (
    value.timeoutSeconds !== null &&
    !(Number.isInteger(value.timeoutSeconds) && value.timeoutSeconds >= 60 && value.timeoutSeconds <= 900)
  ) {
    return false;
  }
  return isChain(value.chain);
}

function isPipeline(value) {
  if (!Array.isArray(value) || value.length > PIPELINE_LIMITS.reviewers) {
    return false;
  }
  if (!value.length) {
    return true;
  }
  return Array.isArray(value[0]) ? value.every(isChain) : value.every(isReviewer);
}

/**
 * Whether *value* is the `pull` of a `preview` reply: the stored author, labels
 * and bot flag of the chosen pull request (my-ci spec §9). my-ci stores no list
 * of changed paths, so the reply carries none; the page adds `paths: []` itself
 * when it asks `compute plan`.
 */
function isPull(value) {
  return (
    hasExactKeys(value, ["author", "bot", "labels"]) &&
    isText(value.author, 200) &&
    typeof value.bot === "boolean" &&
    Array.isArray(value.labels) &&
    value.labels.every((label) => isText(label, 200))
  );
}

function isPlanRow(value) {
  if (!hasExactKeys(value, PLAN_ROW_KEYS)) {
    return false;
  }
  return (
    isText(value.agent, 32) &&
    ORIGINS.includes(value.origin) &&
    (value.lens === null || isText(value.lens, 80)) &&
    typeof value.required === "boolean" &&
    (value.firstModel === null || isText(value.firstModel, 180)) &&
    ["stored", "missing", "not-applicable"].includes(value.credential) &&
    RUNS.includes(value.runs)
  );
}

function checkPreview(payload) {
  if (!hasExactKeys(payload, ["pull", "pulls", "skip"])) {
    throw badReply("preview");
  }
  if (payload.pull !== null && !isPull(payload.pull)) {
    throw badReply("preview");
  }
  if (!Array.isArray(payload.pulls) || payload.pulls.length > 200) {
    throw badReply("preview");
  }
  const pullsOk = payload.pulls.every(
    (pull) =>
      hasExactKeys(pull, ["author", "labels", "number", "title"]) &&
      Number.isInteger(pull.number) &&
      isText(pull.title, 500) &&
      isText(pull.author, 200) &&
      Array.isArray(pull.labels) &&
      pull.labels.every((label) => isText(label, 200)),
  );
  if (!pullsOk) {
    throw badReply("preview");
  }
  if (payload.skip === null) {
    return payload;
  }
  if (!hasExactKeys(payload.skip, ["code", "message"])) {
    throw badReply("preview");
  }
  if (!isText(payload.skip.code, 200) || !isText(payload.skip.message, 2000)) {
    throw badReply("preview");
  }
  return payload;
}

function checkTry(payload) {
  if (!hasExactKeys(payload, ["run"])) {
    throw badReply("try");
  }
  if (!isText(payload.run, 200) && !Number.isInteger(payload.run)) {
    throw badReply("try");
  }
  return payload;
}

function checkPlan(payload) {
  if (!hasExactKeys(payload, ["levels", "verifier"])) {
    throw badReply("plan");
  }
  if (!Array.isArray(payload.levels) || !payload.levels.every((level) => Array.isArray(level))) {
    throw badReply("plan");
  }
  const rows = payload.levels.flat();
  if (!rows.every(isPlanRow)) {
    throw badReply("plan");
  }
  if (payload.verifier !== null && !isPlanRow(payload.verifier)) {
    throw badReply("plan");
  }
  return payload;
}

function isTemplateSlot(value) {
  if (!hasExactKeys(value, ["credential", "label", "model"])) {
    return false;
  }
  const label = typeof value.label === "string" ? value.label.trim() : "";
  return (
    label.length >= 1 &&
    label.length <= 80 &&
    isText(value.model, 180) &&
    value.model.length > 0 &&
    typeof value.credential === "string" &&
    (value.credential === "" || isCredentialName(value.credential))
  );
}

/** Return whether *pipeline* is a template's pipeline: shape 2, keys not yet named. */
function isTemplatePipeline(value) {
  if (!Array.isArray(value) || value.length > PIPELINE_LIMITS.reviewers) {
    return false;
  }
  return value.every(
    (reviewer) =>
      hasExactKeys(reviewer, REVIEWER_KEYS) &&
      (reviewer.name === null ||
        (isText(reviewer.name, 32) && /^[a-z][a-z0-9_-]{0,31}$/.test(reviewer.name))) &&
      typeof reviewer.label === "string" &&
      reviewer.label.trim().length >= 1 &&
      reviewer.label.trim().length <= 80 &&
      (reviewer.after === null || isText(reviewer.after, 32)) &&
      (reviewer.lens === null || isText(reviewer.lens, 80)) &&
      typeof reviewer.required === "boolean" &&
      (reviewer.timeoutSeconds === null || Number.isInteger(reviewer.timeoutSeconds)) &&
      Array.isArray(reviewer.chain) &&
      reviewer.chain.length >= 1 &&
      reviewer.chain.length <= PIPELINE_LIMITS.slots &&
      reviewer.chain.every(isTemplateSlot),
  );
}

function checkCatalog(payload) {
  if (
    !hasExactKeys(payload, [
      "lenses",
      "limits",
      "models",
      "notes",
      "providers",
      "roles",
      "templates",
    ])
  ) {
    throw badReply("catalog");
  }
  if (!Array.isArray(payload.models)) {
    throw badReply("catalog");
  }
  const modelsOk = payload.models.every(
    (model) =>
      hasExactKeys(model, ["freeTier", "provider", "slug"]) &&
      isText(model.slug, 180) &&
      isText(model.provider, 100) &&
      typeof model.freeTier === "boolean",
  );
  if (!modelsOk) {
    throw badReply("catalog");
  }
  if (!Array.isArray(payload.templates)) {
    throw badReply("catalog");
  }
  const templatesOk = payload.templates.every(
    (template) =>
      hasExactKeys(template, ["id", "notes", "pipeline", "shape", "summary", "title"]) &&
      isText(template.id, 100) &&
      isText(template.title, 200) &&
      isText(template.summary, 2000) &&
      Array.isArray(template.shape) &&
      Array.isArray(template.notes) &&
      template.notes.every((note) => isText(note, 2000)) &&
      isTemplatePipeline(template.pipeline),
  );
  if (!templatesOk) {
    throw badReply("catalog");
  }
  if (!Array.isArray(payload.notes) || !payload.notes.every((note) => isText(note, 2000))) {
    throw badReply("catalog");
  }
  return payload;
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
  if (type === "preview") {
    return checkPreview(payload);
  }
  if (type === "try") {
    return checkTry(payload);
  }
  if (type === "plan") {
    return checkPlan(payload);
  }
  if (type === "catalog") {
    return checkCatalog(payload);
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
/**
 * Return the index of the reviewer named *name* in *pipeline*, or -1.
 *
 * A contract 2 pipeline names its reviewers, and my-ci pairs an agent with its
 * reviewer by that name, so a page edit must resolve the same way. A pipeline
 * the page has not normalised yet (contract 1 chains, or an empty list) falls
 * back to the positional name.
 */
export function reviewerIndex(pipeline, name) {
  const list = Array.isArray(pipeline) ? pipeline : [];
  const named = list.some((item) => item && !Array.isArray(item) && item.name);
  if (named) {
    return list.findIndex((item) => item && !Array.isArray(item) && item.name === name);
  }
  return chainIndexFor(name);
}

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
  const index = reviewerIndex(pipeline, name);
  if (index < 0 || index >= pipeline.length) {
    throw badOperation(`no reviewer named ${name}`);
  }
  return index;
}

/** Return whether *pipeline* is the contract 2 shape (reviewers, not chains). */
function isShapeTwo(pipeline) {
  const list = Array.isArray(pipeline) ? pipeline : [];
  return list.length > 0 && !Array.isArray(list[0]);
}

/** Return the chain of reviewer *index* in either shape. */
function chainOf(pipeline, index) {
  const reviewer = pipeline[index];
  return Array.isArray(reviewer) ? reviewer : reviewer.chain || [];
}

/** Return the name my-ci gives the reviewer at *index*. */
export function positionalName(index) {
  return index === 0 ? "reviewer" : `reviewer-${index + 1}`;
}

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
    return deepEqual(leftKeys, rightKeys) && leftKeys.every((key) => deepEqual(left[key], right[key]));
  }
  return false;
}

/**
 * Return *pipeline* as a list of reviewers: a shape 1 chain becomes the reviewer
 * my-ci names at that position, and a shape 2 reviewer only has its name filled.
 */
export function toShape2(pipeline) {
  const list = Array.isArray(pipeline) ? pipeline : [];
  return list.map((item, index) => {
    if (Array.isArray(item)) {
      const chain = clone(item);
      return {
        name: positionalName(index),
        label: chain[0] && chain[0].label ? chain[0].label : "Primary",
        after: index === 0 ? null : positionalName(index - 1),
        lens: null,
        required: true,
        timeoutSeconds: null,
        chain,
      };
    }
    return { ...clone(item), name: item.name || positionalName(index) };
  });
}

/** Return whether two pipelines draw the same reviewers and chains. */
export function pipelinesEqual(left, right) {
  return deepEqual(toShape2(left), toShape2(right));
}

/** Compare accepted output, independent of how many operations produced it. */
export function draftChanges(draft, baseline) {
  const settings = !deepEqual(draft.settings, baseline.settings);
  const pipeline = !pipelinesEqual(draft.pipeline, baseline.pipeline);
  const base = draft.baseText !== baseline.baseText;
  return { settings, pipeline, base, myCi: settings || pipeline, dirty: settings || pipeline || base };
}

/** An edit reply must describe the same change in its text and diff. */
export function validBaseOutput(answer, baseline, requireDiff = true) {
  if (typeof answer?.configText !== "string") return false;
  // Loopback can return just the YAML. The frame requires the host diff.
  if (!requireDiff && answer.diff === undefined) return true;
  return typeof answer.diff === "string" &&
    Boolean(answer.diff.trim()) === (answer.configText !== baseline);
}

// Only the view computed for this draft knows which base, inherited and
// managed reviewers survived the host's precedence rules.
export function reviewerRoster(state) {
  const agents = state.view?.agents;
  if (state.base?.error || state.needsReload || state.refreshFailure?.draft === state.draft ||
      state.baseIssues?.some((issue) => issue.severity === "error")) {
    return { status: "unavailable", reviewers: [], verifiers: [] };
  }
  if (!Array.isArray(agents) || ("effectiveDraft" in state && state.effectiveDraft !== state.draft) ||
      [...(state.baseEdits?.values() || [])].some((edit) => !edit.message)) {
    return { status: "loading", reviewers: [], verifiers: [] };
  }
  const reviewers = agents.filter((agent) => agent.role === "reviewer");
  const verifiers = agents.filter((agent) => agent.role === "verifier");
  const status = state.draft.settings.review === false ? "off"
    : reviewers.length ? "configured" : verifiers.length ? "verifier-only" : "empty";
  return { status, reviewers, verifiers };
}

/** One snapshot for the host guard, Issues, preview, and both save actions. */
export function draftStatus(state) {
  const changes = draftChanges(state.draft, state.store.original);
  const issues = [];
  for (const entries of [state.settingEdits, state.baseEdits, state.modelEdits]) {
    for (const edit of entries?.values() || []) {
      issues.push({
        path: edit.path,
        code: edit.message ? "not-applied" : "pending",
        severity: edit.message ? "error" : "warning",
        message: edit.message || "Checking this edit. The draft still uses the previous value.",
      });
    }
  }
  const checking = "effectiveDraft" in state && state.effectiveDraft !== state.draft;
  if (checking && state.refreshFailure?.draft === state.draft) {
    issues.push({ code: "validation", severity: "error", message: state.refreshFailure.message });
  }
  const failure = state.comparison?.draft === state.draft ? state.comparison.error : null;
  if (failure) issues.push({ code: "comparison", severity: "error", message: failure });
  const blocked = checking || issues.length > 0;
  return { ...changes, issues, blocked, dirty: changes.dirty || blocked };
}

/** Return the controls a host that lacks the message keeps hidden. */
export function absentControls() {
  return { preview: false, try: false };
}

/**
 * Return *absent* with the control *type* hidden when the host answered
 * `unknown-type`; every other refusal leaves the controls alone.
 */
export function hideAfterRefusal(absent, type, error) {
  const next = { ...absentControls(), ...(absent || {}) };
  if (error && error.code === "unknown-type" && Object.hasOwn(next, type)) {
    next[type] = true;
  }
  return next;
}

/** Return whether every slot of *template* names a credential the contract accepts. */
export function templateCanApply(template) {
  const pipeline = (template && template.pipeline) || [];
  if (!pipeline.length) {
    return false;
  }
  return pipeline.every(
    (reviewer) =>
      Array.isArray(reviewer.chain) &&
      reviewer.chain.length > 0 &&
      reviewer.chain.every(
        (slot) =>
          typeof slot.credential === "string" &&
          isCredentialName(slot.credential),
      ),
  );
}

function reviewerFor(list, index, chain) {
  const used = new Set(list.map((reviewer) => reviewer.name).filter(Boolean));
  let name = positionalName(index);
  let counter = 0;
  while (used.has(name)) {
    counter += 1;
    name = `reviewer-${list.length + counter + 1}`;
  }
  return {
    name,
    label: chain[0] && chain[0].label ? chain[0].label : "Primary",
    after: null,
    lens: null,
    required: true,
    timeoutSeconds: null,
    chain,
  };
}

function edgesValid(list) {
  const position = new Map();
  list.forEach((reviewer, index) => position.set(reviewer.name, index));
  return list.every(
    (reviewer) =>
      reviewer.after === null ||
      (position.has(reviewer.after) && position.get(reviewer.after) < position.get(reviewer.name)),
  );
}

function setReviewerValue(list, index, key, value) {
  const reviewer = list[index];
  if (key === "label") {
    const label = typeof value === "string" ? value.trim() : "";
    if (label.length < 1 || label.length > 80) {
      throw badOperation("a label is 1 to 80 characters");
    }
    reviewer.label = label;
    return;
  }
  if (key === "after") {
    if (value !== null) {
      if (typeof value !== "string") {
        throw badOperation("after names a reviewer or is null");
      }
      const position = list.findIndex((other) => other.name === value);
      if (position < 0 || position >= index) {
        throw badOperation("after must name an earlier reviewer");
      }
    }
    reviewer.after = value;
    return;
  }
  if (key === "lens") {
    if (value !== null && (typeof value !== "string" || value.length > 80)) {
      throw badOperation("a lens is a lens id or null");
    }
    reviewer.lens = value;
    return;
  }
  if (key === "required") {
    if (typeof value !== "boolean") {
      throw badOperation("required is true or false");
    }
    reviewer.required = value;
    return;
  }
  if (key === "timeoutSeconds") {
    if (
      value !== null &&
      !(Number.isInteger(value) && value >= 60 && value <= 900)
    ) {
      throw badOperation("a timeout is 60 to 900 seconds or the default");
    }
    reviewer.timeoutSeconds = value;
    return;
  }
  throw badOperation(`pipeline.set cannot write ${key}`);
}

/**
 * Apply one my-ci pipeline operation to *pipeline*; return a new pipeline and
 * leave *pipeline* unchanged. An out-of-range index is a `bad-op` refusal.
 */
export function applyPipelineOperation(pipeline, operation) {
  const next = clone(pipeline || []);
  const kind = operation && operation.kind;
  const two = isShapeTwo(next);
  if (kind === "pipeline.add") {
    if (!Number.isInteger(operation.index) || operation.index < 0 || operation.index > next.length) {
      throw badOperation("pipeline.add is out of range");
    }
    const chain = clone(operation.chain || []);
    next.splice(operation.index, 0, two ? reviewerFor(next, operation.index, chain) : chain);
    return next;
  }
  if (kind === "pipeline.remove") {
    if (!Number.isInteger(operation.index) || operation.index < 0 || operation.index >= next.length) {
      throw badOperation("pipeline.remove is out of range");
    }
    if (two) {
      const [removed] = next.splice(operation.index, 1);
      for (const reviewer of next) {
        if (reviewer.after === removed.name) {
          reviewer.after = removed.after;
        }
      }
      return next;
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
    const moved = clone(next);
    const [item] = moved.splice(operation.from, 1);
    moved.splice(operation.to, 0, item);
    if (two && !edgesValid(moved)) {
      throw badOperation("a reviewer cannot run before the reviewer it runs after");
    }
    return moved;
  }
  if (kind === "template.apply") {
    // A page-only entry: it replaces the whole pipeline, never reaches the host.
    return toShape2(operation.pipeline || []);
  }
  if (kind === "pipeline.set") {
    if (!two) {
      throw badOperation("pipeline.set needs the reviewer shape");
    }
    if (!Number.isInteger(operation.index) || operation.index < 0 || operation.index >= next.length) {
      throw badOperation("pipeline.set is out of range");
    }
    setReviewerValue(next, operation.index, operation.key, operation.value);
    return next;
  }
  if (kind === "slot.set") {
    const index = chainFor(next, operation.reviewer);
    const chain = chainOf(next, index);
    if (!Number.isInteger(operation.index) || operation.index < 0 || operation.index > chain.length) {
      throw badOperation("slot.set is out of range");
    }
    chain.splice(operation.index, operation.index === chain.length ? 0 : 1, clone(operation.slot));
    return next;
  }
  if (kind === "slot.remove") {
    const index = chainFor(next, operation.reviewer);
    const chain = chainOf(next, index);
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
    const chain = chainOf(next, index);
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
    const chain = clone(operation.chain || []);
    next.push(two ? reviewerFor(next, next.length, chain) : chain);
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
  if (kind === "template.apply") {
    return "my-ci";
  }
  if (kind === "pipeline.set") {
    const name = operation.reviewer;
    return Object.prototype.hasOwnProperty.call(agents, name) && agents[name] === "fixed"
      ? "fixed"
      : "my-ci";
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
  const pipeline = (draft && draft.pipeline) || [];
  for (let index = 0; index < pipeline.length; index += 1) {
    for (const slot of chainOf(pipeline, index)) {
      if (slot && slot.credential && !stored.has(slot.credential) && !missing.includes(slot.credential)) {
        missing.push(slot.credential);
      }
    }
  }
  return missing;
}
