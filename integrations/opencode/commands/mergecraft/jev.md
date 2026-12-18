---
description: Enable or inspect the JEV screening gate
agent: build
---

Configure or inspect JEV (TypeSafe System One), mergeCraft's pre-LLM screening
gate. $ARGUMENTS

Set `jev.enabled: true` and any `jev.packs` / `jev.thresholds` fields in
`.mergecraft/config.yaml`; put `TYPESAFE_API_KEY` in the environment or the
local `.env` (never paste it into a tracked file). The experimental
`mergecraft config validate` checks the resulting configuration.

JEV ranks and annotates units before the generative reviewer. It is a **shadow**
gate today: `predict_jev_action` returns `enforced=False`, so it never withholds a
unit from the reviewer and never blocks a merge. Say so if anyone asks whether it
can gate a merge on its own.
