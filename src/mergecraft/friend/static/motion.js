/**
 * Motion helpers for the friend UI: read timing from CSS custom properties and
 * skip animation when the user prefers reduced motion.
 */

import { animate } from "./vendor/motion.mini.mjs";

const REDUCED = "(prefers-reduced-motion: reduce)";

/** @returns {boolean} whether non-instant UI motion is allowed */
export function motionAllowed() {
  const media =
    typeof globalThis.matchMedia === "function"
      ? globalThis.matchMedia
      : typeof window !== "undefined" && typeof window.matchMedia === "function"
        ? window.matchMedia.bind(window)
        : null;
  if (!media) {
    return true;
  }
  return !media(REDUCED).matches;
}

function readMs(name, fallback) {
  if (typeof document === "undefined") {
    return fallback;
  }
  const raw = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  if (!raw) {
    return fallback;
  }
  if (raw.endsWith("ms")) {
    const value = Number.parseFloat(raw);
    return Number.isNaN(value) ? fallback : value;
  }
  if (raw.endsWith("s")) {
    const value = Number.parseFloat(raw);
    return Number.isNaN(value) ? fallback : value * 1000;
  }
  const value = Number.parseFloat(raw);
  return Number.isNaN(value) ? fallback : value;
}

/** Duration in milliseconds from a `--motion-duration-*` token. */
export function motionMs(token, fallback = 200) {
  return readMs(token, fallback);
}

function readEase(name, fallback) {
  if (typeof document === "undefined") {
    return fallback;
  }
  const raw = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return raw || fallback;
}

/** Easing curve from a `--motion-ease-*` token. */
export function motionEase(token, fallback = "ease") {
  return readEase(token, fallback);
}

/**
 * Run *animate* unless reduced motion is on; then apply end values immediately.
 *
 * @param {Element} target
 * @param {Record<string, string | number>} keyframes
 * @param {Record<string, unknown>} [options]
 */
export function animateMotion(target, keyframes, options = {}) {
  if (!motionAllowed()) {
    for (const [key, value] of Object.entries(keyframes)) {
      if (key in target.style) {
        target.style[key] = String(value);
      } else if (key === "opacity") {
        target.style.opacity = String(value);
      } else if (typeof target.setAttribute === "function") {
        target.setAttribute(key, String(value));
      }
    }
    return { finished: Promise.resolve(), cancel: () => {} };
  }
  const duration =
    typeof options.duration === "number"
      ? options.duration
      : motionMs("--motion-duration-medium", 220);
  const ease =
    typeof options.ease === "string" ? options.ease : motionEase("--motion-ease-out", "ease-out");
  return animate(target, keyframes, { ...options, duration, ease });
}

/** Mark *node* for a one-shot enter animation (CSS). */
export function markEnter(node, className = "motion-enter") {
  if (!node || !motionAllowed()) {
    return;
  }
  node.classList.add(className);
  const remove = () => node.classList.remove(className);
  if (typeof node.addEventListener === "function") {
    node.addEventListener("animationend", remove, { once: true });
    node.addEventListener("animationcancel", remove, { once: true });
  }
}

/** Wait until *element* finishes its CSS transition or animation, or *timeout* ms. */
export function waitForMotionEnd(element, timeout = 400) {
  if (!element || !motionAllowed()) {
    return Promise.resolve();
  }
  return new Promise((resolve) => {
    let done = false;
    const finish = () => {
      if (done) {
        return;
      }
      done = true;
      resolve();
    };
    const timer = setTimeout(finish, timeout);
    const onEnd = () => {
      clearTimeout(timer);
      finish();
    };
    element.addEventListener("transitionend", onEnd, { once: true });
    element.addEventListener("animationend", onEnd, { once: true });
  });
}