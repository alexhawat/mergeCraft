# Per-harness Agent Skills packages

mergeCraft ships one **source** skill at [`mergecraft/SKILL.md`](mergecraft/SKILL.md)
and one **shared generated package** at [`shared/mergecraft/SKILL.md`](shared/mergecraft/SKILL.md)
for every harness whose rendered body is identical. Do not edit the generated
package by hand. Harnesses whose installer needs their own path (OpenCode and
Hermes) are marked `release_only` in `harnesses.yaml`; their packages are built
as release assets (`mergecraft-skill-<harness>.tar.gz`) and are not tracked.

Regenerate after changing the source skill or `harnesses.yaml`:

```bash
make agent-packages
```

CI enforces drift with `make agent-packages-check`, which runs
`scripts/gen_agent_packages.py --check` and `agentskills validate` (from the
[`skills-ref`](https://github.com/agentskills/agentskills/tree/main/skills-ref) package)
over the generated tracked directory. It also validates release-only packages from a
temporary directory, except those marked `skip_validate` in `harnesses.yaml` (Hermes).

## Install matrix (G2 verified 2026-08-21)

| Path / command | Harnesses | Notes |
| --- | --- | --- |
| `.agents/skills/mergecraft/` | Codex, Cursor, OpenCode, Gemini CLI, **OpenClaw** | Cross-vendor Agent Skills path. Gemini CLI prefers it over `.gemini/skills/`. |
| `.claude/skills/mergecraft/` | Claude Code, OpenCode | Claude Code does **not** read `.agents/skills/` ([anthropics/claude-code#31005](https://github.com/anthropics/claude-code/issues/31005)). |
| `.github/skills/mergecraft/` | Copilot | Cloud agent, code review, Copilot CLI, and VS Code agent mode. |
| `hermes skills install` | Hermes | Hermes uses `~/.hermes/skills/` or a category-nested project `skills/` tree. |

**OpenClaw** reads `.agents/skills/` only — it does **not** read `.claude/skills/`.
Copying to `.claude/skills/` is a common mistake and will not work.

**Hermes** is a [Nous Research](https://nousresearch.com/) agent. mergeCraft has no
built-in Nous provider, but Nous Portal is OpenAI-compatible: register it under `providers:`
(see [`docs/authentication.md`](../docs/authentication.md)) and a Hermes user can run
mergeCraft on Nous credentials. The Hermes
package declares `required_environment_variables` in frontmatter so Hermes prompts for
provider credentials securely — never paste secrets into the skill body.

## Primary sources

| Harness | Source | Verified |
| --- | --- | --- |
| Codex | https://learn.chatgpt.com/docs/build-skills | 2026-08-21 |
| Cursor | https://cursor.com/docs/skills | 2026-08-21 |
| Grok Bot | https://docs.x.ai/grok-bot/skills-routines-and-automations | 2026-09-01 |
| OpenCode | https://opencode.ai/docs/skills | 2026-08-21 |
| Gemini CLI | https://geminicli.com/docs/cli/skills | 2026-08-21 |
| OpenClaw | https://docs.openclaw.ai/tools/skills | 2026-08-21 |
| Hermes | https://hermes-agent.nousresearch.com/docs/developer-guide/creating-skills | 2026-08-21 |
| Claude Code | https://code.claude.com/docs/en/skills | 2026-08-21 |
| Copilot | https://docs.github.com/en/copilot/how-tos/copilot-on-github/customize-copilot/customize-cloud-agent/add-skills | 2026-09-08 |

All targets implement the [Agent Skills](https://agentskills.io/specification) open
standard (`name` + `description` frontmatter). Future harnesses must cite a primary source
with a retrieval date here, or ship the `AGENTS-mergecraft.md` + `llms.txt` fallback instead of
inventing a path.
