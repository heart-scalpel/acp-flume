.PHONY: verify typecheck lint build test

verify: typecheck lint build test

typecheck:
	uv run --locked mypy $(filter-out src/acp_flume/sluice.py,$(wildcard src/acp_flume/*.py)) tests examples

lint:
	uv run --locked ruff check .
	uv run --locked ruff format --check .

build:
	uv build --no-sources

test:
	uv run --locked pytest

.PHONY: verify-sluice
verify-sluice:
	uv run --locked python -m mypy --follow-untyped-imports src/acp_flume/sluice.py integration
	uv run --locked integration/run-sluice

.PHONY: verify-live
verify-live:
	uv run --locked integration/run-sluice integration/live_insights.py
