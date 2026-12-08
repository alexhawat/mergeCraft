import test from "node:test";
import assert from "node:assert/strict";

const DIFF = "../../../src/mergecraft/friend/static/diff.js";

async function classify(text) {
  const { classifyDiffLines } = await import(DIFF);
  return classifyDiffLines(text);
}

test("file headers, hunks, additions, deletions and context are classified", async () => {
  const lines = [
    "--- a/.mergecraft/config.yaml",
    "+++ b/.mergecraft/config.yaml",
    "@@ -1,2 +1,2 @@",
    " context",
    "-old",
    "+new",
  ];
  const classified = await classify(lines.join("\n"));
  assert.deepEqual(
    classified.map((line) => line.kind),
    ["file", "file", "hunk", "ctx", "del", "add"],
  );
  assert.deepEqual(
    classified.map((line) => line.text),
    lines,
  );
});

test("a removed line that starts with --- inside a hunk is a deletion", async () => {
  const lines = [
    "--- a/.mergecraft/config.yaml",
    "+++ b/.mergecraft/config.yaml",
    "@@ -1,2 +1,2 @@",
    " context",
    "--- a/old",
    "+new",
  ];
  const classified = await classify(lines.join("\n"));
  assert.equal(classified[4].kind, "del");
  assert.equal(classified[4].text, "--- a/old");
  assert.equal(classified[2].kind, "hunk");
});

test("an empty diff has no lines", async () => {
  assert.deepEqual(await classify(""), []);
});
