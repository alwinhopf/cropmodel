#!/usr/bin/env bash
set -euo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
for package in packages/cropmodel_data packages/cropmodel_runtime packages/cropmodel_calibration workflows workflows/gridded; do
  bash "$package/scripts/pre-push.sh"
done
