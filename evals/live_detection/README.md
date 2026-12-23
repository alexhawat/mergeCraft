# Live detection eval data

Off-CI eval that replays `mergecraft review` at a PR merge commit. Case YAML
lives under `cases/` (not part of `eval-gate`). Stub findings for model-free
runs live under `stub/`.

```bash
uv run mergecraft eval detection mine --limit 40 --window-days 180
uv run mergecraft eval detection run --repeats 3
```

Live detection is not available in this build: `--live` always refuses with
`live mergecraft review integration is not enabled in this build`.
