/**
 * The laptop host for the hosted editor pages: it answers the contract-1
 * message set (`ready`, `load`, `effective`, `compute`, `save-my-ci`,
 * `save-base`, `set-key`, `open`, `dirty`) over the loopback routes, and it
 * exposes the two pure helpers the repository list and key link need. It names
 * no network API and never decides validity; the server and my-ci do.
 */

//: The my-ci agent-API contracts this laptop editor accepts.
export const MY_CI_CONTRACTS = [1, 2];

/** Return whether *contract* is a my-ci agent-API contract this laptop accepts. */
export function contractAccepted(contract) {
  return MY_CI_CONTRACTS.includes(contract);
}

const BADGE = "runs on my-ci";
const WRITE_CONFIG = "this token cannot change my-ci settings (it lacks `write-config`)";
const NO_WORKSPACE = "Open this repository in the laptop page before changing its base config";

function refusal(code, message) {
  const error = new Error(message);
  error.code = code;
  return error;
}

function short(commit) {
  return String(commit || "").slice(0, 7);
}

/**
 * Return the repository-list badge for *row*, or `null` when it is not marked.
 */
export function badge(row) {
  if (!row || !row.myCi || row.myCi.review !== true) {
    return null;
  }
  return BADGE;
}

/**
 * Return the my-ci tab address for *repo*, or `null` when *tab* is not http(s).
 */
export function keyLink(tab, repo) {
  if (typeof tab !== "string" || !/^https?:\/\//.test(tab)) {
    return null;
  }
  return `${tab}&repo=${encodeURIComponent(repo)}`;
}

/**
 * Build the host object the hosted pages address as `context.host`.
 */
export function createLaptopHost(options) {
  const {
    api,
    repo,
    mode,
    theme = "light",
    origin = "",
    tab = "",
    workspace = null,
    storeDocument = () => {},
    go = () => {},
    onDirty = () => {},
    onOpen = () => {},
  } = options;
  let readOnly = Boolean(options.readOnly) || mode !== "run";
  const listeners = [];
  const repoPath = `/api/my-ci/repos/${repo}`;

  async function saveMyCi(payload) {
    try {
      return await api(`${repoPath}/review`, {
        method: "PUT",
        body: {
          revision: payload.revision,
          settings: payload.settings,
          pipeline: payload.pipeline,
        },
      });
    } catch (error) {
      if (error.status === 403 || error.code === "forbidden") {
        readOnly = true;
        throw refusal("read-only", WRITE_CONFIG);
      }
      if (error.code === "read-only") {
        readOnly = true;
      }
      throw error;
    }
  }

  async function saveBase(payload) {
    if (readOnly) {
      throw refusal("read-only", WRITE_CONFIG);
    }
    if (!workspace) {
      throw refusal("no-workspace", NO_WORKSPACE);
    }
    if (String(payload.baseCommit) !== String(workspace.commit)) {
      throw refusal(
        "stale",
        `my-ci read ${short(payload.baseCommit)}; the laptop workspace read ${short(workspace.commit)}`,
      );
    }
    const answer = await api("/api/my-ci/compute/check", {
      method: "POST",
      body: { configText: payload.configText },
    });
    storeDocument((answer && answer.document) || {});
    go(`#/save/${workspace.id}`);
    throw refusal("cancelled", "the base change is open in the laptop page");
  }

  async function request(type, payload = {}) {
    switch (type) {
      case "ready":
        return { contract: 1, theme, repo, readOnly };
      case "load": {
        const load = await api(repoPath);
        const { repo: _repo, ...rest } = load;
        return rest;
      }
      case "effective":
        return api(`${repoPath}/effective`, {
          method: "POST",
          body: {
            baseText: payload.baseText,
            settings: payload.settings,
            pipeline: payload.pipeline,
          },
        });
      case "compute":
        return api(`/api/my-ci/compute/${encodeURIComponent(payload.name)}`, {
          method: "POST",
          body: payload.body === undefined ? {} : payload.body,
        });
      case "save-my-ci":
        return saveMyCi(payload);
      case "save-base":
        return saveBase(payload);
      case "set-key": {
        const link = keyLink(tab, repo);
        if (link !== null) {
          onOpen(link);
        }
        return { stored: false };
      }
      case "open": {
        if (payload.target === "configure" || payload.target === "run") {
          const link = keyLink(tab, repo);
          if (link !== null) {
            onOpen(link);
          }
        }
        return {};
      }
      case "dirty":
        onDirty(Boolean(payload.dirty));
        return {};
      case "preview":
      case "try":
        throw refusal("unknown-type", `${type} is not available from the laptop editor`);
      default:
        throw refusal("unknown-type", `${type} is not a message this host answers`);
    }
  }

  function onHostEvent(listener) {
    listeners.push(listener);
  }

  return { mode: "hosted", origin, api, request, onHostEvent };
}
