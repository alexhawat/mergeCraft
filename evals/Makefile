# Operator-only benchmark targets. Run from the project with make -C evals.
UV ?= uv
UV_PROJECT_ENVIRONMENT ?= $(abspath ../.venv-dev)
export UV_PROJECT_ENVIRONMENT

.PHONY: check test detection-draw detection-run detection-seal-addendum detection-summarize detection-context-sha256 campaign-preflight campaign-build campaign-exclude campaign-manifest campaign-cases-check campaign-dry-run campaign-pin-receipt adjudication-blank adjudication-compare adjudication-freeze quality-report quality-report-check

LABELED_EVAL := evals/labeled_pr_accuracy/harness.py evals/labeled_pr_accuracy/schema.py evals/labeled_pr_accuracy/scoring.py evals/labeled_pr_accuracy/evaluators.py
LANGFUSE_BANK := evals/langfuse_bank
STATS := evals/stats
HISTORY_RETRIEVAL := evals/history_retrieval

check:
	cd .. && $(UV) run --no-sync ruff check evals/repeated_detection.py evals/campaign_cases.py evals/campaign_builder.py evals/campaign_selection.py evals/campaign_preflight.py evals/campaign_hitl.py evals/campaign_coordinator.py evals/campaign_publish.py evals/campaign_dry_run.py evals/synthetic_campaign.py evals/adjudication_pair.py evals/quality_report.py $(LABELED_EVAL) $(LANGFUSE_BANK) $(STATS) $(HISTORY_RETRIEVAL) evals/tests
	cd .. && $(UV) run --no-sync ruff format --check evals/repeated_detection.py evals/campaign_cases.py evals/campaign_builder.py evals/campaign_selection.py evals/campaign_preflight.py evals/campaign_hitl.py evals/campaign_coordinator.py evals/campaign_publish.py evals/campaign_dry_run.py evals/synthetic_campaign.py evals/adjudication_pair.py evals/quality_report.py $(LABELED_EVAL) $(LANGFUSE_BANK) $(STATS) $(HISTORY_RETRIEVAL) evals/tests
	cd .. && $(UV) run --no-sync mypy --explicit-package-bases evals/repeated_detection.py evals/campaign_cases.py evals/campaign_builder.py evals/campaign_selection.py evals/campaign_preflight.py evals/campaign_hitl.py evals/campaign_coordinator.py evals/campaign_publish.py evals/campaign_dry_run.py evals/synthetic_campaign.py evals/adjudication_pair.py evals/quality_report.py evals/labeled_pr_accuracy $(LANGFUSE_BANK) $(STATS) $(HISTORY_RETRIEVAL)
	@found=0; for summary in $(abspath ../evals/results/campaigns)/*/summary.json; do \
		[ -f "$$summary" ] || continue; \
		found=1; \
		campaign=$$(basename "$$(dirname "$$summary")"); \
		( cd .. && $(UV) run --no-sync python -m evals.quality_report check \
			"$$summary" "evals/campaigns/$$campaign/cases.json" \
			"$$(dirname "$$summary")/report.md" ) || exit 1; \
	done; \
	[ "$$found" = 1 ] || echo "quality-report-check: no published campaign yet"
	$(MAKE) test

test:
	cd .. && $(UV) run --no-sync python -m pytest -p tests.support.hermetic evals/tests -p no:cacheprovider -q

detection-run:
	cd .. && $(UV) run --no-sync python -m evals.repeated_detection run "$(PROTOCOL)" "$(RESULTS)" $(if $(DISCARD_REASON),--discard-reason "$(DISCARD_REASON)",) $(if $(RESUME),--resume,) $(if $(SYNTHETIC_REVIEW),--synthetic-review,)

campaign-dry-run:
	cd .. && $(UV) run --no-sync python -m evals.campaign_dry_run "$(OUT)"

detection-draw:
	@cd .. && $(UV) run --no-sync python -m evals.repeated_detection draw "$(POPULATION)" --campaign-id "$(CAMPAIGN_ID)" --size "$(SIZE)"

detection-seal-addendum:
	cd .. && $(UV) run --no-sync python -m evals.repeated_detection seal-addendum "$(PROTOCOL)" "$(RESULTS)" "$(ADDENDUM)"

detection-summarize:
	@cd .. && $(UV) run --no-sync python -m evals.repeated_detection summarize "$(PROTOCOL)" "$(RESULTS)"

detection-context-sha256:
	@cd .. && $(UV) run --no-sync python -m evals.repeated_detection context-sha256 "$(CONTEXT)"

campaign-preflight:
	@cd .. && $(UV) run --no-sync python -m evals.campaign_preflight "$(ROOT)"

campaign-build:
	@cd .. && $(UV) run --no-sync python -m evals.campaign_builder build "$(RULES)" "$(OUT)" --clones "$(CLONES)"

campaign-exclude:
	@cd .. && $(UV) run --no-sync python -m evals.campaign_builder exclude "$(INPUTS)" "$(CASE)" "$(REASON)"

campaign-manifest:
	@cd .. && $(UV) run --no-sync python -m evals.campaign_builder manifest "$(INPUTS)" --model "$(MODEL_A)" --model "$(MODEL_B)" $(if $(UNVERSIONED_MODEL),--unversioned-model "$(UNVERSIONED_MODEL)",) $(if $(filter 1,$(OPERATOR_CUSTODY)),--operator-custody,) --review-budget-usd "$(REVIEW_BUDGET_USD)" --ceiling-usd "$(CEILING_USD)" $(if $(TIMEOUT_SECONDS),--timeout-seconds "$(TIMEOUT_SECONDS)",) $(if $(TOKEN_LIMIT),--token-limit "$(TOKEN_LIMIT)",)

campaign-cases-check:
	@cd .. && $(UV) run --no-sync python -m evals.campaign_cases validate "$(CASES)" $(if $(MANIFEST),--manifest "$(MANIFEST)",)

adjudication-blank:
	@cd .. && $(UV) run --no-sync python -m evals.adjudication_pair blank "$(CASES)" "$(RATER)" "$(OUTPUT)"

adjudication-compare:
	@cd .. && $(UV) run --no-sync python -m evals.adjudication_pair compare "$(LABELS_A)" "$(LABELS_B)" "$(OUTPUT)" --slack $(or $(SLACK),3)

adjudication-freeze:
	@cd .. && $(UV) run --no-sync python -m evals.adjudication_pair freeze "$(MANIFEST)" "$(CASES)" "$(LABELS_A)" "$(LABELS_B)" "$(RESOLUTION)" "$(OUTPUT)" --slack $(or $(SLACK),3)

campaign-pin-receipt:
	@cd .. && $(UV) run --no-sync python -m evals.adjudication_pair pin-receipt "$(MANIFEST)" "$(PROTOCOL)" "$(RECEIPT)"

quality-report:
	@cd .. && $(UV) run --no-sync python -m evals.quality_report render "$(SUMMARY)" "$(CASES)" "$(OUTPUT)"

quality-report-check:
	@cd .. && $(UV) run --no-sync python -m evals.quality_report check "$(SUMMARY)" "$(CASES)" "$(REPORT)"

.PHONY: history-labels-export history-labels-import
history-labels-export:
	@cd .. && $(UV) run --no-sync python -m evals.history_retrieval.label_review export

history-labels-import:
	@test -n "$(ANSWERS)" || { echo "Set ANSWERS to a HITL export or a sink's responses.jsonl" >&2; exit 2; }
	@cd .. && $(UV) run --no-sync python -m evals.history_retrieval.label_review import "$(ANSWERS)" $(if $(filter 1,$(APPLY)),--apply,)

.PHONY: campaign-advance campaign-status
campaign-advance campaign-status:
	@test -n "$(ROOT)" || { echo "Set ROOT to a private directory outside the checkout" >&2; exit 2; }
	cd .. && $(UV) run --no-sync python -m evals.campaign_coordinator $(patsubst campaign-%,%,$@) "$(ROOT)" $(if $(filter 1,$(LIVE)),--live,)
