.PHONY: verify lock-check format-check lint typecheck contracts test format

verify: lock-check format-check lint typecheck contracts test

lock-check:
	uv lock --check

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
