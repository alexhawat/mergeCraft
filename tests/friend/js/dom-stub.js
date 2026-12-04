/**
 * A minimal DOM stub for the browser-module tests. It builds plain objects so
 * the page modules can run under `node --test` without a browser or a bundler.
 */

function makeElement(tag) {
  const element = {
    tagName: String(tag).toUpperCase(),
    children: [],
    attributes: {},
    listeners: {},
    className: "",
    textContent: undefined,
    type: "",
    style: {},
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren(...nodes) {
      this.children = nodes;
    },
    append(...nodes) {
      for (const node of nodes) {
        this.appendChild(node);
      }
    },
    setAttribute(name, value) {
      this.attributes[name] = value;
    },
    addEventListener(name, handler) {
      this.listeners[name] = handler;
    },
  };
  return element;
}

export function installDom() {
  const created = [];
  const app = {
    children: [],
    replaceChildren(...nodes) {
      this.children = nodes;
    },
  };
  globalThis.document = {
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
  };
  return { app, created };
}

export function findButton(created) {
  return created.find((element) => element.tagName === "BUTTON");
}

export function textOf(element) {
  if (typeof element.textContent === "string") {
    return element.textContent;
  }
  return element.children.map(textOf).join(" ");
}
