/**
 * The page shell: read the token, drop it from the address bar, wrap fetch and
 * route hash changes to a page module. The server decides; this file draws.
 */
import { ROUTES } from "./routes.js";
import { takeToken } from "./token.js";

const DEFAULT_ROUTE = "#/pipeline/local";
const MISSING_TOKEN =
  "This page was opened without its session token. Start `mergecraft friend` again and use the address it prints.";

const { token, rest } = takeToken(window.location.hash);
const sessionToken = token;

const main = document.getElementById("app");

function replaceFragment(fragment) {
  const url = `${window.location.pathname}${window.location.search}${fragment}`;
  window.history.replaceState(null, "", url);
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (sessionToken) {
    headers.Authorization = `Bearer ${sessionToken}`;
  }
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  const body = options.body === undefined ? undefined : JSON.stringify(options.body);
  const response = await fetch(path, { ...options, headers, body });
  if (options.stream) {
    return response;
  }
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = payload.error ? payload.error.message : response.statusText;
    const error = new Error(message);
    error.status = response.status;
    error.code = payload.error ? payload.error.code : null;
    throw error;
  }
  return payload;
}

function notice(text) {
  const element = document.createElement("p");
  element.className = "notice";
  element.textContent = text;
  return element;
}

function matchRoute(hash) {
  const path = (hash.replace(/^#/, "") || "/").split("?")[0];
  const actual = path.split("/").filter(Boolean);
  for (const route of ROUTES) {
    const expected = route.path.split("/").filter(Boolean);
    if (expected.length !== actual.length) {
      continue;
    }
    const params = {};
    let matched = true;
    expected.forEach((part, index) => {
      if (part.startsWith(":")) {
        params[part.slice(1)] = decodeURIComponent(actual[index]);
      } else if (part !== actual[index]) {
        matched = false;
      }
    });
    if (matched) {
      return { route, params };
    }
  }
  return null;
}

export async function render() {
  if (!sessionToken) {
    main.replaceChildren(notice(MISSING_TOKEN));
    return;
  }
  const matched = matchRoute(window.location.hash);
  if (!matched) {
    main.replaceChildren(notice("Unknown page."));
    return;
  }
  try {
    const page = await import(`./${matched.route.module}`);
    const session = await api("/api/session");
    const workspaceId = matched.params.workspace || session.workspaces[0]?.id;
    const element = await page.render({ api, session, workspaceId, reload: render });
    main.replaceChildren(element);
  } catch (error) {
    main.replaceChildren(notice(error.message));
  }
}

if (sessionToken) {
  replaceFragment(rest || DEFAULT_ROUTE);
} else {
  replaceFragment("");
}

window.addEventListener("hashchange", render);
render();
