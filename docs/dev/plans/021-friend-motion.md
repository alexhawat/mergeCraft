# Plan 021 — Friend UI motion

## Goal

Give the local `mergecraft friend` pipeline editor restrained, purposeful motion:
graph updates, inspector open/close, route changes, streamed dry-run lines, and diff
preview reveal. Respect `prefers-reduced-motion`. No CDN; vendored Motion if needed.

## Approach

| Surface | Mechanism |
| --- | --- |
| Graph nodes/edges enter, move, leave | Motion `animate()` on incremental graph sync (WAAPI mini) |
| Selection ring on nodes | CSS `transition` on border/box-shadow |
| Inspector panel | CSS class `inspector-pane--open` + content fade/slide |
| Hash route pages | CSS `page-enter` / `page-leave` on `#app` children |
| YAML diff lines | CSS staggered `motion-rise` on new diff block |
| Dry-run stream lines | CSS `run-line-enter` per appended line |
| Dialogs | CSS `dialog` + `::backdrop` keyframes |

Motion **15.0.2** dom mini is vendored as `static/vendor/motion.mini.mjs` (~13 KiB
minified ESM). Plain CSS covers selection and chrome where DOM is not morphed.

Durations and easings live in `app.css` as `--motion-*` custom properties; the taste
canvas gains a motion piece and updated header rules.

## Files

- `src/mergecraft/friend/static/vendor/motion.mini.mjs` — vendored bundle
- `src/mergecraft/friend/static/motion.js` — reduced-motion gate, CSS timing reads
- `src/mergecraft/friend/static/graph.js` — incremental `renderGraph` sync
- `src/mergecraft/friend/static/app.css` — tokens + animation classes
- `src/mergecraft/friend/static/app.js`, `widgets.js`, `pages/pipeline.js`, `pages/dryrun.js`
- `taste/friend/index.html` — motion section
- `tests/friend/test_motion_static.py` — vendor served, reduced-motion CSS present

## Verification

```bash
python3 scripts/check_design_tokens.py
pytest tests/friend/test_motion_static.py tests/friend/test_static_page.py tests/friend/test_hosted_page.py -q
pytest tests/friend/test_js_modules.py tests/cli -q -k friend
node --test tests/friend/js/graph.test.js tests/friend/js/motion.test.js
mergecraft friend --no-open --cwd <sample checkout>
```

Browser: before/after screenshots and a short graph transition recording for the PR.

## Out of scope

Review engine, Jev pin, hosted compute routes, npm build step in friend static tree.