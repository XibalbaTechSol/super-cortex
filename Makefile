.PHONY: help setup test check doctor viewer check-pins lint

help: ## Show available targets
	@grep -E '^[a-zA-Z-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-10s %s\n", $$1, $$2}'

setup: ## Install dependencies (uv sync)
	uv sync

test: ## Run the test suite
	uv run pytest -q

lint: ## Run Ruff (config: ruff.toml)
	uv run ruff check .

check: lint test ## CI-equivalent gate (lint + tests)

doctor: ## Verify backend connectivity and chain integrity
	uv run super-cortex doctor

viewer: ## Launch the 3D Studio UI on http://127.0.0.1:4174
	uv run super-cortex viewer --port 4174

check-pins: ## Verify shared dependency pins agree across this repo
	python3 scripts/check_pins.py
