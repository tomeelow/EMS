.PHONY: verify format-check lint typecheck contracts test format

verify: format-check lint typecheck contracts test

format-check:
	uv run ruff format --check .

lint:
	uv run ruff check .

typecheck:
	uv run pyright

contracts:
	uv run lint-imports

test:
	uv run pytest

format:
	uv run ruff format .
	uv run ruff check --fix .
