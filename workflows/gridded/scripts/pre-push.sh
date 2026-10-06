#!/usr/bin/env bash
set -euo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="$(command -v python || command -v python3)"
"$PYTHON_BIN" -m pytest tests -m 'not integration and not slow' -q --tb=short --junit-xml=test-results.xml 2>&1 | tee fast-tests.log
