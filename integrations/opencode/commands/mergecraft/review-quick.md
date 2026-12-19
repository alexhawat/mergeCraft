---
description: Fast mergeCraft review — deterministic analyzers only, no LLM call
agent: build
---

Run only the deterministic analyzers over the current change. $ARGUMENTS

```bash
mergecraft review --dry-run       # print the analyzer plan without a model call
```

This engine makes no model call, so it is safe to run often and in tight loops.
The analyzer catalog now runs inside `mergecraft review`; there is no separate
analyzer command. It is a narrowing step, not a substitute for `/mergecraft/review`
— report it as "analyzers only" so nobody mistakes it for a full verdict.
