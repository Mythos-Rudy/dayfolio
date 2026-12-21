#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="${CALENDAR_PYTHON:-}"

if [ -z "$PYTHON_BIN" ]; then
  for candidate in \
    "$(command -v python3.12 2>/dev/null || true)" \
    "$(command -v python3.11 2>/dev/null || true)" \
    "$(command -v python3 2>/dev/null || true)"; do
    if [ -n "$candidate" ] && [ -x "$candidate" ]; then
      PYTHON_BIN="$candidate"
      break
    fi
  done
fi

# Fallback to uv-managed Python 3.12 if installed in $HOME
if [ -z "$PYTHON_BIN" ] || ! "$PYTHON_BIN" -c "import zoneinfo" >/dev/null 2>&1; then
  for uv_py in "$HOME"/.local/share/uv/python/cpython-3.12*/bin/python3.12 "$HOME"/.local/share/uv/python/cpython-3.13*/bin/python3.13; do
    if [ -x "$uv_py" ]; then
      PYTHON_BIN="$uv_py"
      break
    fi
  done
fi

if [ -z "$PYTHON_BIN" ]; then
  echo "未找到可用的 Python 3 解释器（推荐 Python 3.11+）" >&2
  exit 1
fi

exec "$PYTHON_BIN" -m backend.server
