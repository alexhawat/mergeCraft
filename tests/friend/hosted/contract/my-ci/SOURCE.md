# Where the recorded `my-ci/` documents come from

The six documents `effective.json`, `index.json`, `key-audit.json`, `repo.json`,
`repos.json` and `review.json` are a byte-for-byte copy of my-ci's recorded
editor-contract answers (`tests/fixtures/editor-contract/my-ci/` in
`alexhawat/my-ci`), taken from the merge of my-ci's contract 1 pull request
(my-ci #103). They speak contract 1.

`index.json` carries the contract number in its first field. It is advanced to
`2` here because my-ci's contract 2 sets `EDITOR_CONTRACT = 2`; the rest of the
document is still my-ci's own answer.

The three documents `load-v2.json`, `pipeline-v2.json`, `effective-v2.json` and
`preview.json` are **written from the two specifications' contract tables**
(mergeCraft design spec §9 and my-ci spec §9), not copied from my-ci: my-ci's
contract 2 answers do not exist yet (its plans 0006 and 0007 have not merged).
They pin the shape this editor must accept and the reply it must understand.
They are replaced by a byte-for-byte copy of my-ci's
`tests/fixtures/editor-contract/my-ci/` once my-ci's plan 0006 has merged, and
no other file in this directory is edited by hand.
