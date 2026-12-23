---
description: Build the mergeCraft review prompt without invoking a model
agent: build
---

Materialize the review prompt for the current change without spending tokens.
$ARGUMENTS

```bash
mergecraft review --dry-run
```

Report the changed paths, the prompt the reviewer would receive, and any error
`--dry-run` prints. It runs no analyzers and calls no model, so it gives no
findings and no verdict.
