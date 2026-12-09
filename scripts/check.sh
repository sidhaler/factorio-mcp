#!/usr/bin/env bash
# Quality gate: every check must pass before a commit.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

stylua --check mod
selene --config mod/selene.toml mod/mcp-advisor
luajit mod/tests/run.lua

cd "$REPO_ROOT/bridge"
uv run ruff check
uv run ruff format --check
uv run mypy --strict src
uv run pytest -m "not integration"
uv run pip-audit
