name: mergeCraft

on:
  # Auto-review on PR open / ready / new commits. mergeCraft reads the native
  # GITHUB_EVENT_PATH, so no ~mergecraft JSON payload is needed — just a prompt.
  pull_request:
    types: [opened, ready_for_review, synchronize]
  # Reports approval on the merge queue's synthetic commit. Use an Action pin
  # that supports merge_group; see docs/workflows.md before enabling a queue.
  merge_group:
    types: [checks_requested]
  # Use workflow_dispatch for an on-demand review. For the separate optional
  # Discuss workflow, see https://github.com/alexhawat/mergeCraft/blob/main/docs/workflows.md#discuss-an-inline-review-finding
  workflow_dispatch:
    inputs:
      prompt:
        description: Prompt for the agent
        required: true
        type: string

permissions:
  # A review needs only read access. Dispatch-driven pushes (`push: restricted`)
  # require contents: write — opt up explicitly if you enable them.
  contents: read
  pull-requests: write
  issues: write
  checks: write
  actions: read

concurrency:
  # Serialize runs per pull request so two reviews cannot race the same PR
  # (the sticky summary comment is upserted, not re-fetched).
  group: mergecraft-${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}
  cancel-in-progress: true

jobs:
  mergecraft:
    if: >
      github.event_name == 'pull_request' ||
      github.event_name == 'workflow_dispatch' ||
      github.event_name == 'merge_group'
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@__CHECKOUT_SHA__ # v7.0.1
        if: github.event_name == 'pull_request' || github.event_name == 'workflow_dispatch'
        with:
          # On pull_request check out the base commit, not the PR merge commit:
          # the reviewer CLI must start on a tree without the pull request's
          # own instruction, settings and MCP files. On workflow_dispatch the
          # expression is empty and actions/checkout keeps its default ref.
          ref: ${{ github.event.pull_request.base.sha }}
          # Do not persist the checkout token into .git/config: mergeCraft adds
          # its own Authorization header, and git sends both on one request.
          persist-credentials: false

      - name: Run mergeCraft
        if: github.event_name == 'pull_request' || github.event_name == 'workflow_dispatch'
        uses: __ACTION_REPO__@__ACTION_SHA__ # __ACTION_PIN__
        with:
          prompt: >
            ${{ github.event_name == 'pull_request'
                && 'Review this pull request.'
                || github.event.inputs.prompt }}
          # #37 / W4 — a single ``uses:`` step walks the configured chain.
          # The ``model:`` input is the chain head; configure the tail via
          # ``models:`` in `.mergecraft/config.yaml`. Uncredentialed entries
          # are skipped with a warning; retryable failures advance. Set
          # ``model_pin: enabled`` ONLY if you want to suppress fallbacks.
          model: anthropic/claude-sonnet
          # model_pin: enabled   # uncomment to suppress fallbacks (legacy semantics)
          # Post mergecraft / mergecraft-approval check runs (gate on approval).
          status_checks: enabled
        env:
          # The pin this job runs (#641). The container cannot read the
          # `uses:` line above, so it learns the pin only from here — omit it and
          # the run records an empty Action pin and cannot report a pin/image
          # mismatch. Keep it equal to the `uses:` ref.
          MERGECRAFT_ACTION_SHA: __ACTION_SHA__
          CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
          # ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
          # CODEX_AUTH_JSON: ${{ secrets.CODEX_AUTH_JSON }}
          # OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
          # TOKENHUB_API_KEY: ${{ secrets.TOKENHUB_API_KEY }}   # + model: tokenhub/hy3
          # GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}       # + model: google/gemini-*

      # Fork PRs receive no reviewer secrets, so there is no approval to enforce.
      - name: Enforce mergeCraft approval
        if: >-
          always() && github.event_name == 'pull_request' &&
          github.event.pull_request.head.repo.full_name == github.repository
        shell: bash
        env:
          GH_TOKEN: ${{ github.token }}
          HEAD_SHA: ${{ github.event.pull_request.head.sha }}
        run: |
          set -euo pipefail
          endpoint="repos/${GITHUB_REPOSITORY}/commits/${HEAD_SHA}/check-runs?check_name=mergecraft-approval&filter=all&per_page=100"
          for attempt in 1 2 3; do
            if checks=$(gh api "$endpoint") &&
               jq -e --arg run "$GITHUB_RUN_ID:$GITHUB_RUN_ATTEMPT" --arg head "$HEAD_SHA" '
                 [.check_runs[] | select(.name == "mergecraft-approval" and .head_sha == $head
                   and .external_id == $run and .app.slug == "github-actions")]
                 | length == 1 and .[0].conclusion == "success"' <<<"$checks" >/dev/null; then
              exit 0
            fi
            if (( attempt < 3 )); then sleep 5; fi
          done
          echo "::error::Could not confirm mergecraft-approval success on $HEAD_SHA"
          exit 1

      # The event handler uses the GitHub API. It needs neither a checkout nor
      # any model credentials. Keep the Action pin equal to the PR review pin.
      - name: Report merge queue approval
        if: github.event_name == 'merge_group'
        id: mergecraft_merge_group
        uses: __ACTION_REPO__@__ACTION_SHA__ # __ACTION_PIN__
        with:
          status_checks: enabled
        env:
          MERGECRAFT_ACTION_SHA: __ACTION_SHA__
