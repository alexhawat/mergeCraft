---
description: Fast mergeCraft preview — prints the review prompt, no analyzers, no LLM call
agent: build
---

Preview what a review of the current change would send. $ARGUMENTS

```bash
mergecraft review --dry-run       # print the review prompt; no model call, no analyzers
```

This engine makes no model call and runs no analyzer, so it is safe to run often and
in tight loops. The deterministic analyzers run only inside a full `mergecraft review`;
there is no separate analyzer command. It is a preview, not a substitute for
`/mergecraft/review` — report it as "prompt preview only" so nobody mistakes it for a
verdict.
