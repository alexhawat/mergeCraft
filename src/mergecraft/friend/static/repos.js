/**
 * Pure logic for screens S2 (repositories) and S3 (review and save).
 * Nothing here touches the DOM or the network: the page passes plain rows in
 * and draws what comes back, and `node --test` covers every function.
 */

/** Return the rows that match the search text and the chosen filter. */
export function filterRepos(rows, query, filter) {
  const text = String(query || "").trim().toLowerCase();
  return (rows || []).filter((row) => {
    if (text && !String(row.repo || "").toLowerCase().includes(text)) {
      return false;
    }
    if (filter === "with") {
      return row.hasConfig === true;
    }
    if (filter === "without") {
      return row.hasConfig !== true;
    }
    if (filter === "local") {
      return Boolean(row.clone);
    }
    return true;
  });
}

/** Return "edit", "add" or "none" for one repository row. */
export function actionFor(row) {
  if (!row || row.archived || row.writable === false) {
    return "none";
  }
  if (row.hasConfig === null || row.hasConfig === undefined) {
    return "none";
  }
  return row.hasConfig ? "edit" : "add";
}

/** Return the primary button text for a target, or for `{target, branch}`. */
/**
 * Say what a finished save did, so the page states the outcome and not only a link.
 */
export function savedMessage(target) {
  if (target === "pull-request") {
    return "Pull request opened.";
  }
  if (target === "commit") {
    return "Committed to the default branch.";
  }
  if (target === "clone") {
    return "Written to the local clone. Nothing was committed.";
  }
  if (target === "library") {
    return "Saved to your library.";
  }
  return "Saved.";
}

export function targetLabel(target) {
  const name = typeof target === "string" ? target : target && target.target;
  if (name === "pull-request") {
    return "Open pull request";
  }
  if (name === "commit") {
    const branch =
      typeof target === "object" && target && target.branch
        ? target.branch
        : "the default branch";
    return `Commit to ${branch}`;
  }
  if (name === "clone") {
    return "Write to local clone";
  }
  if (name === "library") {
    return "Save to library";
  }
  return "Save";
}

/**
 * Return the message and the choices a `409` offers. A local workspace (or the
 * clone target) keeps the dialog's behaviour: reload from disk or keep the open
 * document. A remote workspace offers a reload from GitHub.
 */
export function staleChoices(error, workspace) {
  const status = error && error.status;
  const code = error && error.code;
  if (status !== 409 || (code !== "stale" && code !== "clone-differs")) {
    return { message: "", choices: [] };
  }
  if (code === "clone-differs" || (workspace && workspace.kind === "local")) {
    return { message: "The files changed on disk", choices: ["reload", "keep"] };
  }
  return { message: "Reload from GitHub", choices: ["reload-remote"] };
}

/**
 * Return the message and choices for a failed save. A stale `409` keeps the
 * stale choices; every other failure shows its own message.
 */
export function saveFailure(error, workspace) {
  const advice = staleChoices(error, workspace);
  if (advice.message) {
    return advice;
  }
  return {
    message: (error && error.message) || "The save failed.",
    choices: [],
  };
}

/** Keep the hashes the editor captured; fall back to the ones just read. */
export function chooseHashes(captured, fresh) {
  if (captured && Object.keys(captured).length) {
    return captured;
  }
  return fresh || {};
}

/** Return the request path that opens (or refreshes) a repository, or `null`. */
export function openPath(workspace, refresh = false) {
  const parts = repoParts(workspace && workspace.repo);
  if (!parts) {
    return null;
  }
  const path = `/api/repos/${encodeURIComponent(parts.owner)}/${encodeURIComponent(parts.name)}/open`;
  return refresh ? `${path}?refresh=1` : path;
}

/** Return the repository owner and name for a `"owner/name"` slug. */
export function repoParts(slug) {
  const parts = String(slug || "").split("/");
  if (parts.length !== 2 || !parts[0] || !parts[1]) {
    return null;
  }
  return { owner: parts[0], name: parts[1] };
}
