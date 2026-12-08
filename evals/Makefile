# Operator-only benchmark targets. Run from the project with make -C evals.
UV ?= uv
UV_PROJECT_ENVIRONMENT ?= $(abspath ../.venv-dev)
export UV_PROJECT_ENVIRONMENT

.PHONY: check test detection-run detection-summarize detection-context-sha256 campaign-cases-check adjudication-blank adjudication-compare adjudication-freeze

check:
	cd .. && $(UV) run --no-sync ruff check evals/repeated_detection.py evals/campaign_cases.py evals/adjudication_pair.py evals/tests
	cd .. && $(UV) run --no-sync ruff format --check evals/repeated_detection.py evals/campaign_cases.py evals/adjudication_pair.py evals/tests
	cd .. && $(UV) run --no-sync mypy --explicit-package-bases evals/repeated_detection.py evals/campaign_cases.py evals/adjudication_pair.py
	$(MAKE) test

test:
	cd .. && $(UV) run --no-sync python -m pytest -p tests.support.hermetic evals/tests -p no:cacheprovider -q

detection-run:
	cd .. && $(UV) run --no-sync python -m evals.repeated_detection run "$(PROTOCOL)" "$(RESULTS)"

detection-summarize:
	@cd .. && $(UV) run --no-sync python -m evals.repeated_detection summarize "$(PROTOCOL)" "$(RESULTS)"

detection-context-sha256:
	@cd .. && $(UV) run --no-sync python -m evals.repeated_detection context-sha256 "$(CONTEXT)"

campaign-cases-check:
	@cd .. && $(UV) run --no-sync python -m evals.campaign_cases validate "$(CASES)" $(if $(MANIFEST),--manifest "$(MANIFEST)",)

adjudication-blank:
	@cd .. && $(UV) run --no-sync python -m evals.adjudication_pair blank "$(CASES)" "$(RATER)" "$(OUTPUT)"

adjudication-compare:
	@cd .. && $(UV) run --no-sync python -m evals.adjudication_pair compare "$(LABELS_A)" "$(LABELS_B)" "$(OUTPUT)" --slack $(or $(SLACK),3)

adjudication-freeze:
	@cd .. && $(UV) run --no-sync python -m evals.adjudication_pair freeze "$(MANIFEST)" "$(CASES)" "$(LABELS_A)" "$(LABELS_B)" "$(RESOLUTION)" "$(OUTPUT)" --slack $(or $(SLACK),3)
