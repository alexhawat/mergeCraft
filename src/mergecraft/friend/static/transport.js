/**
 * The laptop transport: the one module that may name `fetch`. It wraps a
 * request with the session token, parses JSON and turns a refused response into
 * an error carrying the server's status and code. The hosted page never
 * imports this module; it hands the pages `bridge.call` instead.
 */

/** Return the `api(path, options)` the laptop pages receive. */
export function createFetchApi(token) {
  return async function api(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (token) {
      headers.Authorization = `Bearer ${token}`;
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
  };
}
