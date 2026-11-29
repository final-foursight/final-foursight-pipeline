.PHONY: help sync lint format typecheck arch unittest live security lockfile check

# Packages that have code today. Add each new package here as it is created.
PACKAGES := schemas data storage

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "%-12s %s\n", $$1, $$2}'

sync: ## Install every workspace package and the dev tools
	uv sync

lint: ## Ruff lint and format check
	uv run ruff check .
	uv run ruff format --check .

format: ## Apply ruff fixes and formatting
	uv run ruff check --fix .
	uv run ruff format .

typecheck: ## Strict mypy, one run per package with its own config
	@for pkg in $(PACKAGES); do \
		echo "mypy: $$pkg"; \
		uv run mypy --config-file packages/$$pkg/pyproject.toml packages/$$pkg/src packages/$$pkg/test || exit 1; \
	done

arch: ## Check the package import rules
	uv run lint-imports

unittest: ## Fast unit tests with coverage, no network
	uv run pytest --cov --cov-report=term-missing --cov-report=xml

live: ## Live smoke tests that hit real sources, run manually
	uv run pytest $(wildcard packages/*/test/smoke) -m live -v

security: ## Static security scan and dependency audit
	uv run bandit -q -r $(wildcard packages/*/src)
	uv run pip-audit

lockfile: ## Fail if uv.lock is out of date
	uv lock --check

check: lint typecheck arch unittest lockfile ## Everything CI runs on every PR except security
