<!-- Generated header — sentinel block below is spliced by scripts/gen_reference_docs.py. -->

# CLI reference

Full `mergecraft` command reference derived from the live Typer application.

**Audience:** consumer

Pass `--help` to any invocation below for its full flag set.

`mergecraft --help` lists the core commands: `init`, `auth`, `provider`, `doctor`,
`review`, and `workflow`. Experimental commands keep their name, flags, exit
codes, and shell completion; `mergecraft --help-all` lists them under one
Experimental panel, and the experimental table below mirrors that list.

Use long options in scripts. For local repository directory options, `--cwd`
is the common spelling. Existing `--repo-root`, directory-valued `--repo`, and
command-scoped short options remain available. For example, `-p` means
`--prompt` on `review` and `--port` on `mcp serve`.

Use `provider auth LABEL --api-key-stdin` for a local key. Private reviews read
`GH_TOKEN` and Logfire reads `MERGECRAFT_LOGFIRE_TOKEN`. To pipe one credential
from a secret manager, pass `--token -` or `--logfire-token -` on the command
that consumes it. These flags require the stdin marker because process arguments
are visible while the command runs.

## Repository and output locations

`review` separates the shell's invocation directory, the selected source
repository, and explicit output destinations. Choose a checkout before choosing
a revision; a diff alone is not a replacement for its surrounding source tree.

| Input or operation | Source/configuration context | Storage and side effects |
|---|---|---|
| `review --cwd PATH` | Selects the local repository. A path that names a subdirectory of a repository or linked worktree resolves to its git work-tree root, and the whole repository is reviewed. When omitted, the git root of the invocation directory is used (the invocation directory itself outside a checkout). Other commands with a `--cwd`, `--repo-root` or `--repo` directory option take an explicit path literally. Repository settings and implicit local `.env` follow the selected local target. | Review snapshots persist in the resolved local repository. Cache entries use that repository’s identity but live in `MERGECRAFT_CACHE_DIR` or the global XDG cache. The parent shell does not change directory. |
| `review --repo PATH` | Selects an existing local repository instead of the caller's repository. | Results persist under that repository; explicit output paths still follow the invocation directory. |
| Remote `--repo URL` or PR source | Acquires a source checkout with the fixed git environment; it does not read the user's global or system git configuration (credential helpers, proxy and CA settings, URL rewrites) or SSH overrides from the environment. Remote acquisition does not load a cloned `.env` as local credentials; a private repository needs a token from `--token`, `GH_TOKEN`, `GITHUB_TOKEN`, or `gh auth token`, and saved git credentials are not used. | Durable `.mergecraft/reviews` records live under selected `--cwd` (default: git root of the invocation directory); snapshots identify the normalized remote URL and resolved commit, with manifests/evidence from the acquired source. |
| `--head REF` or a commit range | When selecting a revision diff (without `--diff`, `--staged`, or `--unstaged`), for a local repository, the reviewed endpoint must equal its checked-out `HEAD`, and the tracked/nonignored working tree must be clean. Otherwise the command rejects the request. | Use a separate `git worktree` or check out the requested revision first. mergeCraft does not silently switch the user's local branch. |
| Default working-tree review | Includes tracked changes and eligible nonignored additions relative to the selected base. Ignored environments/caches are outside source scope. | Oversized, binary, symlink or non-UTF-8 eligible additions are reported as coverage limitations. An empty but incomplete diff is not a clean pass. |
| `--unstaged` | Reads tracked unstaged changes and eligible untracked additions, preserving omission metadata. | Does not stage or commit files. |
| `MERGECRAFT_ENV` / ambient environment | An explicit env-file override wins; existing process variables keep precedence over loaded file values. GitHub Actions skips implicit local `.env` loading; local startup also skips Git-tracked implicit files and links to them. | Relative explicit env-file paths follow the invocation directory. See [authentication](authentication.md). |
| `--output` / `--json` | Explicit destinations are interpreted relative to the invocation directory. | JSONL/SARIF require `--output` before review starts; missing destinations produce a configuration error. |
| `verify-behavior` YAML `repo_path` | Selects the policy/settings root and `startup_command` working directory. Relative paths follow the invocation directory; `~` expands. | Relative verification artifact paths remain relative to the invocation directory. See [verification](verify-behavior.md). |

**Compatibility change:** local `review --range main..HEAD` and `review --head REF`
now require the selected endpoint to match the checkout and refuse staged changes,
unstaged changes, and nonignored untracked source files, including scratch files
such as `notes.txt`. The agent reads the checkout as context, so a commit-only diff
cannot safely describe a different working tree. Commit or stash that work
(`git stash push --include-untracked` also saves untracked files), or review in a
separate clean `git worktree` at the requested revision. Ignored files and
mergeCraft's untracked runtime artifacts do not trigger this refusal. Use the
default working-tree review when you intend to review local edits.

Flag pairs that select two different review inputs are refused with exit code `2`
and a message naming both flags:
`--range` with `--staged`, `--unstaged`, `--base` or `--head`; and `--diff` with
`--range`, `--staged`, `--unstaged`, `--base`, `--head` or `--repo`. The
combination `--staged --unstaged` stays allowed and reviews every uncommitted
change.

Cache reuse requires both a matching review patch/configuration and a trustworthy
source-context identity. Changing surrounding tracked or nonignored source,
the base revision, or the reviewed endpoint invalidates reuse. When context
cannot be safely fingerprinted, caching is skipped instead of claiming a hit.
This includes submodules, external symlinks, unreadable source, and contexts
exceeding 10,000 files or 64 MiB. Debug logging explains the skip without
including file contents. External symlinks remain uncached because registered
cross-repository roots can make their mutable targets visible to review tools;
the selected repository's digest does not identify those targets.

Untracked `.mergecraft/reviews/`, `.mergecraft/analyzer-cache/` and the legacy
`.mergecraft/audit.jsonl` are generated output: they do not dirty an explicit
local revision review, enter its diff, or invalidate its result cache. Tracked
files at those locations still count as source. Other nonignored untracked
files, including repository configuration, continue to count.

A credential file that is new to the change is never review input, in any local
review mode (the default merge-base diff, `--staged`, `--unstaged`, both together,
`--head` and `--range`). New means untracked, staged but not yet committed, or
committed on the branch under review: any credential file the comparison base
does not already have. The file's bytes are never read into the diff; a review
reports each one as `credential file not reviewed: <path>`, and a review whose
only change is one of them is inconclusive, not a pass. A credential-named file
that the base already tracks (a test fixture `server.pem`, a checked-in
`.npmrc`) is in history already and is reviewed like any other file.

Credential files are recognised by name, at any depth and in any letter case,
with trailing spaces and dots ignored (`.netrc .` counts as `.netrc`):

- `.env*` (`.env`, `.env.local`, `.envrc`, and `.env.example` too);
- `.netrc`, `_netrc`, `.npmrc`, `.yarnrc.yml`, `.pypirc`, `.git-credentials`,
  `.pgpass`, `.my.cnf`, `.dockercfg`, `.dev.vars`, `credentials.json`;
- names starting with `id_rsa`, `id_dsa`, `id_ecdsa` or `id_ed25519`
  (`id_rsa_deploy` too), except those ending in `.pub`;
- names ending in `.pem`, `.key`, `.p12`, `.pfx`, `.jks`, `.keystore` or `.kdbx`;
- `.docker/config.json`, `.aws/credentials`, `.kube/config`, and every file
  under an `.ssh` directory except `*.pub` and `known_hosts`;
- `service-account*.json`, and names starting with `secrets.` and ending in
  `.yaml`, `.yml`, `.json`, `.toml` or `.env` (`secrets.yaml`,
  `secrets.prod.yaml`);
- `.mergecraft/config.local.yaml` and the file `MERGECRAFT_ENV` names;
- Terraform and Packer variable and state files: exact names `terraform.tfvars`,
  `terraform.tfvars.json`, `terraform.tfstate` and `terraform.tfstate.backup`,
  and names ending in `.tfvars`, `.tfvars.json`, `.auto.tfvars`,
  `.auto.tfvars.json`, `.tfstate`, `.tfstate.backup` or `.pkrvars.hcl`
  (`*.tfvars.example` and `*.tfvars.sample` are not withheld).

A changed file whose name is not valid UTF-8 cannot be checked against these
names, so it is left out the same way and reported as
`undecodable path not reviewed: <path>`; a deleted file is not affected.

Local review's diff path — diff materialization, local-source git probes,
review-result cache identity and remote `--repo` acquisition — runs on the
fixed git tier: it ignores the user's global and system git configuration and
environment overrides (`GIT_CONFIG_GLOBAL`, `GIT_CONFIG_PARAMETERS`,
`GIT_CONFIG_COUNT`, `GIT_DIFF_OPTS`, `GIT_EXTERNAL_DIFF`), pins diff output
(including `diff.suppressBlankEmpty=false` and `core.abbrev=auto`), and makes
attribute-selected clean, smudge and process filter drivers inert so those
operations never run a configured filter. The hosted Action path is unchanged;
other local-review helpers keep their existing git behavior. Read-only object
lookups such as `rev-parse`, `cat-file`, `ls-tree` and `show` keep the safe
`git_argv` configuration pins and do not run filters. The fixed-tier commands
do not read the global config, so a global `safe.directory`
entry is not an ownership exemption: a repository the ownership check refuses
exits with the configuration-error code and a message naming `safe.directory`
and the path. The materialized diff path is printed on the CLI console,
relative to the invocation directory when it is inside it, or with the home
directory shown as `~`. Remote `--repo` fetches use the same fixed git
environment and ignore the user's global or system git configuration
(credential helpers, proxy and CA settings, URL rewrites) and SSH overrides
from the environment; a private repository needs a token from `--token`,
`GH_TOKEN`, `GITHUB_TOKEN`, or `gh auth token`, and saved git credentials are
not used.

Local review's working-tree status reporting (primary and extra roster
reviewers), MCP git, checkout and cross-repository tools, dependency-prep
dirty-path check and baseline worktree checkout run on the fixed git tier: they
ignore the user's global and system git configuration and environment overrides
(`GIT_CONFIG_GLOBAL`, `GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT`,
`GIT_DIFF_OPTS`, `GIT_EXTERNAL_DIFF`), pin diff output (including
`diff.suppressBlankEmpty=false` and `core.abbrev=auto`), and make
attribute-selected clean, smudge and process filter drivers inert so those
operations never run a configured filter. The hosted Action path keeps its
existing git behavior for these calls, including repository smudge/clean
filters such as Git LFS. Read-only object lookups in other local-review
helpers, such as `rev-parse`, `cat-file`, `ls-tree` and `show`, keep the safe
`git_argv` configuration pins and do not run filters.

The commands that write a credential to `.env` (`mergecraft auth`, `provider`,
`tracing logfire`) refuse to write when `.env` is a symbolic link or not a
regular file, and refuse to add the ignore rule when `.gitignore` is one; the
message names the relative path and says nothing was written. A `MERGECRAFT_ENV`
file you named is written wherever it points.

The CLI's local file/environment rules are separate from Action checkout and
operator-setting snapshots. Bound Action reviews retain their immutable reviewed
commit for approval and completion. An unbound run can publish a diagnostic
completion against the current API head, but cannot approve it. A later PR push
needs a new review.

<!-- BEGIN:cli-commands -->
| Command | Description |
|---------|-------------|
| `mergecraft auth claude` | Save a Claude Code OAuth token as CLAUDE_CODE_OAUTH_TOKEN. |
| `mergecraft auth codex` | Mint a Codex subscription credential and save it as CODEX_AUTH_JSON. |
| `mergecraft auth cursor` | Save a Cursor API key as CURSOR_API_KEY. |
| `mergecraft auth gemini` | Save a Gemini API key as GEMINI_API_KEY. |
| `mergecraft auth logfire` | Save a Logfire write token + project for the `logfire` tracing sink. |
| `mergecraft auth minimax` | Save a MiniMax API key as MERGECRAFT_CUSTOM_PROVIDER_API_KEY. |
| `mergecraft auth opencode` | Save OpenCode Zen credentials as OPENCODE_AUTH_JSON. |
| `mergecraft auth tokenhub` | Save a Tencent TokenHub API key as TOKENHUB_API_KEY. |
| `mergecraft doctor` | Diagnose git, providers, analyzers, auth, config, workflow auth, and MCP wiring. |
| `mergecraft init` | Scaffold `.mergecraft/config.yaml` and an example workflow (local, no API). |
| `mergecraft provider add --label LABEL` | Register a provider in config and allocate an indexed `.env` slot. |
| `mergecraft provider auth` | Authenticate one registered provider into indexed `LLM_PROVIDER_*` secrets. |
| `mergecraft provider delete <label>` | Remove a provider label from config (env index gap is preserved). |
| `mergecraft provider disable <label>` | Clear one provider's credentials so GitHub CI and the local CLI stop using it. |
| `mergecraft provider edit <label>` | Update an existing provider entry in config. |
| `mergecraft provider enable <label>` | Authenticate one provider — the enable half of the toggle. |
| `mergecraft provider harnesses` | List supported agent harnesses (generated from code). |
| `mergecraft provider list` | List registered provider labels. |
| `mergecraft provider migrate` | Migrate legacy `*_API_KEY` env vars into indexed provider registry layout. |
| `mergecraft provider status` | Show the reviewer roster, credentials, wiring, and dispatch order. |
| `mergecraft review` | Review a local git diff offline (no GitHub Action / PR posting). |
| `mergecraft workflow agents setmodel --agent AGENT` | Wire an agent's primary model into a mergeCraft workflow step. |
| `mergecraft workflow list` | List provider/model wiring present in mergeCraft workflow steps. |
| `mergecraft workflow model add <model>` | Wire a registered model into `with.model` on a mergeCraft workflow step. |
| `mergecraft workflow model prioritize` | Promote one model ahead of another in the workflow fallback chain. |
| `mergecraft workflow provider add --label LABEL` | Register a provider and wire indexed custom-provider env keys into the workflow. |
| `mergecraft workflow provider harnesses` | List supported agent harnesses (generated from code). |
| `mergecraft workflow sync` | Keep mergecraft.yml auth wiring in sync with the committed agent roster. |

### Experimental commands

| Command | Description |
|---------|-------------|
| `mergecraft agent add-model <name> <slug>` | Experimental. Append a registered model to an agent's chain (no-op when duplicate). |
| `mergecraft agent assign-model <name> <slot> <slug>` | Experimental. Register the model when needed, assign the slot, wire harness providers into `mergecraft.yml`, and set `with.model` on p0 for the `reviewer` agent (idempotent). |
| `mergecraft agent create <name>` | Experimental. Create a new roster entry with role defaults. |
| `mergecraft agent delete <name>` | Experimental. Remove an agent binding (refuses the last required reviewer or verifier). |
| `mergecraft agent list` | Experimental. List every agent, role, model chain, and dispatch level. |
| `mergecraft agent remove-model <name> <token>` | Experimental. Remove a model slot and compact the chain. |
| `mergecraft agent set-after <name> <after>` | Experimental. Change dispatch ordering after agent creation. |
| `mergecraft agent show <name>` | Experimental. Show one agent's chain, resolved model, and effective limits. |
| `mergecraft agent-local add-model <name> <slug>` | Experimental. Append a registered model to an agent's chain (no-op when duplicate). |
| `mergecraft agent-local assign-model <name> <slot> <slug>` | Experimental. Register the model when needed and assign the slot in `.mergecraft/config.local.yaml` (local-only; does not change CI workflow). |
| `mergecraft agent-local create <name>` | Experimental. Create a new roster entry with role defaults. |
| `mergecraft agent-local delete <name>` | Experimental. Remove an agent binding (refuses the last required reviewer or verifier). |
| `mergecraft agent-local list` | Experimental. List every agent, role, model chain, and dispatch level. |
| `mergecraft agent-local remove-model <name> <token>` | Experimental. Remove a model slot and compact the chain. |
| `mergecraft agent-local set-after <name> <after>` | Experimental. Change dispatch ordering after agent creation. |
| `mergecraft agent-local show <name>` | Experimental. Show one agent's chain, resolved model, and effective limits. |
| `mergecraft agents addbackupmodel` | Experimental. Append a registered model to an agent's backup chain. |
| `mergecraft agents list` | Experimental. List agent bindings with model chain, prompt id, and tool count. |
| `mergecraft agents set <role>` | Experimental. Write a single agent binding override into `.mergecraft/config.yaml`. |
| `mergecraft agents setmodel` | Experimental. Replace the primary model for an agent role; backups are preserved. |
| `mergecraft agents show <role>` | Experimental. Show resolved prompt text and MCP tool names for one role. |
| `mergecraft analyzers detect` | Experimental. Show analyzers that would run for changed paths in this repo. |
| `mergecraft analyzers explain <analyzer-id>` | Experimental. Print manifest fields and notes for one analyzer. |
| `mergecraft analyzers export <analyzer-id>` | Experimental. Run one analyzer and export findings as SARIF. |
| `mergecraft analyzers list` | Experimental. List catalog analyzers and whether they would enable here. |
| `mergecraft analyzers lock` | Experimental. Write or refresh `.mergecraft/analyzers.lock` for managed tools. |
| `mergecraft analyzers run <analyzer-id>` | Experimental. Execute one analyzer against the working tree. |
| `mergecraft ask` | Experimental. Show a file-line excerpt or canned text; does not call a model. |
| `mergecraft audit export` | Experimental. Export the audit log as a versioned JSON object with an events array. |
| `mergecraft audit verify` | Experimental. Verify the audit hash chain and print any broken line numbers. |
| `mergecraft cache clear` | Experimental. Remove every entry from the run cache. |
| `mergecraft cache info` | Experimental. Show cache location, byte ceiling, and current usage. |
| `mergecraft cache prune` | Experimental. Evict oldest entries until usage is within the byte ceiling. |
| `mergecraft capabilities` | Experimental. Print the review-only capability manifest. |
| `mergecraft config explain <key>` | Experimental. Explain which precedence layer wins for a config key. |
| `mergecraft config set <key> <value>` | Experimental. Write a supported config key into `.mergecraft/config.yaml`. |
| `mergecraft config show <key>` | Experimental. Show a resolved config value and the precedence layer that supplied it. |
| `mergecraft config tracing` | Experimental. Render the resolved tracing config — sinks, retention, redaction, token redacted. |
| `mergecraft config validate` | Experimental. Strictly parse contributing files and validate their merged configuration. |
| `mergecraft context explain` | Experimental. Explain why retrieved context was selected for a review. |
| `mergecraft context inspect` | Experimental. Report sources, scope, provenance citations, and token totals. |
| `mergecraft context search <query>` | Experimental. Search retrieved review context for a query. |
| `mergecraft describe` | Experimental. Print a PR title, summary, walkthrough, risk areas, and testing notes. |
| `mergecraft evidence show <finding-id>` | Experimental. Show the evidence packet for a finding. |
| `mergecraft evidence verify <finding-id>` | Experimental. Replay verification for a finding's evidence packet (not an approval). |
| `mergecraft explain` | Experimental. Explain a stored finding or the current working-tree change. |
| `mergecraft findings brief <source>` | Experimental. Validate and export a fix brief. Never invokes an agent or writes files. |
| `mergecraft findings brief-schema` | Experimental. Print the machine-readable schema for a fix brief. |
| `mergecraft findings carryover --pr N` | Experimental. File one issue per unresolved mergeCraft finding. Dry run unless `--apply`. |
| `mergecraft findings export --pr N` | Experimental. Print the findings a merge would bury. Never writes anything. |
| `mergecraft findings ledger --pr N` | Experimental. Print the open-PR finding ledger from formal reviews. Never writes. |
| `mergecraft findings outcomes --pr N` | Experimental. Advisory human outcomes for published mergeCraft findings. |
| `mergecraft friend` | Experimental. Open the local visual editor for review pipelines. |
| `mergecraft health run` | Experimental. Emit JSON health status for the running mergeCraft installation. |
| `mergecraft jev disable` | Experimental. Write `jev.enabled: false` to the committed config. |
| `mergecraft jev enable` | Experimental. Write `jev.enabled: true`. Prompt for and save `TYPESAFE_API_KEY` when unset. |
| `mergecraft jev set <key> <value>` | Experimental. Write one Jev parameter, validated through `JevSettings` before writing. |
| `mergecraft jev status` | Experimental. Show config, credential presence, and effective Jev values. |
| `mergecraft learnings active` | Experimental. List only the active (promoted) learning entries. |
| `mergecraft learnings influence` | Experimental. List active + staging learning entries with their provenance. |
| `mergecraft learnings staging` | Experimental. List only the staging (quarantined) learning entries. |
| `mergecraft lens list` | Experimental. List bundled lens ids and display titles. |
| `mergecraft lens show <lens-id>` | Experimental. Show rubric, triggers, evidence, and tool classes for one lens. |
| `mergecraft lens test <lens-id>` | Experimental. Preview one lens dispatch (rubric + routing context) for a diff fixture. |
| `mergecraft mcp list` | Experimental. Print the resolved MCP tool names for a role. |
| `mergecraft mcp serve` | Experimental. Start the MCP server over HTTP or stdio (public role only) for a workspace and role. |
| `mergecraft memory export --output OUTPUT` | Experimental. Export repo memory to a JSON bundle. |
| `mergecraft memory feedback` | Experimental. Record accepted / dismissed / disputed feedback for a finding fingerprint. |
| `mergecraft memory forget` | Experimental. Remove one active memory entry. |
| `mergecraft memory import <bundle-path>` | Experimental. Import a memory export bundle into a repository. |
| `mergecraft memory list` | Experimental. List active memory entries for a repository. |
| `mergecraft memory show` | Experimental. Show one memory entry by id. |
| `mergecraft memory validate` | Experimental. Validate the repo memory document for structure, staleness, and conflicts. |
| `mergecraft model add <model-id>` | Experimental. Register a model on a provider in config (env override optional). |
| `mergecraft model delete <provider> <model-id>` | Experimental. Remove a model from a provider (model index gap is preserved). |
| `mergecraft model list` | Experimental. List models registered on each provider. |
| `mergecraft models list` | Experimental. List curated model slugs and whether credentials are detected locally. |
| `mergecraft models set <slugs>` | Experimental. Write an ordered `models:` list to `.mergecraft/config.yaml`. |
| `mergecraft models show` | Experimental. Show effective model order, env override, and the slug that would win now. |
| `mergecraft opencode doctor` | Experimental. Report whether the OpenCode integration is fully wired. |
| `mergecraft opencode install` | Experimental. Install OpenCode commands, subagents, plugin, and MCP config. |
| `mergecraft plan` | Experimental. Preview model chain, toolset, analyzers, and token estimate without provider calls. |
| `mergecraft policy effective` | Experimental. Show the effective policy set and the source of every rule. |
| `mergecraft policy explain --path PATH` | Experimental. List effective rules for a path and name each rule's source layer. |
| `mergecraft policy lint` | Experimental. Validate policy rule YAML under `.mergecraft/policy/`. |
| `mergecraft policy simulate` | Experimental. Simulate a proposed rule against past PRs. |
| `mergecraft policy test --fixtures FIXTURES` | Experimental. Run should-trigger and should-not policy fixtures. |
| `mergecraft profile recommend --risk RISK` | Experimental. Print the review profile auto-selected from `--risk`. |
| `mergecraft replay` | Experimental. Replay a stored review run from local traces (read-only). |
| `mergecraft report <packets>` | Experimental. Write review metrics from stored evidence packets. |
| `mergecraft requirements explain <requirement-id>` | Experimental. Explain one requirement by id; unknown ids are an error. |
| `mergecraft requirements inspect` | Experimental. List ingested requirements and their states. |
| `mergecraft run diff` | Experimental. Compare two stored review runs by event kind. |
| `mergecraft run inspect` | Experimental. Inspect a stored review run (or list known run ids). |
| `mergecraft support-bundle write` | Experimental. Write a support bundle archive to OUTPUT. |
| `mergecraft traces show <run-id>` | Experimental. Read back the local JSONL traces for the given run id (re-redacts on render). |
| `mergecraft tracing logfire disable` | Experimental. Disable Logfire tracing by removing the token + project locally and on GitHub. |
| `mergecraft tracing logfire enable` | Experimental. Enable Logfire tracing by writing the token + project locally and on GitHub. |
| `mergecraft tracing logfire unwire-workflow` | Experimental. Remove Logfire tracing wiring from the consumer workflow. |
| `mergecraft tracing logfire wire-workflow` | Experimental. Wire Logfire tracing into the consumer workflow. |
| `mergecraft trust set-agent-sandbox <tier>` | Experimental. Write `trust.agentSandbox` to the committed config at `--cwd`. |
| `mergecraft trust set-self-review <level>` | Experimental. Write `trust.selfReview` to the committed config at `--cwd`. |
| `mergecraft trust show` | Experimental. Show the effective trust policy, level, and resolution source. |
| `mergecraft update` | Experimental. Reinstall mergecraft at the latest release, keeping installed extras. |
| `mergecraft verify-behavior` | Experimental. Reproduce a bug or verify acceptance criteria in a running app. |
| `mergecraft watch --pr N` | Experimental. Stream a PR/issue timeline as one JSON line per new event. |
| `mergecraft xrepo explain` | Experimental. Explain a cross-repo finding, or report producer/consumer contract breakage. |
<!-- END:cli-commands -->

The bare `gha` group invocation (no subcommand) is the Docker action's runtime
entry point — it is a Typer group callback, not a `registered_commands` leaf
itself, so it is described here in prose rather than as its own table row;
`mergecraft gha token` above is the one real leaf command under that group.

## Reports from stored review packets

`mergecraft report` reads packet files or directories of downloaded artifacts and
writes a new JSON file. It runs locally without provider calls:

```sh
mergecraft report ./review-artifacts --output ./review-report.json
```

The output path must not already exist. Directory discovery includes
`*-merge-evidence-packet.json`, `merge-evidence-packet.json`, `run-packet.json`,
and `packet-*.json`; explicit file arguments can use other names. Symlinked
packet files and non-regular files are not read. Invalid packets and non-PR
packets are counted separately.

The three metrics have deliberately narrow definitions:

- `acceptance_rate` is the **review pass rate** among full reviews with a decisive
  success or failure verdict. It does not measure whether a human accepted a
  finding. Neutral outcomes, unknown verdicts, lite reviews, and skips are
  reported separately and excluded from this denominator.
- `cost_per_pr_usd` is the mean sum of recorded reviewer model costs per PR,
  including distinct runs, for PRs whose included non-skip runs all have known
  cost. Partial or unavailable costs remain explicit; they are not treated as
  zero. Estimate and subscription-equivalent qualifications are retained. This
  is recorded reviewer usage, not a provider invoice or a complete accounting of
  every auxiliary model call.
- `time_to_review_seconds` is mean recorded reviewer execution duration for
  measured non-skip runs. It is not the wait between opening a PR and receiving
  its first review, and overlapping analyzer or judge timings are not added.

Sample counts accompany each metric. A metric without observations is `null`.
Copied packets from the same run are deduplicated; conflicting snapshots of one
run are excluded and counted. Older packets without run identity are deduplicated
by content, so identical historical runs cannot be distinguished from copies.
Older packets also lack cost measurements and contribute no invented cost.

Keep separate downloaded artifact directories for the runs you want to compare.
The report describes the files supplied to it; it does not fetch missing history.
Repeated runs written to the same evidence directory can overwrite the previous
packet for that PR.

## Local coverage toolchain

`mergecraft review --with-coverage --shell enabled` uses the `coverage`
executable on `PATH` for both test collection and JSON export. Activate the
consumer project's environment containing coverage, pytest, and its test
dependencies before running a separately installed mergeCraft CLI. If no
`coverage` executable is found, mergeCraft uses the coverage module in its own
Python environment when available. The existing trusted-source and sandbox
requirements still apply; the GitHub Action consumes declared CI evidence
instead of running consumer tests.

## JSON output schema

Every CLI `--json` payload carries a top-level `schema_version` field, currently
`"1.0.0"`. That value is versioned independently of the review snapshot model
and of the agent JSONL protocol: bumping it announces a change to the shape of
CLI JSON output only, and does **not** by itself mean the review snapshot or the
agent wire format changed. The converse also holds — a change to either of those
contracts does not move the CLI stamp.

## Version startup

Standalone `mergecraft --version` and `mergecraft -v` read package/build identity
without loading application settings or repository `.env` files. Build identity
uses the process `MERGECRAFT_BUILD_COMMIT` value first, then baked build metadata,
then the source checkout's Git HEAD. The existing `build_commit` field-name alias
is a fallback only when the uppercase variable is absent or empty. Values are
stripped; a whitespace-only primary value supplies no override. These names are
build provenance, not operator settings to add to `.env`.

## Environment variables

`mergecraft` honours these operator-facing environment variables. Each row names
what the variable bounds, the default it falls back to when unset, and where it
applies. Variables not listed here are internal, generated, or reserved and are
not part of the operator contract.

| Variable | What it bounds | Default | Where it applies |
| --- | --- | --- | --- |
| `MERGECRAFT_AGENT` | Explicit agent harness (`agents-sdk`, `claude`, `codex`, `opencode`, `gemini`, `cursor`); an unknown value falls through to auto-selection | unset — auto-select from credentials and model | local CLI and Action runs |
| `MERGECRAFT_AGENT_TIMEOUT` | Seconds before an agent subprocess is killed | `3600` | every harness invocation and the credential broker |
| `MERGECRAFT_CACHE_DIR` | Run-cache root directory | `~/.cache/mergecraft/run-cache` (honours `XDG_CACHE_HOME`) | CLI runs that use the cache |
| `MERGECRAFT_CACHE_MAX_BYTES` | Byte ceiling for the run cache, in bytes | `536870912` (512 MiB) | cache prune and eviction |
| `MERGECRAFT_CAPTURE_VERDICTS` | Opt-in verifier-verdict capture; `1` appends one redacted line per verdict (including dropped findings) to `judge-verdicts.jsonl` in the run's evidence directory | unset — capture off | offline `mergecraft review --capture-verdicts` and Action review runs |
| `MERGECRAFT_CDP_URL` | Chrome DevTools Protocol base URL for the browser driver | `http://127.0.0.1:9222` | `verify-behavior` browser driver |
| `MERGECRAFT_CONFIG` | Explicit path to the repo config file | unset — discovered at `<repo>/.mergecraft/config.yaml` | config resolution and the `config`/`tracing` commands |
| `MERGECRAFT_CONTEXT_RETRIEVAL_TIMEOUT_S` | Seconds allowed for one context-retrieval call | `30` | review context retrieval |
| `MERGECRAFT_COST_BUDGET_USD` | Per-run spend ceiling, in US dollars | `3.0` | budget enforcement (exhaustion maps to inconclusive) |
| `MERGECRAFT_EGRESS_DNS_RESOLVERS` | Comma-separated IPv4 resolvers allowed inside the analyzer network namespace | host `/etc/resolv.conf` nameservers (fallback `1.1.1.1`) | isolated analyzers |
| `MERGECRAFT_ENV` | Explicit path to the `.env` file loaded at CLI startup | unset — git-root `.env`, skipped inside GitHub Actions | CLI startup and credential writers |
| `MERGECRAFT_EVIDENCE_DIR` | Parent directory for the emitted evidence packet and the captured `judge-verdicts.jsonl` | unset — `$RUNNER_TEMP/mergecraft`, else the run temp dir | review evidence-packet emission |
| `MERGECRAFT_EXTERNAL_OPERATION_TIMEOUT_S` | Upper bound, in seconds, applied to every registered external operation | `600` | external I/O within a run |
| `MERGECRAFT_JUDGE_MODEL` | Model slug recorded as the verifier-judge pin; wins over the config `review.judgeModel` value and the harness default | unset — the harness pin map, else the run's own model | verifier judge dispatch and verdict records |
| `MERGECRAFT_KEEP_TMP` | Any non-empty value keeps all of the offline review's `mergecraft-diff-review-*` temp directory, including the scratch (materialized diff, prompts, agent home) | unset — the scratch is removed when the process exits; the `evidence/` subdirectory (evidence packet, Jev shadow log, `--capture-verdicts` output) and `jev-shadow.jsonl` are kept | local and offline review |
| `MERGECRAFT_LOG_FORMAT` | Log sink format: `json` or `text` | `text` | CLI and Action logging |
| `MERGECRAFT_LOG_LEVEL` | Loguru level name (`TRACE` through `CRITICAL`) | unset — `INFO`, or `DEBUG` under `ACTIONS_STEP_DEBUG` / `--verbose` | CLI logging |
| `MERGECRAFT_MAX_DIFF_LINES` | Diff line ceiling before scope reduction is recorded | `50000` | review diff loading |
| `MERGECRAFT_MODEL` | Model slug override; wins over the config `models:` list | unset — the first configured model | model resolution |
| `MERGECRAFT_AGENTS_SDK_MODEL` | Default `provider/model` slug for `mergecraft.agents_sdk.review_agent` when using the optional `[agents]` extra | unset — `gpt-4o-mini` with `OPENAI_API_KEY`, or `opencode-go/deepseek-v4.1-flash` with `OPENCODE_GO_API_KEY` | OpenAI Agents SDK integration |
| `MERGECRAFT_NONINTERACTIVE` | Truthy disables interactive prompts | unset — prompts when stdin is a TTY | CLI interactive commands |
| `MERGECRAFT_OPENCODE_OTEL_PLUGIN` | Package path or spec of [opencode-plugin-otel-v2](https://github.com/alexhawat/opencode-plugin-otel-v2); when set and tracing exports to `otel` or `logfire`, OpenCode 2.x runs emit per-LLM-step and per-tool spans into the review's trace | unset — not loaded | OpenCode tracing |
| `MERGECRAFT_OTEL_ENDPOINT` | OTLP/HTTP endpoint for the `otel` tracing sink; setting it implies OTLP when no destination is chosen | unset | tracing sink resolution |
| `MERGECRAFT_RUN_TIMEOUT_S` | Whole-run wall-clock ceiling, in seconds | `3600` | run bounds |
| `MERGECRAFT_TEMP_DIR` | Run temp directory override | unset — the run's own temp dir, else `/tmp` | checkout, MCP shell, git, and agent seams |
| `MERGECRAFT_TEMP_PARENT` | Preferred parent directory for created temp dirs (avoids world-writable `/tmp`) | unset — `$RUNNER_TEMP`, else `~/.cache/mergecraft/tmp` | temp-dir creation |
| `MERGECRAFT_TOKEN_BUDGET` | Advisory per-run token target | `2000000` | usage reporting; overages do not fail the review or stop later reviewers (scaled by `review.roundBudgets`) |
| `MERGECRAFT_TOOL_CALL_BUDGET` | Per-run tool-call ceiling | `500` | budget enforcement (scaled by `review.roundBudgets`) |
| `MERGECRAFT_TRACE_DIR` | Directory for local JSONL traces | `.mergecraft/traces` | tracing and the `replay`/`run inspect` commands |
| `MERGECRAFT_TRACING` | Boolean toggle for tracing | unset — disabled unless config enables it | tracing resolution |
| `MERGECRAFT_TRACING_CONTENT` | Payload capture level: `off`, `metadata`, `redacted`, or `full` | `redacted` | agent and tool span capture |
| `MERGECRAFT_TRACING_PROJECT` | Logfire project label written alongside the Logfire write token | unset | Logfire tracing |
| `MERGECRAFT_TRACING_REGION` | Logfire OTLP region: `us` or `eu` | `us` | Logfire tracing |
| `MERGECRAFT_TRACING_TO` | Tracing destination: `local_files`, `otel`, or `logfire` | unset — JSONL file sink when tracing is on | tracing sink resolution |

### Control switches

Two switches weaken a control. Each is honoured only when set to the exact string
`1` (`true` or `yes` does nothing), and the error that refuses the action names the
switch that overrides it. Leave both unset unless you are on a disposable machine.

| Variable | What it allows | Default |
| --- | --- | --- |
| `MERGECRAFT_ALLOW_UNSANDBOXED_SHELL` | `--shell enabled` runs even when no sandbox backend is available | unset — the run refuses |
| `MERGECRAFT_ALLOW_ROOT` | Running as root outside the mergeCraft Action image, for local development | unset — the run refuses |

## See also

- [Action reference](action-reference.md)
- [Exit codes](EXIT-CODES.md)
- [Landing README](../README.md)
