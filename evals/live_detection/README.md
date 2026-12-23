# Live detection eval data

Off-CI eval that replays `mergecraft review` at a PR merge commit. Case YAML
lives under `cases/` (not part of `eval-gate`). Stub findings for model-free
runs live under `stub/`.

```bash
uv run mergecraft eval detection mine --limit 40 --window-days 180
uv run mergecraft eval detection run --repeats 3
```

Live provider runs require `--live`, a printed cost estimate, and `--yes`.