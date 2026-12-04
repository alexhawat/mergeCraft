/**
 * Pure helpers on the pipeline document. No DOM access, no validity rules.
 */

const UNSAFE_SEGMENTS = new Set(["__proto__", "constructor", "prototype"]);

function segments(path) {
  if (typeof path !== "string" || path === "") {
    throw new Error("a document path is required");
  }
  const parts = path.split(".");
  for (const part of parts) {
    if (UNSAFE_SEGMENTS.has(part)) {
      throw new Error(`refusing unsafe document path segment: ${part}`);
    }
  }
  return parts;
}

function hasOwn(value, key) {
  return Object.prototype.hasOwnProperty.call(value, key);
}

export function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

/**
 * Read a dotted path from *document*; an absent path is `undefined`.
 */
export function getPath(document, path) {
  let node = document;
  for (const part of segments(path)) {
    if (node === null || typeof node !== "object" || !hasOwn(node, part)) {
      return undefined;
    }
    node = node[part];
  }
  return node;
}

/**
 * Return a copy of *document* with *value* written at *path*. Intermediate
 * mappings are created; the input document is never changed.
 */
export function setPath(document, path, value) {
  const parts = segments(path);
  const root = clone(document && typeof document === "object" ? document : {});
  let node = root;
  for (const part of parts.slice(0, -1)) {
    if (node[part] === null || typeof node[part] !== "object" || Array.isArray(node[part])) {
      node[part] = {};
    }
    node = node[part];
  }
  node[parts[parts.length - 1]] = value === undefined ? null : clone(value);
  return root;
}

/**
 * Return a copy of *document* without the key at *path*, pruning every mapping
 * that becomes empty. Sibling keys are kept; the input is never changed.
 */
export function unsetPath(document, path) {
  const parts = segments(path);
  const root = clone(document && typeof document === "object" ? document : {});
  const parents = [];
  let node = root;
  for (const part of parts.slice(0, -1)) {
    if (node === null || typeof node !== "object" || !hasOwn(node, part)) {
      return root;
    }
    parents.push([node, part]);
    node = node[part];
  }
  if (node === null || typeof node !== "object") {
    return root;
  }
  delete node[parts[parts.length - 1]];
  for (let index = parents.length - 1; index >= 0; index -= 1) {
    const [parent, key] = parents[index];
    const child = parent[key];
    if (child && typeof child === "object" && Object.keys(child).length === 0) {
      delete parent[key];
    } else {
      break;
    }
  }
  return root;
}
