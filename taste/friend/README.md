# Taste canvas — mergeCraft friend

A measured spec for the `friend` UI's design language, in the form an agent can
read, copy and build from. It is not a screenshot and not a mockup: it is the
palette, type, states and one signature composition, rebuilt in real HTML/CSS.

**Audience:** anyone changing `src/mergecraft/friend/static/app.css`, or an agent
asked to add a screen to the friend app.

## What is here

| File | What it is |
| --- | --- |
| `index.html` | The canvas: a header of taste rules plus seven pieces (palette, fonts, type scale, signature, states, application, code) |
| `canvas.js` | The runtime that lays the pieces out, from [ibelick/skills](https://github.com/ibelick/skills) (MIT) — do not edit |

Open `index.html` in a browser. `index.html?solo=signature` shows one piece at 1:1.

## Source of truth

`app.css` is normative. This canvas is derived from it, so a change flows
**stylesheet → canvas → review**, never the other way round. The values were read
from the stylesheet, not measured from pixels, because the page has no visual
reference beyond itself.

## Refreshing it

1. Change `app.css`.
2. Open `index.html`, update the `--taste-*` values and any piece the change
   touches. The canvas uses `--taste-ground` where the app uses `--ground`.
3. `python3 scripts/check_design_tokens.py` must pass.
4. `node ../path/to/measure.mjs check taste/friend/index.html` (from
   `extract-taste`) reports structural problems before review.

## The gate

`scripts/check_design_tokens.py` fails when:

- `:root` and the dark media block do not define the same tokens;
- a `var(--token)` without a fallback has no value;
- a canvas token differs from its `app.css` counterpart in the same theme.

It runs as `make design-tokens-check`, part of `make ci-static`.

## Why a gate at all

A stylesheet is a design decision spread over 800 lines. Without a fixed summary,
the next agent adds a colour literal or a radius and nobody notices until the UI
looks like three different apps. The canvas is that summary; the check is the
thing that makes it true.
