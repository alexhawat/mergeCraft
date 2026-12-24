/**
 * The page shell: read the token, drop it from the address bar, wrap fetch and
 * route hash changes to a page module. The server decides; this file draws.
 */
import { motionAllowed, waitForMotionEnd } from "./motion.js";
import { ROUTES } from "./routes.js";
import { matchRoute } from "./router.js";
import { takeToken } from "./token.js";
import { createFetchApi } from "./transport.js";

const DEFAULT_ROUTE = "#/pipeline/local";
const MISSING_TOKEN =
  "This page was opened without its session token. Start `mergecraft friend` again and use the address it prints.";

const { token, rest } = takeToken(window.location.hash);
const sessionToken = token;

const main = document.getElementById("app");
const api = createFetchApi(sessionToken);

function replaceFragment(fragment) {
  const url = `${window.location.pathname}${window.location.search}${fragment}`;
  window.history.replaceState(null, "", url);
}

function notice(text) {
  const element = document.createElement("p");
  element.className = "notice";
  element.textContent = text;
  return element;
}

export async function render() {
  if (!sessionToken) {
    main.replaceChildren(notice(MISSING_TOKEN));
    return;
  }
  const matched = matchRoute(ROUTES, window.location.hash);
  if (!matched) {
    main.replaceChildren(notice("Unknown page."));
    return;
  }
  try {
    const page = await import(`./${matched.route.module}`);
    const session = await api("/api/session");
    const workspaceId = matched.params.workspace || session.workspaces[0]?.id;
    const element = await page.render({
      api, session, workspaceId, reload: render, previous: main.firstElementChild,
    });
    if (element === main.firstElementChild) return;
    const outgoing = main.firstElementChild;
    if (outgoing && motionAllowed()) {
      outgoing.classList.add("app-swap", "page-leave");
      await waitForMotionEnd(outgoing, 220);
    }
    element.classList.add("app-swap", "page-enter");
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
