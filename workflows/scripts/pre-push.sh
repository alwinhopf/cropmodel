#!/usr/bin/env bash
set -euo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="$(command -v python || command -v python3)"
"$PYTHON_BIN" -m pytest tests cloud/tests -q -m "not slow and not integration" --junit-xml=test-results.xml 2>&1 | tee fast-tests.log
