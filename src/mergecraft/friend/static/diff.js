/**
 * Classify a unified diff for the diff panel. Pure: it takes the text the
 * server produced and returns one plain object per line, so the page can build
 * an element per line with `textContent`.
 *
 * A `---` / `+++` pair is a file header only before the first hunk; inside a
 * hunk those prefixes are deletions and additions of repository text.
 */

const FILE = "file";
const HUNK = "hunk";
const ADD = "add";
const DEL = "del";
const CONTEXT = "ctx";

/**
 * Return `[{kind, text}]` for every line of *text*, split on `\n` only.
 */
export function classifyDiffLines(text) {
  if (!text) {
    return [];
  }
  const lines = text.split("\n");
  if (lines.length && lines[lines.length - 1] === "") {
    lines.pop();
  }
  let inHunk = false;
  return lines.map((line) => {
    let kind;
    if (line.startsWith("@@")) {
      inHunk = true;
      kind = HUNK;
    } else if (!inHunk && (line.startsWith("--- ") || line.startsWith("+++ "))) {
      kind = FILE;
    } else if (line.startsWith("+++ ")) {
      kind = ADD;
    } else if (line.startsWith("--- ")) {
      kind = DEL;
    } else if (line.startsWith("+")) {
      kind = ADD;
    } else if (line.startsWith("-")) {
      kind = DEL;
    } else {
      kind = CONTEXT;
    }
    return { kind, text: line };
  });
}
