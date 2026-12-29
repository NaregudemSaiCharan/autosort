#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="$(command -v python3)"

PYTHONPATH="${PROJECT_DIR}/src" exec "${PYTHON_BIN}" -m download_sorter enable "$@"
