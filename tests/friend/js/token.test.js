import test from "node:test";
import assert from "node:assert/strict";

import { takeToken } from "../../../src/mergecraft/friend/static/token.js";

test("takes the token from the fragment", () => {
  assert.deepEqual(takeToken("#token=abc"), { token: "abc", rest: "" });
});

test("leaves a route fragment alone", () => {
  assert.deepEqual(takeToken("#/pipeline/local"), {
    token: null,
    rest: "#/pipeline/local",
  });
});

test("keeps the route that follows a token", () => {
  assert.deepEqual(takeToken("#token=abc#/pipeline/local"), {
    token: "abc",
    rest: "#/pipeline/local",
  });
});

test("treats an empty fragment as no token", () => {
  assert.deepEqual(takeToken(""), { token: null, rest: "" });
});
