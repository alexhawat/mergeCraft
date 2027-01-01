"""Operator guidance for the bundled analyzers and review lenses, independent of reviewer prompts."""

from __future__ import annotations

LENS_HELP: dict[str, tuple[str, str]] = {
    "api-compatibility": (
        "Checks whether existing clients can still use a changed public interface.",
        "A new required argument breaks callers that still use the old signature.",
    ),
    "concurrency": (
        "Looks for races, deadlocks and work that finishes out of order.",
        "A slow earlier response overwrites the result of a newer edit.",
    ),
    "copy-vs-code": (
        "Compares user-facing promises in messages, docs and the PR with actual behavior.",
        "Help promises automatic restart even when the background service is disabled.",
    ),
    "correctness": (
        "Checks edge cases, error handling and rules that must hold as state changes.",
        "An empty result is treated as success after a failed lookup.",
    ),
    "cross-repo": (
        "Checks access, checkout paths and contracts shared across repositories.",
        "A job reads the workflow repository instead of the checked-out target.",
    ),
    "data-integrity": (
        "Checks that writes finish together and retries preserve consistent data.",
        "A receipt is marked paid before the payment service confirms the charge.",
    ),
    "dependency-build": (
        "Reviews dependency and build changes for reproducibility and supply-chain risks.",
        "A package update leaves the lockfile stale and breaks clean installs.",
    ),
    "holistic": (
        "Reviews the whole change for missing steps and inconsistent workflows.",
        "Creating a workspace also creates a queue, but deleting it leaves the queue behind.",
    ),
    "impact": (
        "Looks for stale references after a rename or removal across code, tests and docs.",
        "A renamed setting still appears under its old name in an example workflow.",
    ),
    "integration": (
        "Checks that components still exchange compatible data in the right order.",
        "A producer sends a new status before the consumer understands it.",
    ),
    "operational-readiness": (
        "Checks how operators will monitor, roll out and recover from the change.",
        "A failed background job has no alert or recovery instructions.",
    ),
    "performance": (
        "Looks for unnecessary queries, allocations and latency on frequently used paths.",
        "A list page makes another database query for every row.",
    ),
    "policy": (
        "Checks changes to permissions, workflow restrictions and repository safeguards.",
        "A read-only reporting job gains permission to write repository contents.",
    ),
    "privilege-drop-ordering": (
        "Checks whether files created before a privilege change remain usable afterward.",
        "A service account cannot update a cache directory created by root.",
    ),
    "requirements": (
        "Compares the implementation with the issue and PR acceptance criteria.",
        "Export supports the requested CSV format but omits the promised date filter.",
    ),
    "research-validated-assumptions": (
        "Verifies external API or framework behavior that the change depends on.",
        "A retry relies on an SDK guarantee introduced after the pinned version.",
    ),
    "schema-migration": (
        "Checks rollout order, data backfills and rollback safety for schema changes.",
        "A migration requires a value before older rows have been backfilled.",
    ),
    "security": (
        "Checks authorization, input validation, secret exposure, injection, CSRF and replay risks.",
        "A new endpoint returns records from another tenant without checking access.",
    ),
    "test-integrity": (
        "Checks whether tests detect the changed behavior reliably and independently.",
        "A test passes only when an earlier test has populated a shared cache.",
    ),
    "user-journey": (
        "Follows the user through the normal workflow and recovery from errors.",
        "A failed save clears the form and forces the user to start again.",
    ),
}


def lens_help(lens_id: str) -> dict[str, str]:
    """Return display text only. Older or external catalogs may lack a description."""
    if lens_id not in LENS_HELP:
        return {}
    purpose, example = LENS_HELP[lens_id]
    return {"purpose": purpose, "example": example}


# Illustrations for operators, keyed by catalog ID. These never drive detection.
ANALYZER_HELP: dict[str, tuple[str, str, str]] = {
    "actionlint": (
        "Validates GitHub Actions workflow syntax and job dependencies.",
        "A workflow job lists a nonexistent job in needs.",
        "Correct the job ID or remove the stale dependency.",
    ),
    "agentsec": (
        "Checks agent instructions and MCP server definitions for unsafe changes.",
        "An MCP server uses an unpinned package version.",
        "Pin a reviewed version and verify its source.",
    ),
    "antislop": (
        "Spots incomplete or misleading code in a change.",
        "A new function contains only a placeholder implementation.",
        "Implement the promised behavior and test its result.",
    ),
    "ast-grep": (
        "Matches syntax trees against repository rules.",
        "A call uses an API that a project rule prohibits.",
        "Switch to the approved API and check the matching rule.",
    ),
    "bandit": (
        "Checks Python for risky coding patterns.",
        "A TLS request disables certificate verification.",
        "Enable verification and supply the trusted certificate chain.",
    ),
    "basedpyright": (
        "Checks Python types and potentially unsafe operations.",
        "A possibly absent value is used as a list.",
        "Handle None before iterating.",
    ),
    "biome": (
        "Checks web code for correctness and style issues.",
        "An array callback forgets to return a value.",
        "Return the intended value on every path.",
    ),
    "blinter": (
        "Checks Windows batch scripts for scripting mistakes.",
        "A batch command uses an undefined variable.",
        "Initialize the variable before using it.",
    ),
    "brakeman": (
        "Reviews Rails applications for security issues.",
        "A Rails view renders untrusted text as raw HTML.",
        "Use escaped output or a reviewed sanitizer.",
    ),
    "buf": (
        "Checks Protocol Buffers compatibility against a baseline.",
        "A published field changes from a string to an integer.",
        "Keep the original field and introduce a new field number.",
    ),
    "bundler-audit": (
        "Checks locked Ruby gems against security advisories.",
        "Gemfile.lock pins a gem with a published advisory.",
        "Update the gem to a fixed release and refresh the lockfile.",
    ),
    "cargo-audit": (
        "Checks locked Rust dependencies against RustSec advisories.",
        "Cargo.lock includes a vulnerable crate version.",
        "Upgrade the crate or its parent and regenerate the lockfile.",
    ),
    "cargo-deny": (
        "Checks Rust dependencies against project policy.",
        "A new dependency has a license outside the allowed set.",
        "Choose a compliant dependency or request a policy review.",
    ),
    "checkmake": (
        "Checks Makefiles for common build conventions.",
        "A required phony target is missing.",
        "Define the target and list it under .PHONY.",
    ),
    "checkov": (
        "Checks infrastructure definitions against security policies.",
        "A storage bucket allows public access.",
        "Restrict access to the intended identities.",
    ),
    "circleci": (
        "Validates CircleCI pipeline configuration.",
        "A workflow refers to a job that is undefined.",
        "Define the job or correct the reference.",
    ),
    "clang-tidy": (
        "Checks C and C++ source using the build configuration.",
        "A C++ method overrides a base method without override.",
        "Add override and verify the signature matches.",
    ),
    "clippy": (
        "Checks Rust code for mistakes and nonidiomatic constructs.",
        "A clone duplicates a value that can be moved.",
        "Move the value when the original is no longer needed.",
    ),
    "cppcheck": (
        "Finds potential correctness defects in C and C++.",
        "A branch reads an uninitialized local variable.",
        "Assign the variable on every reachable path.",
    ),
    "detekt": (
        "Flags Kotlin maintainability and complexity problems.",
        "A function exceeds the configured complexity limit.",
        "Extract independent decisions into named functions.",
    ),
    "dotenv-linter": (
        "Checks environment file syntax and consistency.",
        "Two entries define the same environment variable.",
        "Keep one authoritative definition.",
    ),
    "ember-template-lint": (
        "Checks Ember templates for markup and accessibility issues.",
        "An image lacks alternative text.",
        "Describe the image or mark it decorative.",
    ),
    "eslint": (
        "Checks JavaScript against configured lint rules.",
        "A variable is referenced outside its scope.",
        "Import it or correct the reference.",
    ),
    "flake8": (
        "Checks Python for common mistakes and style violations.",
        "A module imports a name it never uses.",
        "Remove the unused import.",
    ),
    "fortitude": (
        "Checks Fortran for correctness and portability problems.",
        "A program omits implicit none.",
        "Disable implicit typing and declare variables explicitly.",
    ),
    "gherkin-lint": (
        "Checks Gherkin feature files for specification issues.",
        "Two scenarios share the same name.",
        "Give each scenario a distinct behavioral title.",
    ),
    "golangci-lint": (
        "Runs configured Go linters together.",
        "A function discards a returned error.",
        "Check the error and handle or return it.",
    ),
    "govulncheck": (
        "Identifies known vulnerabilities affecting Go code.",
        "The call graph reaches an affected dependency function.",
        "Upgrade the module to a fixed version and retest.",
    ),
    "hadolint": (
        "Checks Dockerfile instructions and embedded shell commands.",
        "A base image uses the floating latest tag.",
        "Pin a reviewed version or digest.",
    ),
    "htmlhint": (
        "Checks HTML markup against configured rules.",
        "Two elements share the same ID.",
        "Assign unique IDs and update their references.",
    ),
    "infer": (
        "Analyzes compiled code for defects across execution paths.",
        "A return path leaves a file handle open.",
        "Ensure cleanup runs on every exit.",
    ),
    "jscpd": (
        "Finds duplicated blocks of source code.",
        "Two handlers repeat the same validation block.",
        "Extract shared validation if both callers need identical behavior.",
    ),
    "knip": (
        "Finds unused project files, exports and dependencies.",
        "A package is listed but never imported.",
        "Check dynamic entry points before removing the dependency.",
    ),
    "languagetool": (
        "Checks prose for grammar and spelling errors.",
        "A sentence repeats an article.",
        "Remove the repeated word and reread the sentence.",
    ),
    "luacheck": (
        "Checks Lua for scope and variable mistakes.",
        "A misspelled assignment creates an unintended global.",
        "Correct the name and declare the variable local.",
    ),
    "markdownlint": (
        "Checks Markdown structure and formatting.",
        "A heading skips from level one to level three.",
        "Use the next heading level to preserve the outline.",
    ),
    "mypy": (
        "Checks Python code against type annotations.",
        "A function promises an integer but returns text.",
        "Return an integer or correct the declared contract.",
    ),
    "oasdiff": (
        "Checks OpenAPI changes for broken client contracts.",
        "A request now requires a previously optional property.",
        "Keep it optional or introduce a versioned endpoint.",
    ),
    "opengrep": (
        "Matches source code against configured security patterns.",
        "A rule flags dynamic evaluation of text.",
        "Replace evaluation with a parser for the expected data.",
    ),
    "osv-scanner": (
        "Matches dependency versions to known vulnerability records.",
        "A lockfile contains a package affected by an OSV advisory.",
        "Upgrade to a fixed release and refresh dependency locks.",
    ),
    "oxlint": (
        "Checks JavaScript and TypeScript for common defects.",
        "A condition compares a value directly with NaN.",
        "Use Number.isNaN to check the value.",
    ),
    "phpcs": (
        "Checks PHP code against a coding standard.",
        "Method indentation violates the selected standard.",
        "Align the method with the configured indentation rules.",
    ),
    "phpmd": (
        "Checks PHP design, complexity and unused code.",
        "A method has too many decision paths.",
        "Split the method into smaller operations.",
    ),
    "phpstan": (
        "Checks PHP types and member access.",
        "A method is called on a nullable object.",
        "Handle the null case before the call.",
    ),
    "pmd": (
        "Checks source code against maintainability and error rules.",
        "A catch block silently discards an exception.",
        "Handle the failure or propagate it to the caller.",
    ),
    "presidio": (
        "Identifies possible personal information in text.",
        "A fixture contains a real email address.",
        "Replace personal data with synthetic examples.",
    ),
    "prisma-lint": (
        "Checks Prisma schemas against project conventions.",
        "A model lacks a required createdAt field.",
        "Add the field and prepare the corresponding migration.",
    ),
    "psscriptanalyzer": (
        "Checks PowerShell scripts for maintainability and safety.",
        "A function name uses an unapproved verb.",
        "Rename it with an approved verb and update callers.",
    ),
    "pylint": (
        "Checks Python structure, naming and correctness.",
        "A method references a nonexistent instance attribute.",
        "Fix the spelling or initialize the attribute.",
    ),
    "pyright": (
        "Checks Python types and argument compatibility.",
        "A string is passed to a parameter that requires an integer.",
        "Validate and convert the input before calling.",
    ),
    "regal": (
        "Checks Rego policies for mistakes and maintainability.",
        "A policy imports a module it never uses.",
        "Remove the import and rerun policy tests.",
    ),
    "rubocop": (
        "Checks Ruby code for style and likely errors.",
        "An assignment appears where a comparison was intended.",
        "Use equality for comparison or separate the assignment.",
    ),
    "ruff": (
        "Checks Python code against configured lint rules.",
        "A local variable is assigned but never read.",
        "Remove the assignment while preserving any required side effects.",
    ),
    "self-silencing": (
        "Flags changes that weaken automated review checks.",
        "A change adds a blanket lint suppression.",
        "Fix the underlying finding or justify a narrow exception.",
    ),
    "semgrep": (
        "Checks code against security and correctness patterns.",
        "A Python function evaluates text as code.",
        "Parse the expected data format explicitly.",
    ),
    "shellcheck": (
        "Checks shell scripts for quoting and expansion mistakes.",
        "An unquoted path splits into several arguments.",
        "Double-quote the variable expansion.",
    ),
    "shopify-theme-check": (
        "Checks Shopify themes for Liquid and theme issues.",
        "A Liquid template refers to a missing snippet.",
        "Restore the snippet or correct the render target.",
    ),
    "smarty-lint": (
        "Checks Smarty template syntax.",
        "A conditional block lacks a closing tag.",
        "Close the block and validate the template.",
    ),
    "sqlfluff": (
        "Checks SQL syntax and style for the configured dialect.",
        "A query mixes keyword capitalization styles.",
        "Apply the configured capitalization consistently.",
    ),
    "squawk": (
        "Checks PostgreSQL migrations for risky locking behavior.",
        "Adding a constraint immediately scans a large table.",
        "Add the constraint as NOT VALID and validate it separately.",
    ),
    "stylelint": (
        "Checks stylesheets for mistakes and conflicting declarations.",
        "A rule declares the same property twice.",
        "Remove the redundant declaration after checking fallbacks.",
    ),
    "swiftlint": (
        "Checks Swift code for risky practices and style issues.",
        "A force unwrap assumes an optional is present.",
        "Use optional binding and handle the missing value.",
    ),
    "tflint": (
        "Checks Terraform configuration for mistakes and unused declarations.",
        "A declared input variable is never referenced.",
        "Use the variable or remove the unused declaration.",
    ),
    "trivy": (
        "Checks filesystem dependencies for published vulnerabilities.",
        "A package version matches a vulnerability advisory.",
        "Upgrade the affected package and rebuild the artifact.",
    ),
    "trufflehog": (
        "Looks for potential credentials in files without verifying them.",
        "A configuration file appears to contain a private token.",
        "Revoke any exposed token and move credentials to a secret store.",
    ),
    "tsc": (
        "Checks TypeScript compilation without emitting files.",
        "An object omits a required interface property.",
        "Supply the property or correct the interface.",
    ),
    "typos": (
        "Finds likely spelling errors in source and documentation.",
        "A comment spells address as adress.",
        "Correct the spelling or allow a verified project term.",
    ),
    "vulture": (
        "Finds potentially unused Python code.",
        "A helper has no detected callers.",
        "Check dynamic uses before removing the helper.",
    ),
    "yamllint": (
        "Checks YAML syntax and formatting.",
        "A mapping contains the same key twice.",
        "Merge the entries into a single unambiguous key.",
    ),
    "zizmor": (
        "Reviews GitHub Actions workflows and actions for security risks.",
        "A workflow grants broad write permissions to every job.",
        "Grant only the permissions each job needs.",
    ),
}
