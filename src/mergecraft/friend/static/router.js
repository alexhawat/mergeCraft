/**
 * The route matcher both entry pages share: it takes the route table it is
 * given and touches no global, so the laptop shell and the hosted page can each
 * pass their own.
 */

/** Match *hash* against *routes*; return `{route, params}` or `null`. */
export function matchRoute(routes, hash) {
  const path = (hash.replace(/^#/, "") || "/").split("?")[0];
  const actual = path.split("/").filter(Boolean);
  for (const route of routes) {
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
