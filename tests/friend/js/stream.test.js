import assert from "node:assert/strict";
import test from "node:test";

import { createParser } from "../../../src/mergecraft/friend/static/stream.js";

function feed(parser, chunks) {
  const events = [];
  for (const chunk of chunks) {
    events.push(...parser.push(chunk));
  }
  return events;
}

test("one event per data line", () => {
  const parser = createParser();
  const events = feed(parser, [
    'data: {"stream":"stdout","line":"one"}\n\n',
    'data: {"stream":"stdout","line":"two"}\n\n',
  ]);
  assert.deepEqual(events, [
    { stream: "stdout", line: "one" },
    { stream: "stdout", line: "two" },
  ]);
});

test("an event split across two chunks", () => {
  const parser = createParser();
  const events = feed(parser, ['data: {"stream":"st', 'dout","line":"split"}\n\n']);
  assert.deepEqual(events, [{ stream: "stdout", line: "split" }]);
});

test("two events in one chunk", () => {
  const parser = createParser();
  const events = feed(parser, [
    'data: {"exit":0}\n\ndata: {"stream":"stderr","line":"after"}\n\n',
  ]);
  assert.deepEqual(events, [{ exit: 0 }, { stream: "stderr", line: "after" }]);
});

test("comment lines are ignored", () => {
  const parser = createParser();
  const events = feed(parser, [
    ": keep-alive\n\n",
    'data: {"stream":"stdout","line":"seen"}\n\n',
  ]);
  assert.deepEqual(events, [{ stream: "stdout", line: "seen" }]);
});

test("crlf endings are accepted", () => {
  const parser = createParser();
  const events = feed(parser, ['data: {"stream":"stdout","line":"crlf"}\r\n\r\n']);
  assert.deepEqual(events, [{ stream: "stdout", line: "crlf" }]);
});

test("a trailing partial line is held until completed", () => {
  const parser = createParser();
  assert.deepEqual(parser.push('data: {"stream":"stdout","line":"hal'), []);
  assert.deepEqual(parser.push('f"}\n\n'), [{ stream: "stdout", line: "half" }]);
});

test("invalid json yields an error event instead of throwing", () => {
  const parser = createParser();
  const events = feed(parser, ["data: not-json\n\n"]);
  assert.equal(events.length, 1);
  assert.ok(events[0].error);
});
