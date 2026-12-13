/**
 * Take the session token out of the URL fragment.
 *
 * The address `mergecraft friend` prints is `…/#token=<token>`; the hash
 * router's routes start with `#/`. Returns `{token, rest}` where `rest` is the
 * route fragment that followed the token (empty when there was none).
 */
export function takeToken(hash) {
  const value = typeof hash === "string" ? hash : "";
  const body = value.startsWith("#") ? value.slice(1) : value;
  if (!body.startsWith("token=")) {
    return { token: null, rest: value };
  }
  const [token, ...routeParts] = body.slice("token=".length).split("#");
  const rest = routeParts.length ? `#${routeParts.join("#")}` : "";
  return { token: token || null, rest };
}
