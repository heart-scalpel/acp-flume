.PHONY: verify typecheck lint build test

verify: typecheck lint build test

typecheck:
	uv run --locked mypy src/acp_flume/__init__.py tests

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
