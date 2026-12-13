/**
 * A minimal DOM stub for the browser-module tests. It builds plain objects so
 * the page modules can run under `node --test` without a browser or a bundler.
 * It is intentionally small: enough tree navigation and control state for the
 * page tests, and nothing that hides a DOM mistake behind a fake framework.
 */

function classListFor(element) {
  const read = () => String(element.className || "").split(/\s+/).filter(Boolean);
  return {
    add(...names) {
      const set = new Set(read());
      for (const name of names) {
        set.add(String(name));
      }
      element.className = [...set].join(" ");
    },
    remove(...names) {
      const gone = new Set(names.map(String));
      element.className = read()
        .filter((name) => !gone.has(name))
        .join(" ");
    },
    toggle(name, force) {
      const present = read().includes(String(name));
      const next = force === undefined ? !present : Boolean(force);
      if (next) {
        this.add(name);
      } else {
        this.remove(name);
      }
      return next;
    },
    contains(name) {
      return read().includes(String(name));
    },
  };
}

/** Split a selector list on the commas that are not inside brackets or quotes. */
function splitSelectorList(selector) {
  const parts = [];
  let depth = 0;
  let quote = "";
  let start = 0;
  const text = String(selector);
  for (let index = 0; index < text.length; index += 1) {
    const character = text[index];
    if (quote) {
      if (character === quote) {
        quote = "";
      }
      continue;
    }
    if (character === '"' || character === "'") {
      quote = character;
    } else if (character === "[" || character === "(") {
      depth += 1;
    } else if (character === "]" || character === ")") {
      depth = Math.max(0, depth - 1);
    } else if (character === "," && depth === 0) {
      parts.push(text.slice(start, index));
      start = index + 1;
    }
  }
  parts.push(text.slice(start));
  return parts.map((part) => part.trim()).filter(Boolean);
}

function matchesOneSelector(element, selector) {
  const value = String(selector).trim();
  if (!value) {
    return false;
  }
  if (value.startsWith("#")) {
    return element.id === value.slice(1);
  }
  if (value.startsWith(".")) {
    return classListFor(element).contains(value.slice(1));
  }
  if (value.startsWith("[")) {
    const body = value.slice(1, -1);
    const equals = body.indexOf("=");
    if (equals === -1) {
      return element.attributes[body] !== undefined || element[body] !== undefined;
    }
    const name = body.slice(0, equals).trim();
    const raw = body.slice(equals + 1).trim();
    const expected = raw.replace(/^["']|["']$/g, "");
    const actual = element.attributes[name] ?? element[name];
    return actual !== undefined && String(actual) === expected;
  }
  return element.tagName === value.toUpperCase();
}

function matchesSelector(element, selector) {
  const parts = splitSelectorList(selector);
  if (parts.length === 0) {
    return false;
  }
  return parts.some((part) => matchesOneSelector(element, part));
}

function makeElement(tag) {
  const element = {
    tagName: String(tag).toUpperCase(),
    nodeType: 1,
    id: "",
    children: [],
    attributes: {},
    listeners: {},
    className: "",
    textContent: undefined,
    type: "",
    value: "",
    checked: false,
    disabled: false,
    open: false,
    style: {},
    parentElement: null,
    get classList() {
      return classListFor(this);
    },
    appendChild(child) {
      if (child && typeof child === "object") {
        child.parentElement = this;
      }
      this.children.push(child);
      return child;
    },
    insertBefore(child, before) {
      const index = this.children.indexOf(before);
      if (child && typeof child === "object") {
        child.parentElement = this;
      }
      if (index === -1) {
        this.children.push(child);
      } else {
        this.children.splice(index, 0, child);
      }
      return child;
    },
    replaceChildren(...nodes) {
      this.children = nodes;
      for (const node of nodes) {
        if (node && typeof node === "object") {
          node.parentElement = this;
        }
      }
    },
    append(...nodes) {
      for (const node of nodes) {
        this.appendChild(node);
      }
    },
    remove() {
      if (this.parentElement) {
        this.parentElement.children = this.parentElement.children.filter(
          (child) => child !== this,
        );
        this.parentElement = null;
      }
    },
    setAttribute(name, value) {
      this.attributes[name] = String(value);
    },
    getAttribute(name) {
      const value = this.attributes[name];
      return value === undefined ? null : value;
    },
    hasAttribute(name) {
      return this.attributes[name] !== undefined;
    },
    removeAttribute(name) {
      delete this.attributes[name];
    },
    addEventListener(name, handler) {
      this.listeners[name] = handler;
    },
    removeEventListener(name) {
      delete this.listeners[name];
    },
    fire(name, event = {}) {
      const handler = this.listeners[name];
      if (typeof handler === "function") {
        handler({ target: this, currentTarget: this, type: name, ...event });
      }
    },
    matches(selector) {
      return matchesSelector(this, selector);
    },
    querySelectorAll(selector) {
      const found = [];
      const walk = (node) => {
        for (const child of node.children || []) {
          if (child && child.nodeType === 1) {
            if (matchesSelector(child, selector)) {
              found.push(child);
            }
            walk(child);
          }
        }
      };
      walk(this);
      return found;
    },
    querySelector(selector) {
      return this.querySelectorAll(selector)[0] || null;
    },
    closest(selector) {
      let node = this;
      while (node) {
        if (node.nodeType === 1 && matchesSelector(node, selector)) {
          return node;
        }
        node = node.parentElement;
      }
      return null;
    },
    focus() {},
    blur() {},
    scrollIntoView() {},
  };
  return element;
}

function makeTextNode(text) {
  return {
    nodeType: 3,
    tagName: "#TEXT",
    textContent: String(text),
    children: [],
    parentElement: null,
  };
}

export function installDom() {
  const created = [];
  const app = makeElement("main");
  app.id = "app";
  const documentElement = makeElement("html");
  const body = makeElement("body");
  globalThis.document = {
    documentElement,
    body,
    getElementById(id) {
      return id === "app" ? app : null;
    },
    createElement(tag) {
      const element = makeElement(tag);
      created.push(element);
      return element;
    },
    createElementNS(namespace, tag) {
      const element = makeElement(tag);
      created.push(element);
      return element;
    },
    createTextNode(text) {
      const node = makeTextNode(text);
      created.push(node);
      return node;
    },
    querySelector(selector) {
      if (matchesSelector(app, selector)) {
        return app;
      }
      return app.querySelector(selector);
    },
    querySelectorAll(selector) {
      return app.querySelectorAll(selector);
    },
    addEventListener() {},
    removeEventListener() {},
  };
  return { app, created, documentElement, body };
}

export function findButton(created) {
  return created.find((element) => element.tagName === "BUTTON");
}

export function textOf(element) {
  if (typeof element.textContent === "string") {
    return element.textContent;
  }
  return (element.children || []).map(textOf).join(" ");
}

/** Every element in the tree under *root*, in document order. */
export function allElements(root) {
  const found = [];
  const walk = (node) => {
    for (const child of node.children || []) {
      if (child && child.nodeType === 1) {
        found.push(child);
        walk(child);
      }
    }
  };
  walk(root);
  return found;
}

/** The first element whose visible text is exactly *text*. */
export function findByText(root, text) {
  return allElements(root).find((element) => textOf(element) === text) || null;
}

/** The first element whose visible text contains *text*. */
export function findByTextContaining(root, text) {
  return allElements(root).find((element) => textOf(element).includes(text)) || null;
}

/** Fire the listener of the first element matching *selector*. */
export function fireOn(root, selector, name, event) {
  const target = root.querySelector(selector);
  if (!target) {
    throw new Error(`no element matches ${selector}`);
  }
  target.fire(name, event);
  return target;
}
