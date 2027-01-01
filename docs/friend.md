# Local pipeline editor (experimental `mergecraft friend`)

The experimental `mergecraft friend` starts a small web page on your machine that shows the
review pipeline in the current checkout, reports what is wrong with it, and
saves a corrected configuration through the same writer the CLI uses. It is a
local, single-user tool: it binds `127.0.0.1` and never reaches another host.
It can also run as the hosted compute service that a host such as my-ci embeds
in its own page; that mode serves one Unix socket and nothing else, and is
described in [Hosted by my-ci](#hosted-by-my-ci).

## Start and stop

```bash
# experimental command
mergecraft friend
```

The experimental command prints one address and opens it in your browser:
```text
mergecraft friend listening on http://127.0.0.1:<port>/#token=<token>
```

The editor stops when you press Ctrl-C in the terminal that started it. Its
exit codes are `0` on a normal stop, `2` for an unknown option, and `30` when
`--cwd`, `--repos-dir` or `--library-dir` names something that is not a usable
directory.

| Option | Meaning |
|--------|---------|
| `--port N` | Loopback port. `0` (the default) asks the operating system for a free one. |
| `--no-open` | Print the address and do not open a browser. |
| `--cwd DIR` | Checkout to open as the local workspace. Defaults to the current directory; its git root is opened, and the directory must be inside a git checkout. |
| `--repos-dir DIR` | A directory whose direct children are local clones. Repeatable. A value that is not a directory exits `30`. |
| `--library-dir DIR` | Where saved pipelines are kept. Defaults to `~/.config/mergecraft/pipelines`; it does not follow `XDG_CONFIG_HOME`. A value that exists and is not a directory exits `30`. |

There is no `--host` option: the bind address is always the literal loopback
address. Outside a git checkout the page starts with no workspace and says so.

## Hosted by my-ci

Use **+ Reviewer** to add a reviewer or **Templates** to preview a replacement.
**Cancel setup** leaves the draft unchanged. **Add lens** searches the catalog
and lets you choose a base reviewer to wait for. See
[Library and templates](#library-and-templates) for scheduling and model selection.

Cancelling a key prompt leaves your draft and undo history intact. Storing a
key refreshes the names available to the editor. Saving settings acknowledges
only the submitted changes. Later edits and changes for the other destination
remain in the draft. A base pull request takes effect after it merges.

Open a field’s **About** disclosure for its options, destination and available
limits. Escape returns focus to the disclosure. Rejected settings stay visible
beside their errors. Correct them before saving. For example, a timeout above
the displayed maximum can be lowered without losing other draft edits.

Filter models by provider or search the full ID. Filtering leaves the chain
unchanged. Enter a supported `provider/model` under **Other model** for an
unlisted ID. The base configuration only accepts registered models. Register
those with the experimental `mergecraft model add` command first. For my-ci slots, review the credential
name when changing providers. Moving a slot keeps its own credential name.

Open Analyzers to filter checks by name, language, category, state or source. Auto checks depend on changed files. Explicit On and Off override the group switch. Reset removes just the selected enabled flag. Review or undo the base change before opening a pull request.

The experimental `mergecraft friend --hosted` runs a second, separate mode for a host: my-ci's
dashboard embeds the same editor page in a sandboxed frame, proxies its static
files and forwards a small set of stateless compute calls to this process over a
Unix socket. The process is given documents and returns documents. It holds no
repository, no GitHub token, no model key and nothing between requests; my-ci
owns identity, the repository, the stored settings, every credential and every
write. It is not a second way to run the laptop editor.

| Option | Meaning |
|--------|---------|
| `--hosted` | Serve the compute API on a Unix socket instead of the loopback editor. Requires `--socket`, `--token-file` and `--frame-ancestor`; refuses `--port`, `--cwd`, `--repos-dir` and `--library-dir`; opens no browser and resolves no workspace. |
| `--socket PATH` | The Unix socket to serve. Its parent directory must exist and be writable; an existing socket there is replaced and any other file is refused. The socket's mode is `0660`. |
| `--token-file PATH` | Where the process writes a fresh 256-bit token before it listens, with mode `0640`, replacing any previous content. The host's proxy reads it from there. |
| `--frame-ancestor ORIGIN` | Exactly one `https://host[:port]` or `http://host[:port]` origin allowed to frame the page. A value with a path, a wildcard or more than one origin is refused. |
| `--print-contract` | With `--hosted` and nothing else, print the editor contract number and exit `0`. |

This release speaks editor contract `2`. A host that speaks another number must
not use the process, and the experimental `mergecraft friend --hosted --print-contract` prints
`2` so a build can check it. Contract 2 adds the reviewer shape described under
[What the page shows](#the-page-inside-the-frame), the `preview` and `try`
messages, and the `catalog` and `plan` compute routes. A host still pinned to
contract 1 shows the mismatch notice instead of a half-working editor.

The hosted routes are stateless: `GET /api/hosted/meta` and the `POST` routes
`check`, `edit`, `view`, `route`, `catalog`, `plan`, `stages/schema`,
`stages/render` and `stages/parse`. `check` and `edit` parse and write the
configuration text with the same functions the CLI uses; `view` draws the
pipeline my-ci computed and labels each agent and key with where it came from;
`route` splits a list of edits by owner; `catalog` answers the laptop catalog
plus the model list with its free-tier fact and the starter templates as my-ci
pipelines; `plan` answers the dispatch levels and the first model per agent,
read from the effective config alone. Every call is bounded (1 MiB of request,
512 KiB of config text, 5 seconds of work) and works in a temporary directory
the process creates for that request.

What the hosted process never does:

- serve anything but the socket named by `--socket`: there is no TCP listener;
- start a subprocess, open an outbound connection, or read a credential from
  the environment;
- read or write a repository, or keep a file between requests;
- hold the host's token anywhere but the file it wrote and its own memory;
- accept a request under `/api/` without the bearer token, or a request that is
  not JSON.

The recorded compute answers both repositories test against live in
`tests/friend/hosted/contract/`: `contract.json` names the number, `compute/`
holds one request/answer pair per case, and `my-ci/` holds my-ci's own recorded
documents, copied byte for byte from the `my-ci` repository
(`tests/fixtures/editor-contract/my-ci/`, commit `5efdde2`). The contract 2
documents under `my-ci/` (`load-v2.json`, `pipeline-v2.json`,
`effective-v2.json` and `preview.json`) are written from the two
specifications' contract tables, and `my-ci/SOURCE.md` says so: my-ci's own
contract 2 answers replace them, byte for byte, once its contract 2 has
shipped. Regenerate the compute answers with `make hosted-contract`; the test
fails when the files and the running API disagree byte for byte.

### The page inside the frame

`GET /hosted.html` is a second entry page beside the laptop editor's
`index.html`. It runs only inside the host's frame: it posts a fixed message set
to its parent window, at the one origin `--frame-ancestor` names, and it never
makes a network request of its own. The full set is in the design spec §5.2;
this page uses `ready`, `load`, `compute` (for `check`, `edit`, `view`, `route`,
`catalog`, `plan` and the stage routes), `effective`, `preview`, `try`,
`save-my-ci`, `save-base`, `set-key`, `open` and `dirty`, and listens for
`theme`, `reload` and `closing`. Every reply is checked by shape before use and
drawn as text; anything from another window, another origin or the wrong shape
changes nothing. A request with no reply in 20 seconds fails; the two saves,
`set-key` and `try` wait on a person in the host and do not time out.

The inspector sits beside the graph when there is room. At 760 CSS pixels
or less in the workspace, selecting a card opens an inspector sheet. Use
**Back to graph** or **Escape** to return focus to that card. Closing the
sheet keeps the draft, including input that still needs correction.

What the page shows:

- the pipeline my-ci will run, drawn from the host's `view` answer, with each
  stage and agent labelled **base config**, **my-ci** or **fixed by my-ci**, the
  key a slot uses (`key stored`, `key missing: NAME`), and a slot my-ci cannot
  run with an API key marked as such;
- the my-ci panel: my-ci's reviewers, each with the models in its chain
  (label, model and credential name) and, for every reviewer, what it runs
  after, its lens, its timeout of 60–900 seconds (empty for the default) and
  whether it is required. Two reviewers that run after the same one, or after
  nothing, run in parallel; "required" has an effect because my-ci marks
  reviewers when any is not required. my-ci's review settings are drawn from
  the stage schema and validated by `stage-parse`, the skip globs come with the
  sentence that a skipped-only change counts as a pass for "CI waits for a
  passing review", and the settings my-ci fixes are listed with the reason each
  one is locked;
- a catalog of models, lenses and starter templates, once the host answers
  `compute catalog`: a model is picked from the list (a free-text model stays
  possible), a lens agent can be added, and a template becomes a my-ci pipeline.
  Applying a template asks for a credential name for each slot, offers the
  names my-ci already stores, and enables **Apply** only when every slot has a
  name; a name that is not stored comes with a **Set key** button. Applying
  replaces the my-ci pipeline and nothing else;
- a graph with wrapping cards. Select a card with Enter or a click. Double-click
  or press F2 for a larger editor. Right-click, press Shift+F10 or tap **⋯**
  for card actions. **Escape** closes the menu or expanded editor and
  returns focus to the card. Use **Find** for a card or model. Drag an agent vertically or
  use Alt+Up/Down to adjust spacing in its column. **Auto-layout** clears
  spacing. Moving a card never changes execution order. To make B run after
  A, drag B’s arrow to A or use B’s **Runs after** control. For my-ci reviewers
  the target must come earlier in the roster. **Duplicate after** inserts a
  dependent reviewer with the same model and credential names. **Insert
  reviewer** uses new settings. Either insertion takes one Undo.
  **Fit** measures the space below the toolbar. On smaller screens the cards
  show compact titles and warning counts. Select **100%** for all model and
  credential details, then scroll the canvas or use **Reveal selection**.
  **Expand graph** asks my-ci for more space. **Escape** restores the previous
  view and returns focus to the expand button.
  Press **Ctrl+K** or **Cmd+K** to ask my-ci to search repositories.
  While a field has focus or you are composing text, the editor leaves
  these shortcuts and **Escape** to the field. You can still click
  **Search repositories** or **Exit expanded graph**. If the
  browser intercepts the shortcut or an older host declines the request, use
  the repository search outside the editor. Expansion still works inside the
  frame. These actions leave the draft and run order unchanged;
- a preview of a chosen open pull request. **Blocked** explains what to fix
  first, including missing keys. **Skipped** gives my-ci's reason. In either
  case the configured order is for reference only. **Planned** describes
  the draft order, **Conditional** depends on matching changes and **Unknown**
  means the preview lacks information. A separate verifier appears once
  after the reviewers. Backups follow the matching effective model chain.
  Changing a draft or pull request clears the old preview. No preview calls
  a model or queues a review. Cost and usage estimates are unavailable
  because the preview lacks token counts and model pricing. my-ci
  stores no list of changed paths, so path decisions stay pending until the
  run sees the diff. **Run the
  saved pipeline on this pull request** asks the host to start the review and
  links the run it names; it is disabled with "save first: my-ci runs the saved
  pipeline" while the draft has unsaved changes. A blocked or skipped
  review cannot be retried from the preview. The page never starts a review
  itself;
- the free-tier warning on the review-and-save page when a first-level
  reviewer's first slot is a model the catalog marks free tier: the diff, the
  source the reviewer reads and CI excerpts go to that provider's free endpoint
  first, for private repositories too. The fact comes from the catalog and
  nothing else, so a model the catalog does not list shows no warning;
- every other stage's form, with a field my-ci fixes disabled and showing its
  reason; an edit reaches its owner without a choice: my-ci's own items change
  the draft and are checked by `effective`, base-config items go through
  `compute edit`;
- the **Review and save** page: the changes saved in my-ci and, separately, the
  changes handed to the host as a pull request. Choose **Back to editor** above
  the summary to return to the selected card without saving. The draft, Undo
  history and unresolved settings stay in the editor. **Review unresolved my-ci
  settings** takes you straight to the field that needs correction.
  Browser Back and Forward move between these views in the same session.
  If you opened the summary directly, use **Back to editor**. Reloading or
  leaving the repository can discard the draft. Follow the host’s warning
  and cancel the exit to keep editing.
  Reset either group separately
  and use Undo on the pipeline page to restore it. The my-ci group takes effect at
  the next run or retry (queued runs keep their settings); the base group takes
  effect after the pull request merges, because my-ci reads the base branch.
  The page draws its own YAML diff and never sends it; a group with no change is
  absent; a refused route entry, an error in the base config or a
  base text that cannot be reproduced blocks the group with the reason;
- the missing keys, each with a **Set key** button that names the credential;
  the host collects the value in its own dialog. The page never holds, sees or
  transports a key value.

What it hides: the Repositories and Library pages, the dry-run page's "run a
real review" control, the commit and library save targets, and terminal sign-in
text. A repository my-ci does not run is drawn read-only: no save button, no
**Set key** and no **Run the saved pipeline** anywhere, with the reason shown;
editing and the preview stay. A host that answers `preview` or `try` with
`unknown-type` hides that control for the rest of the session, and a host
without `compute catalog` keeps the free-text model field, with no lens-agent
or template entry and no free-tier warning.

The theme class comes from the `ready` reply and `theme` events; `hosted.css`
re-declares the `app.css` tokens under `theme-light` and `theme-dark`, so a
host that sets neither follows the operating system. `app.css`, `index.html`,
`routes.js` and `extensions.js` are unchanged by hosted mode.

The hosted security model is in
[THREAT-MODEL.md](THREAT-MODEL.md#hosted-editor-experimental-mergecraft-friend---hosted).

## What the page shows

The page draws the whole run as a graph:

- the run's stages in order, each with a one-line summary; selecting an
  editable stage opens its settings (see [Editing stage settings](#editing-stage-settings));
- a dashed "Agent roster" region holding one card per agent, in columns by
  dispatch level, with the verifier after the last level; each card shows the
  agent's name, role, lens if present, and its models in order. **Primary**
  runs first, followed by **Backup 1**, **Backup 2** and so on if needed.
  Open **Model identifiers** in the inspector to copy the slot and model ID.
  Reviewers and verifiers supplied implicitly are marked **implicit**;
- verdict and publish on a bottom row;
- the issues the server found, with severity, affected setting and message.
  Open **Diagnostic details** to copy the original code and document path;
- whether the configuration file has comments, and a button that reloads the
  page.

On **Review and save**, **Changes to my-ci** identifies the settings revision.
**Base configuration pull request** shows the base commit and YAML diff.
These headings describe proposed changes. Check the acknowledgement for each
destination after confirming a save. If a save fails, review the error and
retry only the remaining changes.

Selecting a card with the pointer or with Tab and Enter opens its inspector on
the right: the stages' summary, or an agent's role, "Runs after", lens, timeout,
required flag and model chain. The graph is drawn from the layout the server
computes, so the same document always produces the same drawing; the Fit and
100% buttons scale the view.

## Editing the roster

In the hosted graph, open **⋯** to configure, rename, duplicate, insert or
remove a reviewer. Unavailable actions explain the restriction. Renaming a
my-ci reviewer changes its label and keeps its dependency ID. Removing the
last my-ci reviewer restores the base roster. **Reset position** clears only
the selected card’s manual spacing.

In the hosted graph, **A → B** means **B runs after A**. Hover over a card
or focus it to trace upstream paths (dashed) and downstream paths (solid).
Drag B’s arrow handle onto A or choose A under **Runs after** on B. A
my-ci reviewer can only wait for an earlier reviewer. If a link would make
a cycle, the editor explains the refusal and keeps the previous draft.

Tap the line or open **Dependencies** with the keyboard. Choose **Inspect**
to open B, **Redirect** to choose a different predecessor, or **Disconnect**
to clear the dependency. **Insert between** copies A into a new my-ci
reviewer and makes B wait for the copy. One **Undo** restores the original
connection. Stage flow is fixed.

The editor applies the same roster rules as the command line, and every edit is
posted to the server as one operation that it checks before answering. A
refused edit shows the command's own message next to the inspector and changes
nothing. Nothing is written until you save.

| Control | What it does | The command it follows |
|---------|--------------|------------------------|
| **+ Reviewer** | Adds a reviewer named `reviewer2`, `reviewer3`, … with the first free name. | `agent create` |
| **+ Lens** | Adds a reviewer bound to one of the bundled lenses, named after the lens id. | `agent create --role reviewer` with a `lens:` key |
| Select a card, then edit the inspector | Rename the agent, choose what it runs after, set a lens, a timeout of 1–900 seconds, or whether it is required. | `agent set-after`, or the entry's own keys |
| Model chain (**Move up**, **Move down**, **Remove**, **+ Add fallback model**) | Reorders, removes or appends a model in the chain. Slots stay dense: `p0`, `p1`, … | `agent assign-model`, `agent add-model`, `agent remove-model` |
| Drag a card's handle onto another card | Makes the first agent run after the second. The same change is always in the inspector's "Runs after" select. | `agent set-after` |
| **Delete agent** | Removes an explicit binding and rewires any agent that ran after it. Disabled, with the reason shown, for an implicit binding or the last binding of a required role. | `agent delete` |
| **Undo** / **Redo** | Moves through this page's edit history (up to 100 documents). | — |

Models must already be registered on a provider in the configuration; registering
a new provider or model from the page is not part of this release. A model whose
provider has no credential step in `.github/workflows/mergecraft.yml` is shown as
a warning, not refused here: this release does not wire the workflow when it
saves, so run `mergecraft workflow sync --apply` (or add the provider with
`mergecraft workflow provider add`) before CI can authenticate that model.

The inspector also shows the YAML diff of the edit against the file on disk as
you work, and warns when a save would remove comment lines. **Review and save**
goes to the save page, which shows the diff, the remaining issues and the places
the document can go (see [Saving](#saving)). A page with unsaved changes asks
before closing the tab.

## Repositories

With `gh` installed and signed in, **Repositories** lists the account's
repositories, most recently pushed first, fifty at a time. Each row shows the
repository and its visibility and default branch, whether it carries
mergeCraft's configuration and workflow, the pipeline shape, whether GitHub
Actions runs it, and whether a local clone is known. The status of a row is read
when the row is drawn and kept for a minute.

The action depends on what the repository already has:

- **Edit pipeline** opens the repository and goes to the pipeline page.
- **Add reviewer** opens it, fills the document from `mergecraft init`'s config
  template and holds `init`'s workflow text in the page, then goes to the
  pipeline page. Nothing is written until a save; a pull request or a commit
  carries both pipeline files, while the notes file and `.gitignore` lines that
  `mergecraft init` writes locally are added only by a save to a local clone.
- Archived repositories and repositories the account cannot push to show no
  action, with the reason.

Opening a repository does not clone it. The server reads the default branch's
head commit and the two pipeline files at that commit into a temporary
directory it owns, and removes that directory when the editor stops. A file over
1 MiB is refused. The same repository opened twice returns the same workspace,
refreshed from GitHub when the page holds no unsaved change.

`--repos-dir` tells the editor where your clones live: it scans each directory
once at start, reads every child's stored `origin` URL, and skips symlinked
children. `--cwd` is scanned too.

Without `gh`, the page shows the local checkouts it can edit and the sentence
that says how to connect: **Run `gh auth login` to list and edit your GitHub
repositories.** Everything else on the page keeps working.

## Saving

In the hosted editor, **Review and save** compares the current settings,
reviewers in order (including each slot’s credential name) and resulting
base YAML with the loaded version. For example, turn on an inherited
analyzer and choose **Reset**. If the YAML matches again and nothing else
changed, the host clears the unsaved warning. **Undo** restores the override
and **Redo** returns to the inherited setting.

Base edits stay with the base file even if a managed reviewer temporarily
hides a base reviewer with the same name. Correcting a rejected rename
supersedes the previous attempt. Removing a reviewer or replacing the roster
discards rejected input for the removed slots.

A pending or rejected edit keeps the warning active. Check **Issues** and
correct the value in its field. For example, entering 3060 for a timeout
limited to 3000 leaves the last accepted timeout in the draft. To discard
one group, reset it in **Review and save**. If the editor cannot reproduce
the YAML, it blocks both saves. Review the remaining edits before using
**Reload**, which discards the local draft. Retry uses the saved configuration
and stays unavailable while changes or unresolved edits remain.

**Review and save** shows the two files' diffs, the issues and the places the
document can go. Nothing is written until the primary button is pressed, and a
document with an error cannot be saved. A save checks an agent's timeout, lens
and required flag by the rules of an edit, so a timeout outside 1–900 seconds is
an error whichever way it reached the document. A configuration that cannot be
parsed is never overwritten: the message names the file and the position.

| Target | What it writes | When it is offered |
|--------|----------------|--------------------|
| **Open pull request** | One commit on a new branch `mergecraft/friend-<hash of the change>`, then a pull request titled `chore(mergecraft): update review pipeline` | `gh` is signed in, the repository is not archived, and the account has push access |
| **Commit to the default branch** | The same single commit, then a non-forced update of the default branch | The same, and the branch has no rule that requires a pull request. When the branch rules cannot be read the target is offered with the note "may be refused by branch rules" |
| **Write to local clone** | `.mergecraft/config.yaml` and the workflow in the clone's working tree. No commit and no push | A clone of the repository is known, or the workspace is the local checkout itself |
| **Save to the library** | The pipeline's roster keys under a name in the library on this machine | Always. A name that already exists is refused with `409` unless you confirm that it may be replaced |

### Drafts and changes on disk

The editor keeps a draft in memory in this tab. If you return to the pipeline
after a file changed, **Recover draft** restores your edits for review.
**Reload from disk** discards them. Closing the tab loses its draft.

The editor only writes the version it read. Local saves check both the
configuration and workflow, including whether either file was missing.
A second tab, an external edit or a deletion makes a stale save fail with
`409`. The disk version wins. **Reload** discards the draft and **Keep my
version open** keeps it for comparison. To replace the disk version, select
**Review latest files**, check the updated diff and choose **Use my draft**.
Press **Write to local clone** to save. If either file changed again, the
editor refuses the save again. Library replacements also require the version
read for that name. Wait until a running review or dry-run finishes before
saving. An attempted save during a run returns `409`.

Before a GitHub save the editor reads the default branch again. A change to
either file since opening the repository prevents the save and offers
**Reload from GitHub**. A local clone that differs from the files fetched
from GitHub also returns `409` and names the file.

The pipeline routes — read, check, edit, preview and save — and every save
target write both files through one confined writer, and read them the same
way. A symbolic link on either file's path is refused — a linked `.mergecraft`
or `.github` directory, a linked `config.yaml` or `mergecraft.yml`, and a link
that points back inside the repository — with `409` and the workspace-relative
path; the refusal carries no byte of the link target and writes nothing, inside
or outside the workspace. Missing `.mergecraft`, `.github` and
`.github/workflows` directories are created for a save and removed again when it
fails. Both files are written together or not at all: when the second write
fails, the first is put back as it was, every temporary file and every directory
the attempt created is removed, and the overlay the page holds is left as it was.
The answer is a structured `500` that says both files are unchanged; if putting
the first file back failed too, the answer says so instead. A clone save whose
workspace copy could not follow, or a GitHub save whose local copy could not be
refreshed, answers a structured `500` that says which of the two already
happened, and the page asks you to reload.

## Credentials

In a hosted model slot, **Search providers** filters the provider list.
Choose **All providers** to clear that restriction. **Find provider or model**
filters model IDs separately. Filtering leaves the selected slot and its
credential name intact, even when the current model is missing from the
catalog. A catalog free-tier flag gives no guarantee of price or capacity.

Choose **Other provider** or **Other model** to open the **Registration guide**.
Review the provider label, harness and case-sensitive model ID before making
a change. Opening the guide does not change the chain.

For a new OpenAI-compatible provider, enter its public base URL without
tokens or credentials. Copy the commands into a trusted local checkout.
For example, from the repository root run

```sh
mergecraft provider add --label studio --harness opencode --url https://models.example/v1
mergecraft model add Mixed-2 --provider studio  # Experimental
```

Skip the first command for an existing provider. Review the changes to
`.mergecraft/config.yaml` in a pull request. Keep `.env` local. The editor
never runs these commands. After merge, choose **Refresh catalog** and
select the registered ID. If the repository revision has changed, preserve
your edits and reopen the repository to load the new base. Refresh leaves
the current slot untouched.

When the catalog is unavailable, including in the laptop my-ci editor, enter
a full registered ID in **Other model**. The server checks the base configuration
before applying the change. With a catalog, choose a listed model or register
it first. A rejected credential name stays local and blocks saving until you
correct it or remove the affected reviewer.

For a supported my-ci provider, you can also enter a full ID such as
`openai/Custom-V1` for validation with the draft. Enter a credential **name**
only. Use `API_KEY` or a name such as `UI_AUDIT_API_KEY` ending in `_API_KEY`.
Start with an uppercase letter and use only uppercase letters, digits and
underscores, up to 101 characters. Correct an invalid name beside the
field. A valid name can still show **key missing**. Only **Set key** opens
the host's credential dialog. Cancelling leaves the slot unchanged.

Every model the roster names carries a credential state on the graph card and in
the inspector:

| State | What it means |
|-------|---------------|
| **credential wired** | The workflow passes a secret for the provider, and the repository either has that secret or could not be asked |
| **needs key: `<provider>`** | The workflow does not wire the provider, or the repository is missing its secret |
| **not checked** | The workspace has no workflow file, so there is nothing to compare |

The state comes from three sources: the workflow wiring (`mergecraft` review
steps' `env:`), the repository Actions secrets read with `gh secret list`, and
the `.env` beside a local workspace. The repository answer is cached for thirty
seconds and is read again after a key is written. A local `.env` is read from the
file only; the editor never consults the process environment.

**Review and save** lists each provider's secret as **Secret set**, **Missing on
GitHub** or **Not checked**. For a provider that signs in with an API key, a
password field appears, together with a choice to store the key in the repository
Actions secrets, the local `.env`, or both. The value is read once when the
primary button is pressed, the field is cleared before the request leaves the
page, and the server hands the value to `gh secret set` (on standard input) or to
the same `.env` writer the CLI uses. It is never stored by the editor, shown in a
response, written to a log line or placed in the page URL. The button reads **Set
secret and `<target>`** while a key is present; a failed secret write leaves the
document unsaved and names the secret that failed.

Ticking **Wire the workflow** runs the same wiring `mergecraft workflow sync
--apply` uses, on the previewed copy: the added `env:` line references the same
secret name the status row reports. The save writes exactly what the preview
showed. A workspace with no workflow file answers `409` and offers no wiring. A
provider the configuration does not register comes back as an issue with the
CLI's message, and nothing is written.

Providers that sign in through a browser, a device code or a cloud chain are not
handled in the page. Their row shows the exact terminal command, with a copy
button: `mergecraft provider auth <provider> --scope github` (or `--scope both`
in a local checkout).

## Library and templates

In the hosted editor, **Set up your first reviewer** appears only after
the current configuration loads with review enabled and no reviewer.
Inherited and locked reviewers count. A missing key blocks an existing
reviewer. A verifier checks findings and cannot take the reviewer’s place.
Removing the last managed reviewer brings back the base roster. Wait for
that check before deciding whether to add another reviewer. Adding one
leaves the review switch unchanged.

**Templates** compares the current reviewers and verifiers with the proposed
my-ci roster. Check which reviewers start in parallel, which wait, and the
credential name for each model. **Apply template** replaces the managed
roster in one undoable step. Managed reviewers take precedence over base
reviewers. The base file and verifier stay unchanged.

**Add lens** edits the base draft. Choose an editable base reviewer under
**Runs after**, or leave it at **nothing** to run in parallel. Selecting an
inherited reviewer records its binding in the draft. A managed or locked
reviewer cannot serve as a base dependency. Scheduling does not copy a
model. Check the lens inspector for its assigned or inherited chain. If the
chain is empty, choose a registered **Primary model** and add it before
saving. Use **Undo** to remove a newly added lens.

The **Library** page keeps pipelines you want to reuse. Each pipeline is one
YAML file in the library directory (`--library-dir`, by default
`~/.config/mergecraft/pipelines`); the directory is created `0700` on the first
save and each file is written atomically with mode `0600`. Names match
`^[a-z0-9][a-z0-9-]{0,62}$`, and a name that would leave the directory is
refused.

A library entry carries a roster and nothing else: the agents, the model list
and fallbacks, `allowFallback`, `modelPin`, `review.rosterRequired`, and the
`label` and `harness` of each provider. It never carries a credential, a trust
setting, a provider URL, an `envIndex` or a path. A file edited by hand to
contain anything else is refused when it is read, with the extra keys named. The
list still shows an entry that cannot be read, with the reason, and offers only
**Delete** for it.

Four templates start a pipeline:

| Template | Roster |
|----------|--------|
| Single reviewer | `reviewer` with one model, `verifier` |
| Primary and backup model | `reviewer` with a two-model chain, `verifier` |
| Two reviewers in parallel | `reviewer` and `reviewer2` at the same level, `verifier` |
| Reviewer and security lens | `reviewer`, then a `security` lens agent after it, `verifier` |

A template's model slugs come from the workspace's first registered provider
(the catalog's preferred model), or from the model `mergecraft init` scaffolds
when no provider is registered. When no second model is available, the backup
entry is dropped and the page says so.

**Apply template** on the pipeline page lists the templates and the saved
pipelines. Applying replaces only the roster keys of the open document and
leaves every other key alone; a provider the document already has keeps its
`envIndex` and its other fields, so the secret names CI reads do not move. A
provider the pipeline names but the repository does not register is reported
with the `mergecraft provider add --label <label>` command to run, and no row is
added. Applying is one history step, so **Undo** restores the previous roster.

On the Library page, **Use template** applies a template to the chosen
workspace, **Save to library** starts a new saved pipeline from one, **Edit**
opens a saved pipeline in the same graph, **Apply to a repository** applies it to
the chosen workspace, **Duplicate** saves a copy under the next free `-copy`
name, and **Delete** asks for confirmation before removing the file. **New blank
pipeline** creates an empty entry.

## Editing stage settings

Focus or hover over a control for a short hint. Open **About** with Enter,
a click or a tap to compare options without changing the draft. For example,
open **About lens** to read the examples before choosing a lens. Tab into a
long list to scroll it. Escape closes the explanation and returns focus to
its heading. The graph and toolbar group their explanations under **About
graph** and **About actions**.

A lens describes what a specialist reviewer looks for. For example, the
security lens checks authorization, input validation and secret handling.
**Runs after** sets the dependency separately. Choosing a lens does not
choose a predecessor. The catalog supplies an operator description and an
example for each bundled lens. If a catalog lacks guidance, the editor says
so. Reviewer instructions stay on the server.

Selecting the trust, gates, analyzers, verdict or publish card opens that
stage's settings in the inspector. The form is built from the JSON Schema of the
settings the server sends for that stage: the field list, labels, defaults and
bounds all come from the configured settings model, so the page never carries a
copy of them. The event and context cards describe the run and have no editable
fields.

In the hosted **Analyzer library**, search by tool or language and filter
by category, state and source. **Shown** counts matches. **On** counts
enabled settings across the entire catalog. Expand a check to see its
purpose, file patterns, severity mapping, example and suggested fix. For
example, actionlint can flag a workflow dependency on a missing job.

**Auto** depends on changed files and, for some tools, project configuration.
Even an enabled check needs matching files and a suitable runner and trust
level. Turning off the group disables inherited checks. An explicit **On**
or **Off** takes priority. **Reset** removes just that choice so the check
inherits the group switch and catalog default again.

**Preview workflow checks** proposes **On** for available CI analyzers
that match GitHub workflow files (actionlint and zizmor). **Preview catalog
defaults** proposes removing explicit enablement choices. Both previews
cover the full catalog, even while filtering. Check the before and after
states, especially when the group is off. Select **Replace explicit
overrides** to include checks already set to **On** or **Off**. Locked
settings, unknown tools, other options and the group switch stay intact.

Choose **Cancel** to leave the draft alone or **Apply preset** to validate
the entire batch. One **Undo** reverses it. Review the base diff before
opening a pull request. Read-only sessions can inspect the preview. If
validation fails, the draft stays unchanged. Resolve the reported error
and preview again. The editor accepts up to 64 base operations including
earlier draft edits. If the batch exceeds that limit, change individual
checks in smaller groups and review them separately.

A field whose key is not in the configuration shows its schema default as a
placeholder and a **default** tag; leaving it alone keeps the key absent.
Choosing **not set** on a nullable field removes the key, and removes any parent
mapping that the removal leaves empty. Setting a field to its default value
writes the value: it does not unset it.

Values a form cannot draw field by field — a list of mappings, a free-form
mapping, or a value nested too deeply — are edited as YAML text. The server
renders and parses that text, so the browser never parses YAML; a value the
settings reject, or text that is not valid YAML, is shown next to its field with
the server's own message. Every edit is checked and kept in the page's history
like a roster edit, and the YAML diff and save dialog work the same way.

The trust panel carries a fixed note explaining that these settings decide what
an untrusted pull request may do, and names the operator trust policy file
(`docs/trust-policy.md`) in the checkout. On a configuration file that contains
comments, the trust panel is read-only and shows the writer's refusal message:
the config writer cannot rewrite a commented `trust` block without destroying
the comments, so edit that block by hand. Every other stage stays editable on a
commented file.

## Dry-run

The Dry-run page runs the pipeline against the checkout the editor has open and
shows what the command prints. It is the same command a terminal runs:
`mergecraft review --dry-run` for the dry run, or `mergecraft review` for a real
local review. The server starts it as a child process with a fixed argument
list (`review`, `--cwd` the workspace root, the diff choice, and `--dry-run` in
dry-run mode) and passes no trust option and no trust environment variable: the
tier is whatever `mergecraft review` decides on its own. Nothing is posted to
GitHub.

The pipeline being edited is what runs. An unsaved document is written to a
temporary file the server owns and handed to the child through
`MERGECRAFT_CONFIG`; the checkout is not modified. A real review runs only on
the pipeline saved on disk: if the document the page holds differs from the
file, the server answers `409` and starts nothing, and the page says to save
first.

The diff choice is the working tree (the same as a bare `review`), a branch base
(the refs route lists the branches), or patch text pasted into the page. A patch
is written to a temporary file that is removed when the run ends.

Output arrives line by line: stdout as printed, stderr prefixed with `stderr:`.
Every line passes through the log redactor before it is stored or sent, a line
over 8 KiB is truncated, and after 20 000 lines one `output truncated` line is
shown while the child keeps running. Copy copies what is on screen.

One run is active at a time; a second start is refused until the first ends. A
run can be stopped, and it is stopped when its time limit passes (120 s for a
dry run, 1800 s for a review) or when the server shuts down. Stopping ends the
child and the processes in its process group.

A real review asks first: it runs with the keys on the machine, calls the model
provider and may cost money. The confirmation says so, and cancelling starts
nothing.

## Connecting to my-ci

The experimental `mergecraft friend --my-ci URL` connects the laptop editor to one my-ci
installation with an agent token. The address must be `https://`, or `http://`
on `127.0.0.1`, `::1` or `localhost`; it carries no user, password, query,
fragment or path. The token comes from `MERGECRAFT_MY_CI_TOKEN`, or from a
prompt without echo when the variable is unset and the terminal is interactive.
It is held in memory only and removed from the process environment after it is
read, so a review child or `gh` cannot inherit it. It is never printed, logged,
written to a file, sent to another host or placed in the address line. Without
`--my-ci` the variable is not read and the editor is exactly the local one.

Repositories my-ci reviews are marked **runs on my-ci** in the repository list,
with my-ci's first blocker and the action **Edit my-ci pipeline**. Opening one
shows the pipeline my-ci will run: the repository's base config changed by
my-ci's stored reviewers, with my-ci's forced settings locked and their reasons.
The graph is computed from my-ci's own `effective` answer, so the page never
re-implements my-ci's rules. The pipeline and save screens are the hosted ones,
driven over the loopback routes instead of the frame.

Switching between the pipeline and its change summary keeps the current
repository draft in memory. An invalid setting stays beside its explanation.
Choose **Review unresolved my-ci settings** to correct it before saving either
group. Pull request preview and retry are available in the dashboard only.

Changes to a my-ci setting or a my-ci reviewer are saved through my-ci's agent
API with one request and a revision check; a stale revision keeps the draft and
offers a reload. Changes to the base config (a lens, the verifier, a gate, an
analyzer, policy) go to the laptop's existing Review-and-save page: the page
opens the repository as a laptop workspace, checks the draft's document there
and hands it over, and the laptop's pull-request, commit or clone targets apply.
The two groups are independent, and the save page says when each takes effect.

Keys are shown as stored or missing, from the secret names my-ci returns; no
value is ever in an answer. A missing key links to my-ci's own tab, where the
value is entered and stored. A token without `write-config` is discovered only
at the first refused save: that save keeps the draft, the my-ci group becomes
read-only for the rest of the process, and the page shows the reason. The editor
never sends a write to find out a token's scope.

The laptop accepts my-ci's agent contract `1` and contract `2`. Against a my-ci
that speaks contract `1` it draws and saves contract `1` pipelines only:
reviewers run in sequence, without a lens, a timeout or a "required" flag, and a
draft that carries one is refused with the reason rather than written to a my-ci
that cannot store it. Hosted mode is not widened: it accepts exactly the
contract number it answers.

If my-ci speaks another contract, cannot be reached, answers `404` because the
mergeCraft add-on or agent access is off, or refuses the token, the editor works
as it does without a connection, marks nothing, and the Repositories page shows
one notice with the reason and what to do. The connection is remembered for the
life of the process only; the address and the token are not stored between runs.

## Security model

The server binds the literal `127.0.0.1` and refuses any request whose `Host`
header is not `127.0.0.1:<port>` or `localhost:<port>`, which stops DNS
rebinding. Every request under `/api/` carries a bearer token made fresh at
start, compared in constant time, and delivered in the URL fragment so the
browser never sends it to a server in a path or query. A request that carries an
`Origin` header must name the server's own origin, no cross-origin header is
ever sent, and a request with a body must be JSON of at most 1 MiB. JSON nesting
is limited to 64 levels. JSON and YAML integer literals are limited to 512
characters, including signs, prefixes and separators. Their decimal form must
fit the same limit so a saved document can be opened again. Responses
carry `default-src 'self'; frame-ancestors 'none'`, `nosniff` and `no-store`, the
page loads nothing from another origin, and the token is never written to a
file, an environment variable, a log line or the process arguments. The page
takes no filesystem path from the browser: workspaces are named by an id the
server issued and resolved itself, and repository text is drawn with
`textContent`, never as HTML.

With `--my-ci`, a second secret, the my-ci agent token, is read once, held as a
`SecretStr` on the connection and leaves only as the `Authorization` header of a
request to the one origin given at start. It is removed from the process
environment before serving and is in no file, log line, response body, printed
line or child environment; every answer is validated against the contract models
and drawn as text.

## What it never does

- It never listens on an address other than loopback and offers no `--host`.
- It never stores, echoes or logs a credential value.
- It never takes a path from the browser, and it writes no file other than
  `.mergecraft/config.yaml` and `.github/workflows/mergecraft.yml` inside a
  workspace it resolved itself.
- It never rewrites a commented file's `trust` block; that refusal is the config
  writer's own message.
- It never deletes a branch or closes a pull request, never force-updates a
  ref, and never writes to a clone with a git command.

## Tests

The optional extras job exercises the page in headless Chromium against a
temporary checkout and an embedded test host. To run it locally in a
development environment with the friend dependencies installed, use

```bash
uv pip install 'playwright==1.59.0'
python -m playwright install --only-shell chromium
python -m pytest -q -p no:randomly tests/friend/browser/check_editor.py
```

The contract is covered by `tests/friend/test_guard.py` (token, `Host`,
`Origin`, body limits, response headers), `tests/friend/test_session.py`,
`tests/friend/test_document_check.py`, `tests/friend/test_document_view.py`
(the view and its layout), `tests/friend/test_layout.py` (boxes and paths),
`tests/friend/test_catalog.py`, `tests/friend/test_operations.py` (each roster
operation and its CLI equivalence), `tests/friend/test_edit_route.py`, `tests/friend/test_github_client.py`
(the `gh` client), `tests/friend/test_repos_routes.py`, `tests/friend/test_clones.py`,
`tests/friend/test_remote_workspace.py`, `tests/friend/test_scaffold.py`,
`tests/friend/test_targets.py`, `tests/friend/test_save_routes.py`,
`tests/friend/test_pipeline_routes.py` (check, preview, save and staleness),
`tests/friend/test_static_page.py` and `tests/friend/test_js_modules.py` (the
page shell, the store, the graph, the diff classifier, the document path
helpers and the schema-driven forms), `tests/friend/test_runs.py`,
`tests/friend/test_run_routes.py`, `tests/friend/test_run_redaction.py` and
`tests/friend/test_run_lifecycle.py` (the review child, its stream, redaction and
stops), `tests/friend/test_stages.py` and
`tests/friend/test_stage_schema_route.py` (the stage table, its summaries and
the schema route), `tests/friend/test_stage_yaml_routes.py` (YAML render and
parse), `tests/friend/test_pipeline_keys.py`, `tests/friend/test_library_store.py`
(the library directory, its modes and its strict reader), `tests/friend/test_templates.py`
(the four starter templates), `tests/friend/test_apply.py`,
`tests/friend/test_library_routes.py`, `tests/friend/test_library_target.py`,
`tests/friend/test_packaging.py`, `tests/friend/test_startup.py`,
`tests/friend/test_hosted_page.py` (the hosted page's files: no network API of
their own, the import closure, the headers), `tests/friend/hosted/` (the
hosted app, the compute API, the recorded answers and
`test_page_end_to_end.py`, which plays one session against the real app and runs
the page modules under `node`), and `tests/cli/test_friend_cmd.py`.
