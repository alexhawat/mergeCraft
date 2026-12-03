# mergeCraft architecture model (LikeC4)

Executable architecture for mergeCraft, kept next to the code so a PR that
changes a package updates the model in the same change.

Source of truth for the narrative: [`docs/architecture.md`](../docs/architecture.md).

## Views

| View | Shows |
|---|---|
| `index` | system context: actors, GitHub, model providers, tracing |
| `pipeline` | one review: PR event to published verdict |
| `trust` | trust boundary: config, tier, gates, analyzers, reviewers |
| `offline` | `mergecraft review` path, no GitHub writes |
| `packages` | internal containers and supporting packages |

## Commands

```bash
npx likec4 validate model          # CI gate: fails on invalid model
npx likec4 start model             # live preview, clickable views
npx likec4 export png model -o exports --flat
npx likec4 export json model -o model.json
npx likec4 mcp model               # stdio MCP server for agents
```

## Keeping it true

- Change the model in the same PR as the package it describes.
- Add a relation when a new package talks to an external system.
- `likec4 validate` in CI is the drift check; layout is generated, so do not
  hand-place elements.
