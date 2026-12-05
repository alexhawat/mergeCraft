import test from "node:test";
import assert from "node:assert/strict";

const MOD = "../../../src/mergecraft/friend/static/credentials.js";

test("summarise counts set, missing and unchecked providers", async () => {
  const { summarise } = await import(MOD);
  assert.deepEqual(
    summarise([
      { github: "set" },
      { github: "set" },
      { github: "missing" },
      { github: "unknown" },
    ]),
    { set: 2, missing: 1, unchecked: 1 },
  );
});

test("cardLine names the credential state of one chain entry", async () => {
  const { cardLine } = await import(MOD);
  assert.equal(cardLine({ credential: "wired" }), "credential wired");
  assert.equal(cardLine({ credential: "missing", provider: "deepseek" }), "needs key: deepseek");
  assert.equal(cardLine({ credential: "unknown" }), "not checked");
});

test("the primary button says it sets the secret first", async () => {
  const { saveButtonLabel } = await import(MOD);
  assert.equal(saveButtonLabel("save to this checkout"), "Set secret and save to this checkout");
});

test("the key field is a password field with autocomplete off", async () => {
  const { keyFieldAttributes } = await import(MOD);
  assert.deepEqual(keyFieldAttributes(), {
    type: "password",
    name: "value",
    autocomplete: "off",
  });
});
