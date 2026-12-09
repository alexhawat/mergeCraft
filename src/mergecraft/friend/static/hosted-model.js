/**
 * The hosted page's draft model and reply checks: pure functions on plain data,
 * tested with `node --test`. Every reply the host sends is checked here by shape
 * before the page uses any part of it; a failure is a refusal with the code
 * `bad-reply`, and the draft is left alone.
 */

//: The most bytes a base configuration text may hold (contract 1, §4).
const BASE_TEXT_MAX = 512 * 1024;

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
  throw badReply(type);
}
