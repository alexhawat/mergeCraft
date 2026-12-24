/**
 * Per-workspace editor state: the original document, the undo/redo history and
 * the request sequence. Pure: no DOM, no fetch. Every entry is a deep copy, so
 * the caller may keep using the document it pushed.
 */

/** The number of documents one workspace's history keeps. */
export const HISTORY_LIMIT = 100;

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

function same(left, right) {
  return JSON.stringify(left) === JSON.stringify(right);
}

/**
 * Create the state for one workspace, starting from *original*.
 */
export function createStore(original, equivalent = same) {
  const store = {
    original: clone(original),
    history: [clone(original)],
    index: 0,
    seq: 0,
    lastAccepted: 0,

    current() {
      return this.history[this.index];
    },

    isDirty() {
      return !equivalent(this.current(), this.original);
    },

    push(document) {
      this.history = this.history.slice(0, this.index + 1);
      this.history.push(clone(document));
      if (this.history.length > HISTORY_LIMIT) {
        this.history = this.history.slice(this.history.length - HISTORY_LIMIT);
      }
      this.index = this.history.length - 1;
    },

    undo() {
      if (this.index === 0) {
        return false;
      }
      this.index -= 1;
      return true;
    },

    redo() {
      if (this.index >= this.history.length - 1) {
        return false;
      }
      this.index += 1;
      return true;
    },

    begin() {
      this.seq += 1;
      return this.seq;
    },

    accept(seq) {
      if (seq <= this.lastAccepted) {
        return false;
      }
      this.lastAccepted = seq;
      return true;
    },

    saved(document) {
      this.original = clone(document);
      return this;
    },
  };
  return store;
}
