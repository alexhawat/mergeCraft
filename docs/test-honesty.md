# Test honesty lint

Coding agents sometimes make CI green without fixing real failures. mergeCraft
runs mechanical **test honesty** checks on the `tests/` tree (including
`conftest.py` files) to block common shortcuts.

## Ruff (tests only)

`make lint-test-honesty` runs Ruff on `tests/` with **S110** (`try` / `except` /
`pass`). **SIM105 is not enabled** — its autofix replaces `pass` with
`contextlib.suppress`, which would satisfy Ruff while keeping the same silent
swallow. The AST checker flags both `except: pass` and `contextlib.suppress`.

Checker fixtures under `tests/scripts/fixtures/test_honesty/` are excluded from
the Ruff pass (and from repo-wide AST walks) but can be scanned when passed
explicitly to unit tests.

## AST checker

`scripts/lint_test_honesty.py` flags:

| Rule | What it catches | Fix |
|------|-----------------|-----|
| `ineffective_check` | Trivial assertions, guards that can skip checks, swallowed assertions, or a test with no check | Assert the specific outcome. Mark intentional no-raise tests with `# honesty: no-raise` |
| `unchecked_collection` | An all-items check on a call, attribute or filtered iteration | Materialize the exact items and check that they exist before testing them |
| `sleep_constant` | `time.sleep(<literal>)` / `asyncio.sleep(<literal>)` in tests or fixtures | Await the event or poll the real signal instead of sleeping |
| `flake_marker` | `@pytest.mark.flaky` | Fix root instability instead of rerunning |
| `rerun_config` | `reruns=`, `pytest_rerunfailures` | Same as flaky markers |
| `timeout_inflated` | `@pytest.mark.timeout(N)` with `N > 180` or `N == 0` (disables budget) | Keep the default 180s budget or speed up the test |
| `except_swallow` | `except ...: pass` or `contextlib.suppress` in tests | Assert expected failures or re-raise |
| `conditional_assert` | `assert` only under `if` / loops / `try`, conditional expressions (`a if b else c`), or `not ... or ...` guards (not `with`, and not `for` over a non-empty literal) | Assert unconditionally, use an equivalence assertion, or use `pytest.raises` |
| `half_run_assert` | An `or` with an operand that is negated or tests for absence (`not x`, `x is None`, `x is not y`, `x != y`, `x not in y`), in either order; `not (a and b)`; a conditional expression inside a longer condition | Assert the case the test sets up, or split the test into one case per operand |
| `early_return` | A `return` in a test function that can skip a later assert | One test per case |
| `unreachable_assert` | An assert after a `raise` in the same block | Move it out of the block |
| `uncalled_assert` | An assert in a nested function that the test never names | Call the helper, or delete it |
| `empty_collection_assert` | `assert all(...)` or `assert not any(...)` over a name that no earlier assert showed non-empty | Assert first that the collection holds items |
| `fail_only_check` | `pytest.fail()` under an `if` as the only check of a test | Assert the condition |
| `broad_raises` | `pytest.raises(Exception)`, `pytest.raises(BaseException)`, or a tuple holding either, with or without `match` | Name the exception the code under test raises; never baselinable |
| `self_mock` (warning) | `patch("mergecraft.<module-under-test>...")` from matching `test_<mod>.py` | Patch collaborators, not the unit under test |

`sleep_constant` ignores `sleep(0)` / `sleep(0.0)` (common `asyncio` yield).

`conditional_assert` ignores `for` over a non-empty tuple, list or set literal, because the
body always runs. A `break` or `continue` anywhere in that body makes it conditional again.
A `for <item> in <name>` whose immediately preceding statement is `assert <name>` or
`assert len(<name>) ==|>=|> <n>` (integer `n >= 1`) also runs at least once unless its body
contains `break` or `continue`. A guard on another name, a guard after the loop, a `while` loop and an outer `if` branch stay
conditional. A conditional expression asserts only one branch, and a `not ... or ...` guard skips
the assertion when its first clause holds; rewrite either as an unconditional equivalence assertion
(for example `assert (result is True) is expected`) or use `pytest.raises`.

`half_run_assert` looks at what decides the truth of the assert, through `and`, `or`, `not`,
`bool(...)` and `is True`. An `or` of two positive comparisons is accepted, and so is a
conditional expression that only picks the compared value (`assert x == (1 if flag else 2)`),
because both compare in every case. When the outcome follows a test parameter, assert an
equivalence: `assert (name in env) is (name == active)` checks both cases, while
`assert name == active or name not in env` checks one. Never reword a finding into a form the
checker does not know: every operand of the new assert must run.

`empty_collection_assert` takes these as proof that a name holds an item: `assert name`,
`assert len(name) == 2` (also `>=` and `>`), a comparison with a written-out collection,
`assert item in name`, `assert name[0] == ...`, `assert any(...)` over the name, and an
assignment of a written-out collection. The proof must come first and outside a branch.
`assert any(...)` alone is accepted: it fails on an empty collection.

Grandfathered hits live in `scripts/test_honesty_baseline.json`. Each entry is
`path:rule:anchor` where **anchor** is `function:construct#occurrence` (for example
`test_poll:time.sleep(0.5)#1` or `test_foo:assert:assert x > 0#1`). Assert and
suppress keys use the **source text** of the line so anchors match across Python
3.11 / 3.14; they still shift if the assertion text changes. The six rules from
`half_run_assert` to `fail_only_check` use the text of the condition alone. Duplicate constructs
in one function get `#2`, `#3`, … Checker fixtures live
under `tests/scripts/fixtures/` and are excluded from pytest collection.

**New** violations fail `make lint` and pre-commit. A baseline entry that no
longer matches any finding also fails `make lint`: run
`make test-honesty-prune` to drop stale entries.

## Ratchets

Three committed baselines can only shrink. `make lint` runs
`scripts/check_test_ratchets.py`, which compares each committed baseline and the
`# honesty: allow` count against the base (`MERGECRAFT_TEST_TYPE_BASE`, default
`origin/main`): a count cannot grow, no fingerprint or pyright file entry may
be absent from the base's file, and pyright file entries cannot rise. Without a
reachable base the check runs its in-tree checks only and says so.

A new rule of the AST checker may find old tests that break it. The change that adds
the rule names it under `rules` in `scripts/test_honesty_baseline.json` and records those
hits only for IDs explicitly admitted in the ratchet. Renaming a rule grants no allowance. Once the base names the rule, its entries only fall, and a rule cannot leave the list.

- **Test honesty** — `scripts/test_honesty_baseline.json` holds grandfathered
  AST findings. `broad_raises` is never baselined. Prune stale fingerprints with
  `make test-honesty-prune` (the only writer can remove entries; it cannot add).
- **Text-only tests** — `scripts/count_text_only_tests.py` is an AST-only counter
  of tests that only read repository files. A test is text-only when its body, or
  a same-file helper or fixture it calls by name, reads a file (`read_text`,
  `read_bytes`, `open`, `json`/`yaml`/`tomllib` loads of such), none of them
  calls a name imported from `mergecraft`, a module under `scripts/`,
  `subprocess`, `CliRunner.invoke`, `runpy` or `importlib`, and the test takes no
  fixture defined outside the file other than `tmp_path`, `monkeypatch`,
  `capsys`, `request` and the repository-root fixture. The path literals give the
  category: `source-text`, `docs`, `workflow-config` or `other`. `source-text`
  and `other` are ratcheted in `scripts/text_only_tests_baseline.json`; `docs`
  and `workflow-config` are reported only. Run
  `uv run python scripts/count_text_only_tests.py --summary` for all four
  numbers and the total, and `uv run python scripts/count_text_only_tests.py
  --prune` (also part of `make test-honesty-prune`) to drop stale entries. A new
  ratcheted test must be turned into a test through its entry point, or carry
  `# honesty: allow text-only <reason>` on its `def` line.
- **Pyright test errors** — `scripts/pyright_tests_baseline.json` records
  `{total, files: {path: errors}}` from `pyright --outputjson tests`.
  `make pyright-tests-ratchet` fails when a file's count is above its entry, a
  file absent from the baseline has errors, or the total rises. Lower the
  baseline after a cleanup with
  `make pyright-tests-ratchet PYRIGHT_TESTS_RATCHET_ARGS=--prune`; prune never
  raises an entry. The same ratchet gates the static job in both CI tiers
  (`ci.yml` and `ci-test.yml`), with no `continue-on-error` escape hatch.

`make pyright-new-tests` gates every test module added or modified since the
base (the default); `MERGECRAFT_TEST_TYPE_SCOPE=added` narrows it to added
modules only.

## Suppressions

When a pattern is genuinely required, add on the same line or the line above:

```python
time.sleep(0.05)  # honesty: allow subprocess teardown race
```

The reason after `allow` is mandatory. Prefer fixing the test over suppressing: the
number of allow comments cannot grow either, so a new one needs an old one removed.

An assert can have two valid outcomes by contract, for example a field that older records
do not carry. For `half_run_assert` and `empty_collection_assert`, a second marker accepts
that one assert, on its first line or alone on the line above:

```python
assert row.cost is None or row.cost >= 0  # honesty: accept rows before 2.0 carry no cost
```

The reason needs at least 20 characters. The number of accepted asserts is recorded as
`accepted_asserts` in the baseline and only falls. `allow` does not cover these six rules.

`allow text-only` is separate. It is not counted, and it suppresses none of these rules.
S110 sites need a real fix or `# noqa: S110` with justification; the honesty
allow comment does not apply to Ruff. Broad `pytest.raises(Exception)` /
`BaseException` cannot be suppressed or baselined.

## Commands

```bash
make lint-test-honesty
uv run python scripts/lint_test_honesty.py --skip-ruff   # AST only (tests)
uv run pytest tests/scripts/test_lint_test_honesty.py -q
make test-honesty-prune          # drop stale honesty and text-only entries
make pyright-tests-ratchet       # enforce the pyright tests baseline
```

Maintainers only:

```bash
# Drop fingerprints for violations that were actually fixed (never adds entries)
uv run python scripts/lint_test_honesty.py --prune-baseline --skip-ruff
```
