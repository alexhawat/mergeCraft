---
description: Set up mergeCraft in this repo for OpenCode
agent: build
---

Set up mergeCraft in this repository per
<https://github.com/alexhawat/mergeCraft/blob/main/AGENTS-mergecraft.md>, using the
`opencode` harness.

1. Install the CLI (uv fetches its own Python — do not install Python):

   ```bash
   uv tool install mergecraft-action   # latest published release; upgrade with the experimental `mergecraft update`
   ```

2. Scaffold:

   ```bash
   mergecraft init
   ```

3. In `.mergecraft/config.yaml` set `harness: opencode` and a model chain, for
   example `models: ["<provider>/<model>"]`. For a third-party
   OpenAI-compatible gateway, read `docs/authentication.md` and print the
   `MERGECRAFT_CUSTOM_PROVIDER_BASE_URL` / `MERGECRAFT_CUSTOM_PROVIDER_API_KEY`
   pair for the user to set as secrets — never handle the key.

4. **STOP.** Ask the user to run one `mergecraft provider auth <label-or-id>
   --scope github` command themselves (or `--scope local` for evaluation).
   Never invent, paste, or commit credentials.

5. Optional, on request: enable the JEV screening gate in `.mergecraft/config.yaml`
   (`jev.enabled: true`, with `TYPESAFE_API_KEY` in the environment or `.env`) and
   configure tracing with `mergecraft auth logfire`.

6. Install this integration (experimental commands):

   ```bash
   # `mergecraft opencode` is experimental
   mergecraft opencode install
   mergecraft opencode doctor --strict
   ```

   The installer copies commands, agents, and the plugin into `.opencode/`, adds
   the `mcp.servers.mergecraft` block, and sets `harness: opencode`.

7. Commit only `.mergecraft/config.yaml`, `.mergecraft/learnings.md`,
   `.github/workflows/mergecraft.yml`, the new `.opencode/**` and
   `opencode.jsonc`, and any `.gitignore` lines `init` added. Open a PR.

Default workflow does not listen for `@mergecraft review` comments; comment
triggers are opt-in (`docs/workflows.md`).
