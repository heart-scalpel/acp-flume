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

SLUICE ?= ../sluice/packages/sluice
GATEWAY = uv run --locked --with "$(SLUICE)"

.PHONY: verify-sluice
verify-sluice:
	$(GATEWAY) python -m mypy --follow-untyped-imports src/acp_flume/sluice.py integration
	$(GATEWAY) integration/run-sluice

.PHONY: verify-live
verify-live:
	$(GATEWAY) integration/run-sluice integration/live_insights.py
