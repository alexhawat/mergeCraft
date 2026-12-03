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

This release is a read-only shell. It shows:

- the run's stages in order, each with a one-line summary;
- the agent roster, grouped by dispatch level, with each agent's model chain as
  `p0 <provider/model>` lines (a reviewer or verifier the configuration leaves
  implicit is shown and marked implicit);
- the issues the server found, with severity, document path and the underlying
  message;
- whether the configuration file has comments, and a button that reloads the
  page.

Editing controls, the graph, the inspector, the diff panel, saved pipelines and
dry-runs arrive in later releases. A save is available through the API: it
writes only the top-level keys that changed, so comments outside those keys stay
byte-for-byte.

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
`tests/friend/test_document_check.py`, `tests/friend/test_document_view.py`,
`tests/friend/test_pipeline_routes.py` (check, preview, save and staleness),
`tests/friend/test_static_page.py` and `tests/friend/test_js_modules.py` (the
page shell and the token helper), `tests/friend/test_packaging.py`,
`tests/friend/test_startup.py`, and `tests/cli/test_friend_cmd.py`.
