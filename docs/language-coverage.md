# Language coverage for fixtures and the eval corpus

**Audience:** contributor

The analyzer catalog spans 33 languages and formats. The eval corpus and the
planted-defect fixtures cover a small subset. This page is the three deliverables of
the language sourcing sweep (#860): a coverage matrix, a sourced list of public pull
requests, and a prioritized work list. It supplies **material**; the mechanisms that
consume it (batch generalisation of the golden manifest, the detection-corpus
campaign) are tracked elsewhere.

The [public fixture manifest](../evals/fixtures/languages/cases.json) supplies
26 reproducible review diffs across 13 languages. Each entry names a public
upstream PR, license, fixed commit, first parent and affected paths. The fixtures
are prepared from those public commits independently of the private repositories.

## Coverage matrix

"Analyzer tools" counts catalog entries that declare the language
(the shipped analyzer manifest catalog is the live source). "Golden corpus case" is a case under
`evals/cases/golden/`. "Planted-defect fixture" counts dedicated example repositories. Their branch
and PR inventory was checked on 2026-11-30. The separate public fixtures
include PHP, Swift and Lua. The final column counts the public PR sourcing table.

| Language | Analyzer tools | Golden corpus case | Planted-defect fixture (private) | Public PRs sourced here |
| --- | --- | --- | --- | --- |
| batch | 1 | no | no | 1 |
| c | 4 | no | yes | 2 |
| cloudformation | 1 | no | no | 1 |
| cpp | 4 | no | yes | 2 |
| css | 1 | no | no | 1 |
| docker | 1 | no | no | 2 |
| ember | 1 | no | no | 1 |
| fortran | 1 | no | no | 1 |
| gherkin | 1 | no | no | 1 |
| go | 6 | yes | yes | 2 |
| html | 1 | no | no | 1 |
| java | 5 | yes | yes | 2 |
| javascript | 10 | yes | yes | 2 |
| kotlin | 1 | no | yes | 2 |
| liquid | 1 | no | no | 1 |
| lua | 1 | no | no | 2 |
| make | 1 | no | no | 1 |
| markdown | 2 | no | no | 1 |
| php | 3 | no | no | 2 |
| powershell | 1 | no | no | 2 |
| prisma | 1 | no | no | 1 |
| python | 14 | yes | yes | 2 |
| rego | 1 | no | no | 1 |
| ruby | 5 | yes | yes | 2 |
| rust | 7 | yes | yes | 2 |
| shell | 1 | no | no | 2 |
| smarty | 1 | no | no | 1 |
| sql | 1 | no | no | 1 |
| swift | 1 | no | no | 2 |
| terraform | 2 | no | no | 1 |
| text | 1 | no | no | 1 |
| typescript | 11 | yes | yes | 2 |
| yaml | 5 | no | no | 1 |

Totals: 7 of 33 languages have a golden corpus case, 10 have a planted-defect fixture
(`c`, `cpp` and `kotlin` have a fixture but no golden case), and 23 have neither. Of
those 23, only `php` (three tools) and `yaml` (five) carry three or more catalog tools.

### Fixture category and difficulty cells

All ten private example repositories have ten fixture branches with a matching
open PR at the branch tip, plus their default branch. All ten carry an upstream
NOTICE. The table lists **missing** categories at each difficulty. Release tags
were checked against the upstream GitHub releases on 2026-11-30.

| Example | Bug tier | Medium | Advanced | Upstream | Vendored tag | Latest release |
| --- | --- | --- | --- | --- | --- | --- |
| c | security, test-gap, api-break | test-gap | api-break | [libuv/libuv](https://github.com/libuv/libuv) | `v1.52.1` | `v1.53.0` |
| cpp | correctness, reliability, security | test-gap | api-break | [nlohmann/json](https://github.com/nlohmann/json) | `v3.12.0` | `v3.12.0` |
| go | security, test-gap, api-break | test-gap | api-break | [spf13/cobra](https://github.com/spf13/cobra) | `v1.10.2` | `v1.10.2` |
| java | correctness, security, test-gap | test-gap | api-break | [google/gson](https://github.com/google/gson) | `gson-parent-2.14.0` | `gson-parent-2.15.0` |
| js | correctness, reliability, test-gap | test-gap | api-break | [expressjs/express](https://github.com/expressjs/express) | `v5.2.1` | `v5.3.0` |
| kotlin | correctness, security, test-gap | test-gap | api-break | [Kotlin/kotlinx-datetime](https://github.com/Kotlin/kotlinx-datetime) | `v0.8.0` | `v0.8.0` |
| py | security, test-gap, api-break | test-gap | api-break | [pallets/click](https://github.com/pallets/click) | `8.5.0` | `8.5.1` |
| ruby | reliability, test-gap, api-break | test-gap | api-break | [ruby/rake](https://github.com/ruby/rake) | `v13.4.2` | `v13.4.2` |
| rust | correctness, security, api-break | test-gap | api-break | [serde-rs/serde](https://github.com/serde-rs/serde) | `v1.0.229` | `v1.0.229` |
| ts | reliability, security, api-break | test-gap | api-break | [colinhacks/zod](https://github.com/colinhacks/zod) | `v4.6.5` | `v4.6.7` |

The public fixture manifest supplies a medium test-gap and an advanced API-break
for each of these languages, plus PHP, Swift and Lua. From an upstream checkout
containing the pinned commit and first parent, run:

```sh
python scripts/materialize_language_fixture.py python-medium-test-gap --checkout /path/to/click > /tmp/test-gap.patch
```

Apply the patch at the manifest's fixed revision in a disposable worktree. The
medium case withdraws the upstream regression test while retaining the fix.
The advanced case reverses production changes while retaining the tests. These
are planted review exercises. The scope and difficulty are fixture metadata.
Human trajectory labels are collected separately.

## Sourced public pull requests

Method: GitHub search for merged pull requests per language (sorted by reactions, then
by a keyword query for languages where the label search returned too little), each
checked against the API on 2026-10-17 for: repository public and not archived, licence
an OSI-permissive SPDX identifier (MIT, Apache-2.0, BSD, ISC, MPL-2.0, Unlicense), pull
request merged, and small (at most six files and 150 changed lines, so it fits a fixture).
The defect class is read from the title and is a triage guess: confirm it against the diff
before vendoring. Vendoring needs the licence text and attribution preserved, and the
fixture must say it is vendored, not an official fork.

| Language | Repository | PR | Licence | Files / lines | Defect class (read from the title) |
| --- | --- | --- | --- | --- | --- |
| c | `arduino/ArduinoCore-renesas` | [#317](https://github.com/arduino/ArduinoCore-renesas/pull/317) | MIT | 2 / 8 | buffer overflow |
| c | `zephyrproject-rtos/zephyr` | [#115767](https://github.com/zephyrproject-rtos/zephyr/pull/115767) | Apache-2.0 | 1 / 52 | buffer overflow (odd lengths) |
| cpp | `godotengine/godot` | [#87297](https://github.com/godotengine/godot/pull/87297) | MIT | 5 / 27 | logic / numeric behaviour |
| cpp | `opencv/opencv_contrib` | [#3480](https://github.com/opencv/opencv_contrib/pull/3480) | Apache-2.0 | 2 / 24 | use of an uninitialised size before it is computed |
| go | `hashicorp/terraform-provider-aws` | [#11463](https://github.com/hashicorp/terraform-provider-aws/pull/11463) | MPL-2.0 | 2 / 29 | spurious diff / state handling |
| go | `helm/helm` | [#12879](https://github.com/helm/helm/pull/12879) | Apache-2.0 | 2 / 50 | logic: null values override |
| java | `jenkinsci/github-branch-source-plugin` | [#864](https://github.com/jenkinsci/github-branch-source-plugin/pull/864) | MIT | 1 / 25 | null handling |
| java | `spring-cloud/spring-cloud-kubernetes` | [#554](https://github.com/spring-cloud/spring-cloud-kubernetes/pull/554) | Apache-2.0 | 4 / 50 | data-type and ordering |
| javascript | `faressoft/terminalizer` | [#97](https://github.com/faressoft/terminalizer/pull/97) | MIT | 2 / 52 | error handling |
| javascript | `wwebjs/whatsapp-web.js` | [#1107](https://github.com/wwebjs/whatsapp-web.js/pull/1107) | Apache-2.0 | 1 / 2 | wrong call / API misuse |
| kotlin | `Kotlin/kotlinx-rpc` | [#445](https://github.com/Kotlin/kotlinx-rpc/pull/445) | Apache-2.0 | 5 / 65 | unchecked null cast (potential NPE) |
| kotlin | `maplibre/maplibre-compose` | [#1650](https://github.com/maplibre/maplibre-compose/pull/1650) | BSD-3-Clause | 2 / 57 | race at startup |
| php | `Aeliot-Tm/todo-registrar` | [#294](https://github.com/Aeliot-Tm/todo-registrar/pull/294) | MIT | 1 / 8 | null dereference |
| php | `symfony/symfony` | [#37327](https://github.com/symfony/symfony/pull/37327) | MIT | 2 / 8 | null handling / API contract |
| python | `fastapi/typer` | [#548](https://github.com/fastapi/typer/pull/548) | MIT | 2 / 50 | type-handling regression on a newer interpreter |
| python | `karpathy/nanochat` | [#186](https://github.com/karpathy/nanochat/pull/186) | MIT | 1 / 8 | state corruption (cache resize) |
| ruby | `puma/puma` | [#1808](https://github.com/puma/puma/pull/1808) | BSD-3-Clause | 4 / 95 | resource cleanup on signal |
| ruby | `zoolutions/sidekiq-unique-jobs` | [#781](https://github.com/zoolutions/sidekiq-unique-jobs/pull/781) | MIT | 2 / 4 | deprecated command |
| rust | `emilk/egui` | [#5640](https://github.com/emilk/egui/pull/5640) | Apache-2.0 | 2 / 23 | layout / sizing logic |
| rust | `emilk/egui` | [#5133](https://github.com/emilk/egui/pull/5133) | Apache-2.0 | 1 / 4 | repeated request loop |
| swift | `Quick/Quick` | [#1129](https://github.com/Quick/Quick/pull/1129) | Apache-2.0 | 2 / 13 | test discovery on a toolchain change |
| swift | `swiftlang/swift-package-manager` | [#7616](https://github.com/swiftlang/swift-package-manager/pull/7616) | Apache-2.0 | 4 / 104 | incremental build correctness |
| typescript | `refined-github/refined-github` | [#4168](https://github.com/refined-github/refined-github/pull/4168) | MIT | 1 / 2 | DOM handling regression |
| typescript | `remix-run/react-router` | [#7462](https://github.com/remix-run/react-router/pull/7462) | MIT | 2 / 58 | path handling with a base |
| lua | `dont-be-evil-company/kulala.nvim` | [#825](https://github.com/dont-be-evil-company/kulala.nvim/pull/825) | MIT | 3 / 137 | encoding (OAuth2 Basic auth) |
| lua | `pwntester/octo.nvim` | [#816](https://github.com/pwntester/octo.nvim/pull/816) | MIT | 1 / 8 | plugin integration |
| shell | `jeffreytse/zsh-vi-mode` | [#180](https://github.com/jeffreytse/zsh-vi-mode/pull/180) | MIT | 1 / 51 | terminal state handling |
| shell | `spaceship-prompt/spaceship-prompt` | [#770](https://github.com/spaceship-prompt/spaceship-prompt/pull/770) | MIT | 3 / 12 | context detection bug |
| terraform | `terraform-ibm-modules/terraform-ibm-landing-zone` | [#701](https://github.com/terraform-ibm-modules/terraform-ibm-landing-zone/pull/701) | Apache-2.0 | 2 / 4 | ACL handling via a module bug |
| powershell | `ChrisTitusTech/winutil` | [#4957](https://github.com/ChrisTitusTech/winutil/pull/4957) | MIT | 4 / 28 | compatibility |
| powershell | `andresharpe/dotbot` | [#57](https://github.com/andresharpe/dotbot/pull/57) | MIT | 3 / 54 | duration accounting |
| docker | `beringar/addon-influxdbv2` | [#1](https://github.com/beringar/addon-influxdbv2/pull/1) | MIT | 3 / 43 | end-of-life base image / broken download |
| docker | `mmalyska/containers` | [#367](https://github.com/mmalyska/containers/pull/367) | Apache-2.0 | 4 / 28 | build failure |
| batch | `microsoft/vcpkg` | [#36115](https://github.com/microsoft/vcpkg/pull/36115) | MIT | 1 / 2 | Fix paths with single quotes in bootstrap. |
| cloudformation | `aws-cloudformation/aws-cloudformation-templates` | [#485](https://github.com/aws-cloudformation/aws-cloudformation-templates/pull/485) | Apache-2.0 | 1 / 32 | Update private-vpc.yaml -- fix "launch configurations deprecated" problem |
| css | `necolas/normalize.css` | [#531](https://github.com/necolas/normalize.css/pull/531) | MIT | 1 / 4 | Use inherit to fix legend color |
| ember | `emberjs/ember.js` | [#21704](https://github.com/emberjs/ember.js/pull/21704) | MIT | 6 / 15 | Fix CI for the router helpers |
| fortran | `fortran-lang/stdlib` | [#1230](https://github.com/fortran-lang/stdlib/pull/1230) | MIT | 3 / 98 | fix: preserve rectangular sparse-to-dense shapes |
| gherkin | `cucumber/gherkin` | [#440](https://github.com/cucumber/gherkin/pull/440) | MIT | 10 / 28 | Fix empty token location |
| html | `twbs/examples` | [#576](https://github.com/twbs/examples/pull/576) | MIT | 1 / 2 | Fix color-modes example by loading the JS script at the right moment |
| liquid | `jekyll/minima` | [#57](https://github.com/jekyll/minima/pull/57) | MIT | 3 / 21 | Use  new `absolute_url` and `relative_url` filters in minima |
| make | `prometheus/prometheus` | [#13386](https://github.com/prometheus/prometheus/pull/13386) | Apache-2.0 | 6 / 55 | Fix binary detection in Makefile |
| markdown | `fastapi/fastapi` | [#14681](https://github.com/fastapi/fastapi/pull/14681) | MIT | 2 / 14 | 📝 Add `await` in `StreamingResponse` code example to allow cancellation |
| prisma | `prisma/prisma-examples` | [#3574](https://github.com/prisma/prisma-examples/pull/3574) | Apache-2.0 | 1 / 45 | fix: update Prisma schema for rest-nextjs-auth example |
| rego | `open-policy-agent/gatekeeper-library` | [#621](https://github.com/open-policy-agent/gatekeeper-library/pull/621) | Apache-2.0 | 19 / 438 | fix: procmount should allow empty values |
| smarty | `s9y/Serendipity` | [#918](https://github.com/s9y/Serendipity/pull/918) | BSD-3-Clause | 4 / 58 | Fix tooltip and language listing in installer |
| sql | `dbt-labs/dbt-utils` | [#974](https://github.com/dbt-labs/dbt-utils/pull/974) | Apache-2.0 | 4 / 14 | Fix: return 0 in `equal_rowcount` when both models have 0 rows |
| text | `dwyl/english-words` | [#190](https://github.com/dwyl/english-words/pull/190) | Unlicense | 3 / 3 | feat: Remove invalid word 'unneccesary' |
| yaml | `alexhawat/mergeCraft` | [#1403](https://github.com/alexhawat/mergeCraft/pull/1403) | MIT | 17 / 360 | fix(ci): one workflow template source; fail review gate when skipped |

The 2026-11-30 additions complete the public-source column for all 33 formats.
Each is a merged public PR with a relevant changed file. This second pass
includes format-specific fixtures and larger PRs. Inspect the diff and preserve
its upstream attribution before vendoring code.

## Prioritized work list

1. Materialize the two public fixtures per language and review them in the
   source checkout. Start with C, C++, Kotlin, PHP and Swift, which lack golden cases.
2. Refresh the dedicated example snapshots with newer upstream releases. Keep
   the license and NOTICE with each snapshot and document any exclusions.
3. Fill the remaining bug-tier gaps from the table. Port the public exercises
   when the refreshed upstream tree contains their prerequisites.
4. The maintainer can publish the example repositories after inspecting their
   histories and attributions. Only public inputs qualify for trajectory collection.

## Constraints that apply to every item

Vendor only public code, record the licence and attribution, and never claim an official
fork. Trajectories used for the auditor come only from public sources; flag private-only
material instead of committing it.
