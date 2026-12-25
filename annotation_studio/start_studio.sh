#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-${REPO_ROOT}/.venv/bin/python}"

if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="$(command -v python3)"
fi

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8765}"

echo "[LaparoLabel Studio] Starting server at http://${HOST}:${PORT}"
echo "[LaparoLabel Studio] Tip: Set HOST=0.0.0.0 to allow LAN access for doctors."
exec "${PYTHON_BIN}" "${SCRIPT_DIR}/server.py" --host "${HOST}" --port "${PORT}" "$@"
