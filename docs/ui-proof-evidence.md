# UI visual proof (`uiProof`)

When a pull request changes user-facing UI files, operators can require a short visual recording or screenshot that is bound to the reviewed head commit. mergeCraft scans the pull request description and issue comments for a documented `Evidence` block. The check is deterministic: it does not call a model.

## Configuration

```yaml
uiProof:
  enabled: false
  paths: []
  severity: advisory
  exemptLabels: []
```

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | Turn the gate on. When `false`, behaviour is unchanged for existing repositories. |
| `paths` | `[]` | Globs for paths that count as UI. When empty, built-in UI globs apply (`**/*.tsx`, `**/components/**`, and similar). |
| `severity` | `advisory` | `advisory` publishes a `Minor` finding; `blocking` publishes `Major`. |
| `exemptLabels` | `[]` | Pull requests carrying any listed label skip the gate. |

## Where proof is read

mergeCraft searches, in order:

1. The pull request description
2. Issue comments on the pull request (fetched once at run start when the gate is enabled)

No other sources are consulted.

## `Evidence` block format

Post a section headed `Evidence:` in the pull request description or in a comment. The block uses simple `key: value` lines. A valid block must include:

- `head_sha` — full 40- or 64-character git commit SHA for the proof (must match the pull request head commit under review)
- At least one visual link via `video:` and/or `screenshot:` (plain URLs), or a markdown image / video link in the block body

Optional fields:

- `steps` — short human summary of what the recording shows
- `manifest_hash` — digest of a step manifest from an automated recorder (opaque to mergeCraft; stored for audit only)

Example:

```markdown
Evidence:
head_sha: abcdef0123456789abcdef0123456789abcdef0123
video: https://example.com/artifacts/walkthrough-demo.mp4
steps: Open settings, toggle dark mode, confirm preview updates
manifest_hash: sha256:4b8f2c1e9a0d3f7b6e5c4a2918071625344b3c2d1e0f9a8b7c6d5e4f3a2b1c0d9e8
```

Screenshots use `screenshot:` instead of `video:`.

### Trust rules

- Proof counts only when `head_sha` equals the reviewed head commit (case-insensitive, full length). Abbreviated SHAs do not match.
- A block whose `head_sha` differs from the current head is **stale** and is reported separately from a wholly missing block.
- Blocks without a visual link do not satisfy the gate.

## Review output

When proof is valid, mergeCraft appends an **Evidence** line to the published review summary linking the primary video or screenshot and noting the SHA match.

When proof is missing or stale, mergeCraft adds a deterministic finding naming the UI paths that triggered the gate (`ui-proof-missing` or `ui-proof-stale`).

## Relation to merge-attention

The merge-attention grade may note verification gaps using informal heuristics. `uiProof` is independent: it is opt-in, configurable, and enforced through typed findings and the approval gate when `severity` is `blocking`.