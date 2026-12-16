.PHONY: verify typecheck lint build test

verify: typecheck lint build test

typecheck:
	uv run --locked mypy src tests

lint:
	uv run --locked ruff check .
	uv run --locked ruff format --check .

build:
	uv build --no-sources

test:
	uv run --locked pytest
