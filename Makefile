.DEFAULT_GOAL := help

UV ?= $(shell command -v uv 2>/dev/null || echo $(HOME)/.local/bin/uv)
# The uv version `ensure-uv` installs when uv is missing. Keep it equal to the
# bootstrap action's `uv-version` default and the uv image tag in docker/Dockerfile*;
# tests/ci/test_ensure_uv.py fails otherwise. `:=`, so an environment variable
# cannot move the pin; an explicit `make UV_VERSION=<version> ...` still overrides it.
UV_VERSION := 0.11.29
UV_INSTALL_PAGE := https://docs.astral.sh/uv/getting-started/installation/
UV_SYNC_FLAGS ?=
RUFF ?= $(UV) run ruff
# Non-blocking advisory families (#146 / W8) — surfaced in CI via lint-ruff-advisory.
RUFF_ADVISORY_FAMILIES ?= BLE,PTH,PERF,C901
MYPY ?= $(UV) run mypy
PYTEST ?= $(UV) run pytest
MERGECRAFT_PYTEST_JOBS ?= auto
UV_PROJECT_ENVIRONMENT ?= $(CURDIR)/.venv-dev
export UV_PROJECT_ENVIRONMENT
# Python 3.14 defaults warnings.catch_warnings() to process-global filters, which
# are not concurrent-safe. Unit tests create FastAPI apps from parallel threads,
# and FastAPI temporarily ignores UnsupportedFieldAttributeWarning with a context
# manager; thread isolated warning contexts keep pytest's error filter intact
# everywhere else without hiding the warning.
PYTHON_CONTEXT_AWARE_WARNINGS ?= 1
export PYTHON_CONTEXT_AWARE_WARNINGS
MUTATION_ESCAPE_THRESHOLD_PCT ?= 30
PYTEST_XDIST := $(if $(filter 0,$(MERGECRAFT_PYTEST_JOBS)),,$(if $(MERGECRAFT_PYTEST_JOBS),-n $(MERGECRAFT_PYTEST_JOBS),))
BANDIT ?= $(UV) run bandit
PIP_AUDIT ?= $(UV) run pip-audit
PIP_AUDIT_CACHE ?= $(CURDIR)/.cache/pip-audit
PRE_COMMIT ?= $(UV) run pre-commit
# test-integration uses pipefail and PIPESTATUS (bash-only); GNU make defaults to /bin/sh (dash on Ubuntu CI).
SHELL := /bin/bash

.PHONY: help setup install lockcheck npm-lockcheck lint format typecheck pyright test security security-bandit security-deps ci-cost-report \
	precommit build ci ci-static ci-steps ci-resume ci-reset catalog-check catalog-pins catalog-pins-check docker-build clean \
	lint-test-honesty test-honesty-prune \
	mutation-test-decisions \
	mutation-test-gates \
	examples example-workflows-check agent-packages agent-packages-check cli-examples cli-examples-check docs docs-check llms llms-check mcp-server-json mcp-server-json-check reference-docs reference-docs-check eval-skill-corpus eval-cases-sync eval-cases-sync-check eval-gate eval-replay eval-convergence eval-harvest-failures eval-trajectory eval-trajectory-gate shadow-compare \
	review-skill-taxonomy-check review-skill-spec-check \
	bench-detect evals-check diagrams diagrams-check \
	test-integration test-integration-live test-otlp-collector test-durations test-durations-check coverage-measure coverage-combine-gate coverage-gate npm-audit workflow-lint \
	lint-ruff-advisory wheel-contents-check test-lowest hook-pins-check pins-check action-pin-check action-pin-staleness-check action-image-digest-check action-image-structure-check action-candidate-check action-images-resolve action-images-verify action-images-publish-canonical action-manifest-prepare action-pin-prepare \
	tracked-markdown-check hygiene-check dead-code-check import-layer-check hosted-contract

PIPELINE_D2 := docs/diagrams/pipeline.d2
PIPELINE_LIGHT := docs/assets/diagrams/pipeline-light.svg
PIPELINE_DARK := docs/assets/diagrams/pipeline-dark.svg

help: ## Show this help
	@awk 'BEGIN {FS = ":.*?## "} /^[a-zA-Z0-9_-]+:.*?## / {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# One shell: an `exit 0` on a recipe line of its own would end only that line.
ensure-uv: ## Install the pinned uv when missing (MERGECRAFT_NO_UV_INSTALL=1 stops instead)
	@set -eu -o pipefail; \
	if [ -x "$(UV)" ] || command -v uv >/dev/null 2>&1; then exit 0; fi; \
	if [ "$${MERGECRAFT_NO_UV_INSTALL:-0}" != "0" ]; then \
	  echo "uv not found. Install uv $(UV_VERSION): $(UV_INSTALL_PAGE)" >&2; \
	  exit 1; \
	fi; \
	echo "uv not found — installing uv $(UV_VERSION) from astral.sh ..."; \
	curl -LsSf "https://astral.sh/uv/$(UV_VERSION)/install.sh" | sh; \
	test -x "$(HOME)/.local/bin/uv" || { echo "uv $(UV_VERSION) install failed; see $(UV_INSTALL_PAGE)" >&2; exit 1; }

setup: ensure-uv ## Fresh checkout: sync deps and pre-commit hooks
	$(UV) sync $(UV_SYNC_FLAGS) --extra dev --extra tracing $(if $(MERGECRAFT_UV_EXTRAS),--extra $(MERGECRAFT_UV_EXTRAS),)
	@$(MAKE) setup-local-analyzers
	@if [ -n "$${CI}$${MERGECRAFT_SKIP_PRECOMMIT}" ]; then \
	  echo "skipping pre-commit install (CI / MERGECRAFT_SKIP_PRECOMMIT)"; \
	else \
	  $(PRE_COMMIT) install; \
	  $(PRE_COMMIT) install --hook-type commit-msg; \
	  $(PRE_COMMIT) install --hook-type pre-push; \
	fi

setup-local-analyzers: ## Install pinned repo-native analyzer npm CLIs (#427)
	@if [ -f scripts/package.json ]; then \
	  if command -v npm >/dev/null 2>&1; then \
	    cd scripts && npm ci --ignore-scripts --no-audit --no-fund \
	      || echo "warning: npm ci failed; markdownlint and jscpd will be skipped locally"; \
	  else \
	    echo "warning: npm not found; markdownlint and jscpd will be skipped locally"; \
	  fi; \
	fi

install: ## Sync dev environment after dependency changes
	$(UV) sync --extra dev --extra tracing
	@$(MAKE) setup-local-analyzers

lockcheck: ## Fail if uv.lock is out of date
	$(UV) lock --check

npm-lockcheck: ## Fail when npm lockfiles drift from package.json
	@command -v npm >/dev/null 2>&1 || { echo "npm not found on PATH" >&2; exit 2; }
	cd scripts && npm ci --dry-run --ignore-scripts --no-audit --no-fund
	cd docker/agent-clis && npm ci --dry-run --ignore-scripts --no-audit --no-fund

design-tokens-check: ## Fail when the friend UI drifts from the taste canvas
	$(UV) run python scripts/check_design_tokens.py

lint: dead-code-check import-layer-check ## Ruff check + formatting + loguru-only + action-yml-hygiene + tracked-markdown + hook-pins-check + privilege-drop chown + type-ignore reasons + called-workflow permissions + import layers
	$(RUFF) check src tests scripts
	$(RUFF) format --check src tests scripts
	$(UV) run python scripts/check_loguru_only.py
	$(UV) run python scripts/check_git_argv.py
	$(UV) run python scripts/check_cli_consoles.py
	$(MAKE) action-yml-hygiene-check
	$(MAKE) tracked-markdown-check
	$(MAKE) review-skill-taxonomy-check
	$(MAKE) review-skill-spec-check
	$(MAKE) hook-pins-check
	$(MAKE) action-image-structure-check
	$(UV) run python scripts/check_privilege_drop_chown.py
	$(UV) run python scripts/check_type_ignores.py
	$(UV) run python scripts/check_called_workflow_permissions.py
	$(MAKE) lint-test-hygiene
	$(MAKE) lint-test-honesty
	$(UV) run python scripts/check_test_ratchets.py
	@$(MAKE) npm-lockcheck

dead-code-check: ## Vulture confidence-60 scan with reviewed contract exceptions
	$(UV) run python scripts/check_dead_code.py

import-layer-check: ## Enforce Action entry-point and utility import boundaries
	$(UV) run python scripts/check_import_layers.py

lint-test-hygiene: ## Block on tautological test patterns (D16)
	$(UV) run python scripts/check_test_cheat_signatures.py

lint-test-honesty: ## Block dishonest test patterns (sleeps, flake masking, conditional asserts)
	$(UV) run python scripts/lint_test_honesty.py

test-honesty-prune: ## Drop stale test-honesty and text-only baseline entries (never adds)
	$(UV) run python scripts/lint_test_honesty.py --prune-baseline --skip-ruff
	$(UV) run python scripts/count_text_only_tests.py --prune

action-yml-hygiene-check: ## Fail when an action.yml description embeds a literal ${{ }} expression
	$(UV) run python scripts/check_action_yml_hygiene.py

tracked-markdown-check: ## Fail when tracked markdown cites decision IDs or gitignored wave plans
	$(UV) run python scripts/check_tracked_markdown.py

hygiene-check: ## Fail on orphan docs, duplicate SKILL.md, process artefacts or oversized files
	$(UV) run python scripts/check_repo_hygiene.py

review-skill-taxonomy-check: ## Drift gate: code-review skill names every taxonomy constant (D8)
	$(UV) run python scripts/check_review_skill_taxonomy.py

review-skill-spec-check: ## Agent Skills portability gate for .github/skills/code-review (D15)
	$(UV) run python scripts/check_review_skill_spec.py

hook-pins-check: ## Fail when .pre-commit-config.yaml hook revs drift from pyproject.toml pins
	$(UV) run python scripts/check_hook_pins.py

action-pin-check: ## Fail on Action-pin defects a PR can fix: rung disagreement, env drift, freshness (#450)
	$(UV) run python scripts/check_action_pin_freshness.py --scope pr

action-pin-staleness-check: ## Fail when main's own pin lags main; scheduled, never a required PR check (#450)
	$(UV) run python scripts/check_action_pin_freshness.py --scope all

action-image-structure-check: ## Validate source syntax without asserting deployed provenance
	$(UV) run python scripts/check_action_image_digest.py --structure-only

action-image-digest-check: ## Verify the deployed pinned manifest against signed image provenance
	$(UV) run python scripts/check_action_image_digest.py

action-candidate-check: ## Verify changed image and consumer pins at immutable base/head commits
	$(UV) run python scripts/check_action_image_digest.py --candidate

action-images-resolve: ## Resolve verified immutable images for release reuse
	$(UV) run python scripts/bump_action_pin.py resolve-images

action-images-verify: ## Verify both signed release digests before promotion
	$(UV) run python scripts/bump_action_pin.py verify-images

action-images-publish-canonical: ## Publish verified source tags under release job serialization
	$(UV) run python scripts/bump_action_pin.py publish-canonical

action-manifest-prepare: ## Prepare manifest C from SOURCE_REVISION and IMAGE_DIGEST
	$(UV) run python scripts/bump_action_pin.py manifest

action-pin-prepare: ## Prepare consumer pin P to an already merged MANIFEST_COMMIT
	$(UV) run python scripts/bump_action_pin.py pin

lint-ruff-advisory: ## Ruff advisory families (non-blocking CI; #146)
	$(RUFF) check src tests scripts --select $(RUFF_ADVISORY_FAMILIES)

format: ## Auto-format with Ruff
	$(RUFF) format src tests scripts
	$(RUFF) check --fix src tests scripts

typecheck: ## mypy strict
	$(MYPY) src/mergecraft

pyright: ## Supplemental Pyright pass
	$(UV) run --isolated --locked --extra dev --extra tracing --extra agents pyright --warnings src/mergecraft

.PHONY: pyright-tests pyright-tests-ratchet pyright-new-tests
pyright-tests: ## Report Pyright diagnostics across the complete test tree
	$(UV) run pyright tests

pyright-tests-ratchet: ## Enforce the pyright tests baseline (PYRIGHT_TESTS_RATCHET_ARGS=--prune lowers entries only)
	$(UV) run python scripts/check_test_ratchets.py --pyright $(PYRIGHT_TESTS_RATCHET_ARGS)

pyright-new-tests: ## Gate Python test modules added/touched since MERGECRAFT_TEST_TYPE_BASE (default origin/main; MERGECRAFT_TEST_TYPE_SCOPE=touched|added)
	$(UV) run python scripts/check_new_test_types.py

catalog-check: ## Manifest fixture/doc/severity gate (C5/C6)
	$(UV) run python -m mergecraft.analyzers.catalog_docs

catalog-pins: ## Regenerate the typos/vulture/bandit catalog versions and doc rows from uv.lock
	$(UV) run python scripts/sync_catalog_pins.py

catalog-pins-check: ## Fail when those catalog copies lag uv.lock; scheduled on main, never a required PR check
	$(UV) run python scripts/sync_catalog_pins.py --check

agents-check: ## Agent registry model/prompt/tool validation gate (AP1)
	$(UV) run python -m mergecraft.agents.catalog_docs

PYTEST_SPLIT := $(if $(MERGECRAFT_TEST_SPLITS),--splits $(MERGECRAFT_TEST_SPLITS) --group $(MERGECRAFT_TEST_GROUP) --splitting-algorithm least_duration,)
# MERGECRAFT_TEST_NODES narrows the run to space-separated pytest nodes (PR test
# selection, #1493). The shell expands it, so its contents are never parsed as code.
test: ## Unit tests
	$(PYTEST) $${MERGECRAFT_TEST_NODES:-tests} -v --tb=short --strict-markers -m "not integration and not coverage" $(PYTEST_XDIST) $(PYTEST_SPLIT) \
		--randomly-seed=$${MERGECRAFT_PYTEST_RANDOM_SEED:-424242}

# Least-duration sharding uses the CI cache saved by test-durations.yml on the
# default branch. This refreshes `.test_durations` locally from one full
# unit-suite run; the file is ignored and never tracked.
# The selector is `not integration` (the coverage lane's), a superset of the unit
# lane's `not integration and not coverage`, so both lanes' cases get timings.
test-durations: ## Regenerate the ignored .test_durations used by least-duration sharding
	$(UV) run --extra dev --extra tracing pytest tests -q --tb=short --strict-markers -m "not integration" $(PYTEST_XDIST) \
		--store-durations --durations-path=.test_durations \
		--randomly-seed=$${MERGECRAFT_PYTEST_RANDOM_SEED:-424242}

# Collection-only guard (about 35 s): run in test-durations.yml against the regenerated cache.
test-durations-check: ## Fail when .test_durations covers <95% of collected unit-lane ids or embeds scanner markers
	$(UV) run --extra dev --extra tracing python scripts/check_test_durations.py

# W12.1 / #21 — integration suite joins PR CI. The keyless
# ``@pytest.mark.hermetic_integration`` files always execute here, so the job
# reports a real result on a runner with no secrets; the secret-gated
# ``@pytest.mark.integration`` tests self-skip, and the scheduled workflow
# injects secrets so the same marker becomes the live-provider release
# precondition. ``and`` binds before ``or``: the selector stays
# ``integration and not live`` plus the hermetic marker.
test-integration: ## Integration tests (PR CI; hermetic always run, live-secret legs self-skip)
	@log=$$(mktemp); \
	set -o pipefail; \
	$(PYTEST) tests -v --tb=short --strict-markers -m "integration and not live or hermetic_integration" \
		--ignore=tests/tracing/test_otlp_collector_e2e.py $(PYTEST_XDIST) \
		--randomly-seed=$${MERGECRAFT_PYTEST_RANDOM_SEED:-424242} \
		2>&1 | tee $$log; \
	rc=$${PIPESTATUS[0]}; \
	$(UV) run python scripts/check_integration_ran.py --log $$log; \
	check_rc=$$?; \
	rm -f $$log; \
	if [ $$rc -ne 0 ]; then exit $$rc; fi; \
	exit $$check_rc

test-integration-live: ## Live-provider integration (scheduled / release precondition)
	@live_selector='-m "live"'; \
	MERGECRAFT_LIVE=1 MERGECRAFT_LIVE_PYTEST_MARKER=live $(UV) run python scripts/check_live_integration_contract.py || exit 1; \
	MERGECRAFT_LIVE=1 MERGECRAFT_LIVE_PYTEST_MARKER=live $(UV) run python scripts/run_live_integration.py || exit 1

test-otlp-collector: ## OTLP collector integration — spans must leave the process (#143)
	$(UV) run --extra tracing python scripts/run_otlp_collector_e2e.py

coverage-measure: ## Unit tests with coverage report only (no floor/ratchet gates)
	@if [ -n "$(MERGECRAFT_TEST_SPLITS)$(MERGECRAFT_TEST_GROUP)" ]; then \
		$(UV) run python scripts/coverage_shards.py measure \
			$(if $(MERGECRAFT_COVERAGE_RUN_DIR),--run-dir "$(MERGECRAFT_COVERAGE_RUN_DIR)",) \
			$(if $(MERGECRAFT_TEST_SPLITS),--splits "$(MERGECRAFT_TEST_SPLITS)",) \
			$(if $(MERGECRAFT_TEST_GROUP),--group "$(MERGECRAFT_TEST_GROUP)",) \
			--jobs "$(MERGECRAFT_PYTEST_JOBS)" \
			--seed "$${MERGECRAFT_PYTEST_RANDOM_SEED:-424242}"; \
	else \
		rm -f coverage.json .coverage .coverage.*; \
		$(PYTEST) tests -q --tb=short --strict-markers -m "not integration" \
			--cov=mergecraft --cov-branch --cov-report=term --cov-report=json:coverage.json \
			--randomly-seed=$${MERGECRAFT_PYTEST_RANDOM_SEED:-424242} -rX; \
	fi

coverage-combine-gate: ## Validate, combine, and gate one explicit complete shard collection
	$(UV) run python scripts/coverage_shards.py combine \
		$(if $(MERGECRAFT_COVERAGE_RUN_DIR),--run-dir "$(MERGECRAFT_COVERAGE_RUN_DIR)",) \
		$(if $(MERGECRAFT_TEST_SPLITS),--splits "$(MERGECRAFT_TEST_SPLITS)",)

coverage-gate: ## Unit tests + coverage floors (global + critical paths; xpass ratchet runs via conftest hook)
	@if [ -n "$(MERGECRAFT_TEST_GROUP)" ]; then \
		echo "coverage-gate refuses a partial shard; run coverage-measure then coverage-combine-gate" >&2; \
		exit 2; \
	elif [ -n "$(MERGECRAFT_TEST_SPLITS)" ]; then \
		$(UV) run python scripts/coverage_shards.py orchestrate \
			$(if $(MERGECRAFT_COVERAGE_RUN_DIR),--run-dir "$(MERGECRAFT_COVERAGE_RUN_DIR)",) \
			--splits "$(MERGECRAFT_TEST_SPLITS)" --jobs "$(MERGECRAFT_PYTEST_JOBS)" \
			--seed "$${MERGECRAFT_PYTEST_RANDOM_SEED:-424242}"; \
	else \
		$(MAKE) coverage-measure && \
		$(UV) run python scripts/check_coverage_ratchet.py coverage.json && \
		$(UV) run python scripts/check_coverage_floors.py coverage.json; \
	fi

mutation-test-decisions: ## Decision-module mutation harness (advisory; D15 / §2.6)
	$(UV) run python scripts/mutate_decision_modules.py --threshold $(MUTATION_ESCAPE_THRESHOLD_PCT)

mutation-test-gates: ## Blocking mutation of the approval gate (ci.yml gate job)
	$(UV) run python scripts/mutate_decision_modules.py --module agents/gates.py --threshold $(MUTATION_ESCAPE_THRESHOLD_PCT)

npm-audit: ## npm audit over docker/agent-clis lockfile (W12.3 / #27)
	@command -v npm >/dev/null 2>&1 || { echo "npm not found on PATH" >&2; exit 2; }
	cd docker/agent-clis && npm ci --ignore-scripts && python3 ../../scripts/ci_npm_audit_gate.py

workflow-lint: ## actionlint + zizmor over .github/workflows (W12.3 / #27)
	@chmod +x scripts/workflow_lint.sh
	@./scripts/workflow_lint.sh

security: security-bandit security-deps ## Bandit (medium+) + dependency audit
security-bandit: ## Bandit (medium+) over src/mergecraft
	$(if $(BANDIT_JSON),mkdir -p $(dir $(BANDIT_JSON)))
	$(BANDIT) -c pyproject.toml -ll -r src/mergecraft $(if $(BANDIT_JSON),-f json -o $(BANDIT_JSON))
security-deps: ## pip-audit against OSV, with retries
	@for attempt in 1 2 3; do \
	  if $(PIP_AUDIT) --vulnerability-service=osv --timeout 60 --cache-dir $(PIP_AUDIT_CACHE); then \
	    exit 0; \
	  fi; \
	  echo "pip-audit attempt $$attempt failed; retrying in 5s..." >&2; \
	  sleep 5; \
	done; \
	echo "pip-audit failed after 3 attempts" >&2; exit 1

precommit: ## Run pre-commit on all files
	$(PRE_COMMIT) run --all-files

build: ## Build wheel/sdist
	$(UV) build
	$(MAKE) wheel-contents-check

wheel-contents-check: ## Fail when the built wheel holds modules outside the import closure
	$(UV) run python scripts/check_wheel_contents.py

LOWEST_VENV := $(CURDIR)/.cache/venv-lowest
LOWEST_REQS := $(CURDIR)/.cache/requirements-lowest.txt
test-lowest: ## Resolve runtime deps at their declared floors on Python 3.11, audit and test
	@set -eu -o pipefail; \
	mkdir -p .cache; \
	$(UV) venv --python 3.11 --clear "$(LOWEST_VENV)"; \
	$(UV) pip compile pyproject.toml --resolution lowest-direct \
		--python "$(LOWEST_VENV)/bin/python" --quiet --output-file "$(LOWEST_REQS)"; \
	$(UV) export --frozen --extra dev --extra tracing --no-hashes --no-emit-project \
		--output-file .cache/requirements-locked.txt; \
	$(UV) pip install --python "$(LOWEST_VENV)/bin/python" --quiet \
		-r .cache/requirements-locked.txt; \
	$(UV) pip install --python "$(LOWEST_VENV)/bin/python" --quiet --reinstall \
		-r "$(LOWEST_REQS)"; \
	grep -E '^(logfire|opentelemetry-)' .cache/requirements-locked.txt \
		> .cache/requirements-tracing-locked.txt; \
	$(UV) pip install --python "$(LOWEST_VENV)/bin/python" --quiet --no-deps \
		-r .cache/requirements-tracing-locked.txt; \
	$(UV) pip install --python "$(LOWEST_VENV)/bin/python" --quiet --no-deps -e .; \
	"$(LOWEST_VENV)/bin/python" scripts/check_lowest_deps.py; \
	"$(LOWEST_VENV)/bin/python" -m pip_audit --vulnerability-service=osv \
		--timeout 60 --cache-dir .cache/pip-audit; \
	PATH="$(LOWEST_VENV)/bin:$$PATH" "$(LOWEST_VENV)/bin/python" -m pytest tests \
		-q --tb=short --strict-markers \
		-m "not integration and not coverage" -n auto \
		--randomly-seed=$${MERGECRAFT_PYTEST_RANDOM_SEED:-424242}

examples: ## Render example workflow YAML from templates
	$(UV) run python scripts/render_example_workflows.py

example-workflows-check: ## Fail when committed example workflows drift from templates
	$(UV) run python scripts/render_example_workflows.py --check

pins-check: example-workflows-check ## Fail when the defaults.yaml copies drift or the pinned SHA disagrees with its tag (#402, #414)
	$(UV) run python scripts/check_example_defaults_sync.py

agent-packages: ## Regenerate per-harness Agent Skills packages
	$(UV) run python scripts/gen_agent_packages.py

release-normalize: ## Normalize a prepared release branch: `[Unreleased]` first, docs fixture on the release ref
	$(UV) run python scripts/normalize_release_branch.py

agent-packages-check: ## Fail when generated agent packages drift or fail skills-ref validation
	$(UV) run python scripts/gen_agent_packages.py --check

cli-examples: ## Regenerate examples/cli expected-output fixtures
	$(UV) run python scripts/check_cli_examples.py

cli-examples-check: ## Fail when examples/cli fixtures drift from run.sh output
	$(UV) run python scripts/check_cli_examples.py --check

hosted-contract: ## Regenerate the recorded hosted compute answers
	$(UV) run python -m tests.friend.hosted.contract_cases --write

docs: ## Regenerate generated doc pages (CLI, action ref, docs index, llms-full)
	$(UV) run python scripts/gen_docs.py

docs-check: llms-check diagrams-check pins-check ## Fail when generated docs drift
	$(UV) run python scripts/gen_docs.py --check

llms: ## Regenerate the local ignored llms-full.txt concatenation
	$(UV) run python scripts/gen_llms_full.py

llms-check: ## Validate that the llms-full generator runs and its output parses
	$(UV) run python scripts/gen_llms_full.py --check

mcp-server-json: ## Regenerate MCP Registry server.json and docs/mcp-tools.md
	$(UV) run python scripts/gen_mcp_server_json.py

mcp-server-json-check: ## Fail when server.json or docs/mcp-tools.md drift
	$(UV) run python scripts/gen_mcp_server_json.py --check

diagrams: ## Regenerate architecture SVGs from D2 source (requires d2 on PATH)
	@command -v d2 >/dev/null 2>&1 || { echo "d2 not found — install from https://d2lang.com" >&2; exit 1; }
	d2 --theme 0 $(PIPELINE_D2) $(PIPELINE_LIGHT)
	d2 --theme 200 $(PIPELINE_D2) $(PIPELINE_DARK)

diagrams-check: ## Assert committed pipeline SVGs exist and README references them
	@test -s $(PIPELINE_D2) || (echo "missing $(PIPELINE_D2)" >&2; exit 1)
	@test -s $(PIPELINE_LIGHT) || (echo "missing $(PIPELINE_LIGHT)" >&2; exit 1)
	@test -s $(PIPELINE_DARK) || (echo "missing $(PIPELINE_DARK)" >&2; exit 1)
	@grep -q 'docs/assets/diagrams/pipeline-light.svg' README.md
	@grep -q 'docs/assets/diagrams/pipeline-dark.svg' README.md
	@if [ -n "$$MERGECRAFT_REQUIRE_D2" ]; then \
		command -v d2 >/dev/null 2>&1 || { echo "d2 not found — install from https://d2lang.com" >&2; exit 1; }; \
		tmp=$$(mktemp -d); \
		trap 'rm -rf "$$tmp"' EXIT; \
		d2 --theme 0 $(PIPELINE_D2) "$$tmp/pipeline-light.svg"; \
		d2 --theme 200 $(PIPELINE_D2) "$$tmp/pipeline-dark.svg"; \
		cmp -s "$$tmp/pipeline-light.svg" $(PIPELINE_LIGHT) || { echo "$(PIPELINE_LIGHT) drifted from $(PIPELINE_D2) (run: make diagrams)" >&2; exit 1; }; \
		cmp -s "$$tmp/pipeline-dark.svg" $(PIPELINE_DARK) || { echo "$(PIPELINE_DARK) drifted from $(PIPELINE_D2) (run: make diagrams)" >&2; exit 1; }; \
	fi

reference-docs: docs ## Regenerate the README action + CLI reference tables (alias)

reference-docs-check: docs-check ## Fail when README reference tables drift (alias)

evals-check: ## Lint, typecheck, and test the repeated detection harness
	$(MAKE) -C evals check UV="$(UV)"

ci-static: lockcheck lint design-tokens-check typecheck pyright evals-check catalog-check agents-check build example-workflows-check agent-packages-check cli-examples-check docs-check pins-check action-pin-check hygiene-check mcp-server-json-check ## Static/build tier
	@echo "ci-static OK"

ci-cost-report: ## Measure runner-minutes per head from the Actions API (needs GITHUB_TOKEN/GH_TOKEN)
	$(UV) run python scripts/ci_cost_report.py $(MERGECRAFT_CI_COST_ARGS)

# Ordered expansion of `make ci`, consumed by the resumable runner (scripts/ci_resume.sh).
CI_STEPS := lockcheck lint design-tokens-check typecheck pyright evals-check catalog-check agents-check build example-workflows-check agent-packages-check cli-examples-check docs-check pins-check action-pin-check hygiene-check pyright-new-tests security coverage-gate mcp-server-json-check

ci-steps: ## Print the ordered `make ci` step list (consumed by ci-resume)
	@echo $(CI_STEPS)

ci-resume: ## Resumable gate: run ci steps in order, checkpoint passes, stop at first failure, resume on re-run
	@chmod +x scripts/ci_resume.sh 2>/dev/null || true
	@./scripts/ci_resume.sh

ci-reset: ## Clear the ci-resume checkpoint (start the gate over)
	@chmod +x scripts/ci_resume.sh 2>/dev/null || true
	@./scripts/ci_resume.sh --reset

ci: ci-static pyright-new-tests security coverage-gate ## Full gate
	@echo "ci OK"

eval-skill-corpus: ## Review-skill eval corpus gate — fixture-only, no live provider (D11/F9)
	$(UV) run python -m mergecraft.evals.skill

eval-cases-sync: ## Copy authored golden/mutation/skill cases into package resources
	$(UV) run python scripts/sync_eval_cases.py

eval-cases-sync-check: ## Check authored and packaged eval cases have identical files and bytes
	$(UV) run python scripts/sync_eval_cases.py --check

.PHONY: eval-human-batch eval-judge-calibration

eval-human-batch: ## Render the pending human golden-case review sheet
	@$(UV) run python -m mergecraft.evals.human_batch

JUDGE_CALIBRATION_PROTOCOL ?=
JUDGE_CALIBRATION_CASES ?=
JUDGE_CALIBRATION_SEAL ?=
eval-judge-calibration: ## Evaluate frozen saved judge verdicts; input paths are required
	@if [ -z "$(JUDGE_CALIBRATION_PROTOCOL)" ] || [ -z "$(JUDGE_CALIBRATION_CASES)" ]; then \
	  echo "Set JUDGE_CALIBRATION_PROTOCOL and JUDGE_CALIBRATION_CASES to frozen JSON inputs."; \
	  echo "No human-labelled calibration corpus is committed; validation remains pending."; \
	  exit 2; \
	fi
	$(UV) run mergecraft eval judge-calibration \
	  --protocol "$(JUDGE_CALIBRATION_PROTOCOL)" --cases "$(JUDGE_CALIBRATION_CASES)" \
	  $(if $(JUDGE_CALIBRATION_SEAL),--seal "$(JUDGE_CALIBRATION_SEAL)",) --json

.PHONY: eval-publish-benchmark

BENCHMARK_CAMPAIGN_MANIFEST ?=
BENCHMARK_CAMPAIGN_RESULTS ?=
BENCHMARK_CAMPAIGN_OUTPUT ?=
eval-publish-benchmark: ## Validate and publish two saved provider benchmark results
	@if [ -z "$(BENCHMARK_CAMPAIGN_MANIFEST)" ] || [ -z "$(BENCHMARK_CAMPAIGN_RESULTS)" ] || [ -z "$(BENCHMARK_CAMPAIGN_OUTPUT)" ]; then \
	  echo "Set BENCHMARK_CAMPAIGN_MANIFEST, BENCHMARK_CAMPAIGN_RESULTS, and BENCHMARK_CAMPAIGN_OUTPUT."; \
	  exit 2; \
	fi
	$(UV) run mergecraft eval publish-benchmark --manifest "$(BENCHMARK_CAMPAIGN_MANIFEST)" \
	  $(foreach result,$(BENCHMARK_CAMPAIGN_RESULTS),--result "$(result)") \
	  --output "$(BENCHMARK_CAMPAIGN_OUTPUT)"

eval-gate: eval-cases-sync-check ## Check eval-bank integrity (structural; see 'mergecraft eval gate --help')
	$(UV) run mergecraft eval gate $(if $(EVAL_REQUIRE_DETECTION),--require-published-detection "$(EVAL_REQUIRE_DETECTION)" $(if $(EVAL_REQUIRE_DETECTION_ROOT),--published-manifest-root "$(EVAL_REQUIRE_DETECTION_ROOT)",),)

eval-replay: ## Replay structural eval-bank integrity; keyless, not live detection scores
	$(UV) run mergecraft eval replay-bank

BASE_REF ?= main
HEAD_REF ?= HEAD
eval-rescore-delta: ## Advisory base-vs-head structural replay delta (#1164; needs git base/head)
	./scripts/eval_rescore_delta_pr.sh $(BASE_REF) $(HEAD_REF)

HARVEST_COMMITS ?=
eval-harvest-failures: ## Print the failure-trajectory harvest plan for HARVEST_COMMITS (runs nothing; see docs/failure-trajectory-harvest.md)
	$(UV) run python scripts/harvest_failure_trajectories.py $(foreach sha,$(HARVEST_COMMITS),--commit $(sha))

eval-convergence: ## Score multi-round convergence metric; write result set (RC6)
	$(UV) run mergecraft eval convergence

TRAJECTORY_LABELS ?= evals/trajectories/development
eval-trajectory: ## Score saved trajectories; development labels remain advisory (#735)
	$(UV) run mergecraft eval trajectory-score --labels "$(TRAJECTORY_LABELS)" --json

eval-trajectory-bank: ## Score development + valid-bank trajectories; prints false_blocks in JSON
	$(UV) run python -c 'from pathlib import Path; import json; from mergecraft.evals.trajectory_scoring import load_trajectory_case_bank, score_trajectory_labels; report = score_trajectory_labels(load_trajectory_case_bank(repo_root=Path("."))); print(json.dumps({"false_blocks": report.false_blocks, "cases_total": report.cases_total, "advisory": report.eligibility.advisory}))'

TRAJECTORY_PROTOCOL ?= evals/trajectories/protocol-v1.json
TRAJECTORY_BASELINE ?= evals/trajectories/baseline.json
TRAJECTORY_CANDIDATE ?= evals/trajectories/candidate.json
eval-trajectory-gate: ## Compare a candidate trajectory report to a frozen baseline (advisory until a protocol is approved)
	$(UV) run mergecraft eval trajectory-gate --protocol "$(TRAJECTORY_PROTOCOL)" --baseline "$(TRAJECTORY_BASELINE)" --candidate "$(TRAJECTORY_CANDIDATE)"

SHADOW_RUN ?= /tmp/mergecraft-shadow-run.jsonl
shadow-compare: ## Replay two fixture packets through the gate (keyless, advisory)
	$(UV) run python -m mergecraft.evidence.shadow_compare record --output "$(SHADOW_RUN)"
	$(UV) run python -m mergecraft.evidence.shadow_compare --from-run "$(SHADOW_RUN)"

BENCH_DETECT_ARGS ?=
bench-detect: ## Join structural replay + live finding-location detection (#140, B3; needs live keys)
	$(UV) run mergecraft eval bench $(BENCH_DETECT_ARGS)

docker-build: ## Build action Docker image
	docker build -t mergecraft:local -f docker/Dockerfile .

clean: ## Remove caches and build artifacts
	rm -rf .venv dist build .mypy_cache .ruff_cache .pytest_cache htmlcov coverage.xml .cache

# Image validation runs on disposable CI runners, without release credentials.
IMAGE_SCAN_REF ?= mergecraft:scan
IMAGE_SCAN_REPORT ?= trivy-image
TRIVY ?= trivy
.PHONY: image-toolchain-check image-scan-sarif
image-toolchain-check: ## Exercise installed runtime tools and reject vulnerable pip bootstrap copies
	docker run --rm --entrypoint /bin/sh "$(IMAGE_SCAN_REF)" -ec 'gh --version; gh attestation verify --help >/dev/null; test "$$(npm --version)" = "11.19.1"; uv pip --help >/dev/null; /usr/local/bin/python -c "import importlib.util,sys; sys.exit(any(importlib.util.find_spec(name) is not None for name in (\"pip\", \"ensurepip\")))"; mergecraft --version; command -v iptables >/dev/null; command -v ip >/dev/null; command -v setpriv >/dev/null; /opt/mergecraft/.venv/bin/python -c "import logfire, opentelemetry.sdk; from mergecraft import _build_metadata as m; assert m.__commit__"; if test -x /usr/local/analyzers/actionlint; then /usr/local/analyzers/actionlint -version; fi'

image-scan-sarif: ## Preserve SARIF alongside the attributable Trivy JSON report
	$(TRIVY) convert --format sarif --output "$(IMAGE_SCAN_REPORT).sarif" "$(IMAGE_SCAN_REPORT).json"

.PHONY: test-filtered-egress
test-filtered-egress: ## Real production firewall tests, disposable Linux only
	@test "$(MERGECRAFT_DISPOSABLE_LINUX)" = 1 || { echo 'Requires explicit MERGECRAFT_DISPOSABLE_LINUX=1 on a disposable Linux runner'; exit 1; }
	@test "$$(uname -s)" = Linux || { echo 'Filtered egress integration requires Linux'; exit 1; }
	@test -x /usr/bin/python3 || { echo "Integration probes require readable system Python"; exit 1; }
	/usr/bin/python3 --version
	unshare --mount --net --pid --fork --mount-proc bash -ec 'mount --make-rprivate /; sysctl -q -w net.ipv4.ip_forward=1; export MERGECRAFT_FILTERED_EGRESS_ISOLATED_RUNTIME=1; exec "$(CURDIR)/.venv-dev/bin/python" -m pytest tests/analyzers/test_filtered_egress.py -v --tb=short --strict-markers -m integration -p no:cacheprovider'

# The sandbox repo-write/network block needs a direct ``unshare`` capability a
# hosted runner does not have. Its honest home is a root process on a
# disposable Linux host, so this target only runs there. Inside that lane a
# missing capability fails rather than skips — a skip here would claim a test
# that never ran.
.PHONY: test-sandbox-privileged
test-sandbox-privileged: ## Sandbox write/network block, disposable root Linux lane only
	@test "$(MERGECRAFT_DISPOSABLE_LINUX)" = 1 || { echo 'Requires explicit MERGECRAFT_DISPOSABLE_LINUX=1 on a disposable Linux runner'; exit 1; }
	@test "$$(uname -s)" = Linux || { echo 'Sandbox namespace mounts require Linux'; exit 1; }
	@test "$$(id -u)" = 0 || { echo 'The sandbox lane must run as root'; exit 1; }
	MERGECRAFT_PRIVILEGED_LANE=1 "$(CURDIR)/.venv-dev/bin/python" -m pytest tests/analyzers/test_sandbox_execution.py::test_sandboxed_execution_blocks_repo_write_and_network -v --tb=short --strict-markers -m "not integration" -p no:cacheprovider

# The analyzer identity-drop proofs (trusted tier and untrusted sandbox) need
# euid 0 on Linux with ``setpriv`` and ``unshare``, and self-skip everywhere
# else, so no ordinary lane runs them (#1015). Same disposable root lane as
# above; with the privileged-lane flag set a missing precondition fails rather
# than skips.
.PHONY: test-uid-drop-privileged
test-uid-drop-privileged: ## Analyzer UID-drop proofs, disposable root Linux lane only
	@test "$(MERGECRAFT_DISPOSABLE_LINUX)" = 1 || { echo 'Requires explicit MERGECRAFT_DISPOSABLE_LINUX=1 on a disposable Linux runner'; exit 1; }
	@test "$$(uname -s)" = Linux || { echo 'The UID-drop proofs require Linux'; exit 1; }
	@test "$$(id -u)" = 0 || { echo 'The UID-drop lane must run as root'; exit 1; }
	MERGECRAFT_PRIVILEGED_LANE=1 "$(CURDIR)/.venv-dev/bin/python" -m pytest tests/analyzers/test_trusted_uid_drop.py::test_root_backend_trusted_analyzer_payload_runs_unprivileged_and_writes_scratch tests/security/test_analyzer_uid_drop.py -v --tb=short --strict-markers -m "not integration" -p no:cacheprovider

.PHONY: test-wheel-corpus
test-wheel-corpus: build ## Verify installed CLI and corpus with runtime-only dependencies
	UV="$(UV)" $(UV) run python scripts/check_wheel_corpus.py dist/mergecraft_action-*.whl
