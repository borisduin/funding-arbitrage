#!/usr/bin/env bash
# Local CI runner for funding-arbitrage. Mirrors .github/workflows/ci.yml
# so you can verify CI locally before pushing.
#
# IMPORTANT: assumes Docker is available and the project's docker compose
# stack can run. Run from the project root:
#
#   bash backend/scripts/ci.sh           # full run (lint + test + docker build)
#   bash backend/scripts/ci.sh fast      # skip docker build (faster)
#   bash backend/scripts/ci.sh fix       # apply --fix to auto-repair lint issues
#
# Key design: auto-fix tools (ruff --fix, black, etc.) run with a BIND-MOUNT
# so changes persist on the host. Without the mount (default docker compose
# run --rm behaviour), fixes are made inside an ephemeral container that
# dies immediately, losing every change. The fix is:
#
#   docker compose run --rm \
#     -v "$(pwd)":/app \      <- bind-mount backend/ into the container
#     backend ruff check --fix app/ tests/
#
# Working directory is reused via -w /app so ruff's relative paths align
# with what on-disk paths look like.
#
# Exits non-zero on any failure. Prints a summary at the end.

set -uo pipefail   # NOTE - not -e, because we want to continue on failures
                   # so the summary at the end reports everything.

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$PROJECT_ROOT"

MODE="${1:-full}"
FAIL=0

step() { printf "\n\033[1;36m==> %s\033[0m\n" "$1"; }
ok()   { printf "    \033[32m✓ %s\033[0m\n" "$1"; }
fail() { printf "    \033[31m✗ %s\033[0m\n" "$1"; FAIL=1; }
warn() { printf "    \033[33m! %s\033[0m\n" "$1"; }

# --------------------------------------------------------------------------
# Lint (ruff)
# --------------------------------------------------------------------------
# The bind-mount (-v "$(pwd)":/app) makes ruff's mutations persist on the
# host filesystem. Without this, --fix is useless inside docker compose run
# --rm because the container is destroyed immediately after.
#
# PYTHONDONTWRITEBYTECODE=1 keeps .pyc caches out of the bind-mount.
# PYTHONUSERBASE=/tmp/ruff-user isolates the pip install from the image.
# --------------------------------------------------------------------------
RUFF_FLAGS="--output-format=concise"
case "$MODE" in
  fix) RUFF_FLAGS="--fix $RUFF_FLAGS" ;;
esac

step "Backend lint (ruff${MODE:+ [$MODE mode]})"
if docker compose run --rm \
    -e PYTHONDONTWRITEBYTECODE=1 \
    -e PYTHONUSERBASE=/tmp/ruff-user \
    -v "$PROJECT_ROOT/backend":/app \
    -w /app \
    backend sh -c "pip install -q --user ruff==0.7.4 && ruff check $RUFF_FLAGS app/ tests/" 2>&1 | tail -40; then
  ok "ruff clean"
else
  fail "ruff found issues"
fi

# --------------------------------------------------------------------------
# Pytest (unit, with coverage)
# --------------------------------------------------------------------------
# NOTE - pytest does NOT mutate source files, so bind-mount is unnecessary
# here. But we still use docker compose run --rm to ensure a clean env and
# matching Python version (3.11, per Dockerfile).
# --------------------------------------------------------------------------
step "Pytest (unit, with coverage)"
if docker compose run --rm backend sh -c \
    "pip install -q pytest pytest-asyncio pytest-cov aiosqlite && \
     APP_ENV=ci DRY_RUN=true python -m pytest tests/ -q --tb=line \
       --cov=app --cov-report=term-missing" 2>&1 | tail -50; then
  ok "pytest passed"
else
  fail "pytest failed"
fi

# --------------------------------------------------------------------------
# Docker image build (smoke test)
# --------------------------------------------------------------------------
if [ "$MODE" != "fast" ] && [ "$MODE" != "fix" ]; then
  step "Docker image build (smoke test)"
  if docker compose build backend 2>&1 | tail -10; then
    ok "image built"
  else
    fail "docker build failed"
  fi
else
  warn "skipping docker build in '$MODE' mode"
fi

# --------------------------------------------------------------------------
# Summary
# --------------------------------------------------------------------------
step "Summary"
if [ $FAIL -eq 0 ]; then
  echo "✅ CI passed locally"
  exit 0
else
  echo "❌ CI failed locally"
  exit 1
fi
