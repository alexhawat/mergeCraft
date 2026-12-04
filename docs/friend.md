# Local pipeline editor (`mergecraft friend`)

`mergecraft friend` starts a small web page on your machine that shows the
review pipeline in the current checkout, reports what is wrong with it, and
saves a corrected configuration through the same writer the CLI uses. It is a
local, single-user tool: it binds `127.0.0.1` and never reaches another host.

## Start and stop

```bash
mergecraft friend
```

The command prints one address and opens it in your browser:

```text
mergecraft friend listening on http://127.0.0.1:<port>/#token=<token>
```

The editor stops when you press Ctrl-C in the terminal that started it. Its
exit codes are `0` on a normal stop, `2` for an unknown option, and `30` when
`--cwd` names a directory that does not exist.

| Option | Meaning |
|--------|---------|
| `--port N` | Loopback port. `0` (the default) asks the operating system for a free one. |
| `--no-open` | Print the address and do not open a browser. |
| `--cwd DIR` | Checkout to open as the local workspace. Defaults to the git root of the current directory. |

There is no `--host` option: the bind address is always the literal loopback
address. Outside a git checkout the page starts with no workspace and says so.

## What the page shows

The page draws the whole run as a graph:

- the run's stages in order, each with a one-line summary;
- a dashed "Agent roster" region holding one card per agent, in columns by
  dispatch level, with the verifier after the last level; each card shows the
  agent's name, role or lens, and its model chain as `p0 <provider/model>`
  lines (a reviewer or verifier the configuration leaves implicit is shown and
  marked implicit);
- verdict and publish on a bottom row;
- the issues the server found, with severity, document path and the underlying
  message, filtered to the selected card;
- whether the configuration file has comments, and a button that reloads the
  page.

Selecting a card with the pointer or with Tab and Enter opens its inspector on
the right: the stages' summary, or an agent's role, "Runs after", lens, timeout,
required flag and model chain. The graph is drawn from the layout the server
computes, so the same document always produces the same drawing; the Fit and
100% buttons scale the view.

## Editing the roster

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
opens a dialog with the diff and any remaining issues; **Save to this checkout**
writes `.mergecraft/config.yaml` through mergeCraft's own config writer. If a
file changed on disk since the page was opened, the save is refused and the
dialog offers to reload or to keep the page's version open. A page with unsaved
changes asks before closing the tab.

## Security model

The server binds the literal `127.0.0.1` and refuses any request whose `Host`
header is not `127.0.0.1:<port>` or `localhost:<port>`, which stops DNS
rebinding. Every request under `/api/` carries a bearer token made fresh at
start, compared in constant time, and delivered in the URL fragment so the
browser never sends it to a server in a path or query. A request that carries an
`Origin` header must name the server's own origin, no cross-origin header is
ever sent, and a request with a body must be JSON of at most 1 MiB. Responses
carry `default-src 'self'; frame-ancestors 'none'`, `nosniff` and `no-store`, the
page loads nothing from another origin, and the token is never written to a
file, an environment variable, a log line or the process arguments. The page
takes no filesystem path from the browser: workspaces are named by an id the
server issued and resolved itself, and repository text is drawn with
`textContent`, never as HTML.

## What it never does

- It never listens on an address other than loopback and offers no `--host`.
- It never stores, echoes or logs a credential value.
- It never takes a path from the browser, and it writes no file other than
  `.mergecraft/config.yaml` inside the workspace.
- It never rewrites a commented file's `trust` block; that refusal is the config
  writer's own message.
- It never touches a remote repository or a save target in this release.

## Tests

The contract is covered by `tests/friend/test_guard.py` (token, `Host`,
`Origin`, body limits, response headers), `tests/friend/test_session.py`,
`tests/friend/test_document_check.py`, `tests/friend/test_document_view.py`
(the view and its layout), `tests/friend/test_layout.py` (boxes and paths),
`tests/friend/test_catalog.py`, `tests/friend/test_operations.py` (each roster
operation and its CLI equivalence), `tests/friend/test_edit_route.py`,
`tests/friend/test_pipeline_routes.py` (check, preview, save and staleness),
`tests/friend/test_static_page.py` and `tests/friend/test_js_modules.py` (the
page shell, the store, the graph and the diff classifier),
`tests/friend/test_packaging.py`, `tests/friend/test_startup.py`, and
`tests/cli/test_friend_cmd.py`.
