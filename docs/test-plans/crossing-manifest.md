# File-preserving split cuts and crossing manifest — test plan

This plan maps the split-review contracts for keeping each changed file or hunk
with one owner and enumerating deterministic crossing checks between parts. Tests
use synthetic diffs, synthetic git repositories and recorded strings only; no live
provider, credential or network call is made.

## Coverage matrix

| Contract | Tests | Invocation path | Observable asserted |
| --- | --- | --- | --- |
| A small file straddling a balanced cut stays whole; ordering is deterministic | `tests/ci/test_split_review.py::test_a_fitting_small_file_straddling_a_balanced_cut_stays_whole` | `split_review.plan_parts` | Exact file-to-part ownership, no boundary inside the section, repeated call equality |
| An oversized multi-hunk file splits only at hunk boundaries | `tests/ci/test_split_review.py::test_an_oversized_multi_hunk_file_is_split_only_between_hunks` | `split_review.plan_parts` | Every hunk has exactly one owner; part start is a hunk header; ordered owners |
| Deletion-only and mixed hunks stay whole and retain coverage rows | `tests/ci/test_split_review.py::test_deletion_only_and_mixed_hunks_stay_whole_and_keep_their_rows` | `split_review.plan_parts` | Each hunk owned once; deletion rows preserved |
| A single hunk larger than the balanced cap stays indivisible | `tests/ci/test_split_review.py::test_a_single_hunk_larger_than_the_part_cap_stays_whole` | `split_review.plan_parts` | One owner for the whole hunk; deterministic part count |
| A hunk larger than configured limits reports no safe plan | `tests/ci/test_split_review.py::test_a_hunk_larger_than_configured_limits_reports_no_safe_plan` | `split_review.build_shadow_plan` with synthetic git repo | `status == "no_valid_plan"` with a no-safe-plan hunk reason |
| Coverage union and pairwise disjointness against the filtered diff, including rename and ignored paths | `tests/ci/test_split_review.py::test_plan_coverage_problems_check_union_disjointness_rename_and_ignored_paths` | `split_review.build_plan`, `split_review.plan_coverage_problems` | Empty problems for valid plan; missing rows and overlap detected; ignored path absent |
| Removed removal-containing and single-hunk safety check | `tests/ci/test_split_review.py::test_a_hunk_that_removes_lines_is_never_cut` | `split_review.plan_parts` | No part boundary inside a removal-containing or single-hunk section |
| Deterministic crossing edges: test convention, changed imports, removed settings, workflow and action inputs | `tests/ci/test_split_manifest.py` (first five tests) | `split_manifest.build_manifest` | Stable owner pairs, endpoints, questions for each edge kind |
| Deleted import still produces a crossing edge | `tests/ci/test_split_manifest.py::test_a_deleted_import_still_records_the_crossing_edge` | `split_manifest.build_manifest` | Base-tree import evidence retained |
| Changed public symbol with unchanged consumer is listed | `tests/ci/test_split_manifest.py::test_unchanged_consumer_of_a_changed_public_symbol_is_listed` | `split_manifest.build_manifest` | Symbol, owning part and unchanged consumer path |
| Unsupported files are marked `edges: unknown` without blocking | `tests/ci/test_split_manifest.py::test_unsupported_file_is_marked_edges_unknown_without_blocking` | `split_manifest.build_manifest` | File entry edges unknown; manifest still built |
| Duplicate edges dedupe and input order is stable | `tests/ci/test_split_manifest.py::test_duplicate_edges_are_deduplicated_and_order_is_stable` | `split_manifest.build_manifest` | One edge; equal serialized manifest under reordered inputs |
| Model questions cannot drop required edges | `tests/ci/test_split_manifest.py::test_model_question_to_drop_an_edge_keeps_every_required_edge` | `split_manifest.build_manifest(additional_questions=...)` | Required edges unchanged; additional questions kept separate |
| Shadow plan reports import edges and parsing cost | `tests/ci/test_split_manifest.py::test_shadow_plan_reports_import_edges_and_parsing_cost` | `split_review.build_shadow_plan`, `render_shadow_summary` | Manifest import edges, crossing summary counts and cost; no raw diff text |

## Amendments

- The single-file plan test now expects one part when the only changed file has a
  single hunk: the file-preserving cut keeps an indivisible hunk whole.
- Deletion-only coverage rows use the coverage universe's zero-width new-side range
  (`[0, 0]` for a deleted file and the new-side position for a mixed deletion hunk).
- The removal-hunk control asserts every part starts at a file section start rather
  than allowing an addition-only hunk to be cut; the oversized-hunk fixture commits
  its synthetic file so both pinned SHAs are real.
- Actual CLI plan and shadow-plan commands are exercised against a synthetic git
  repository with 250 unchanged Python modules, a changed binary blob with NUL and
  non-UTF-8 bytes, a Unicode path and changed edges of every kind; a git wrapper
  proves tree reading batches with `git cat-file --batch`, uses NUL-separated
  `ls-tree -z`, and keeps direct `git show` calls to base policy reads only.
- An isolated `python -I split_review.py` staging directory containing only
  `split_review.py` and the plan runs `record`, `check-part` and `verdict` without
  importing the manifest module, keeping the staged job requirements unchanged.
- Gate-review amendments: base-side tree evidence is mapped to its owning part
  through the diff's old-side hunk lines rather than new-side row numbers; renamed
  and copied paths read base content from the pre-image path under the post-image
  key; unchanged-consumer matching covers attribute, `from pkg import core` and
  wildcard import forms and uses the hunk owner for a context definition line;
  hostile deep Python expressions and recursive YAML are marked `edges: unknown`
  instead of crashing planning; blocked qualifying shadow plans still carry the
  manifest and crossing summary; the config-field question names the reader first.
  Regression tests in `tests/ci/test_split_manifest.py` cover each of these.


## Follow-up gate amendments

- Additional regression tests cover workflow input names containing format braces,
  bounded YAML alias expansion marked `edges: unknown`, and unchanged-consumer span
  ownership when a definition header lies outside the diff hunk context.
- Those tests drove the manifest question strings moving to pre-rendered text without
  `str.format`, bounded canonical input-spec serialization, and a single span owner
  resolver for changed public symbols.
- Final gate amendments: malformed explicit YAML tags in changed workflow/action files
  are parsed at an untrusted boundary and marked `edges: unknown` rather than raising;
  the symbol span owner prefers changed body hunks over a context definition header.
