Retirement update, 5 October 2026: cropmodelcalibrator has since been removed
from the active workspace. The shim checks below record the earlier stage.
Current ownership and recovery details are in ../cropmodel_calibration/RETIREMENT.md.

# Independent stack verification — 5 October 2026

The local consolidation is complete. cropmodel_calibration owns the inherited
DSSAT calibration framework and the former cropmodelcalibrator APSIM adapter.
cropmodel_data and cropmodel_runtime own their implementations and small committed
regression fixtures. Python distributions and native R packages need no old
DSSAT-named packages or repositories. The original repositories remain intact.
The retired cropmodelcalibrator name is an optional compatibility shim.

## Verification environment

macOS ARM64, Python 3.11.15 in a fresh isolated environment, independently
installed native R packages in a temporary library. NumPy 2.2.6 uses the OpenBLAS
wheel to avoid the known Accelerate warnings on this machine. Ordinary third-party
packages and explicit model executables remain dependencies.

## Completed checks

| Check | Result |
| --- | --- |
| cropmodel_data exact pre-push gate | 157 passed, 1 skipped, 3 deselected |
| cropmodel_runtime exact pre-push gate | 71 passed |
| cropmodel_calibration exact pre-push gate | 239 passed, 13 skipped, 4 deselected |
| cropmodel_workflows exact pre-push gate | 76 passed |
| Native R data suite | 374 assertions passed; 1 live-provider test skipped |
| Native R runtime suite | 171 assertions passed |
| Native R calibration suite | 605 assertions passed; 2 platform/mock tests skipped |
| Deprecated Python namespace | 5 compatibility tests passed |
| Deprecated R namespace | Installed and delegated calibration/ APSIM functions verified |
| Clean Python wheel build/install | All 3 packages installed from isolated copied sources |
| Inherited public inventory | 56 data, 3 runtime and 51 calibration modules verified, no optional import skips |
| Forbidden imports | Old DSSAT/extension imports explicitly blocked during wheel/public API checks |
| Dependency layering | Data verified with runtime/calibration imports blocked; runtime verified with calibration imports blocked |
| Installed R/Python task bridge | Execution, calibration, score, cache replay and failed tasks passed |
| Native DSSAT adapter | Exact match to direct model execution, 6 yield records |
| Native APSIM calibration adapters | Python/R 1,102 records match baseline; recovered synthetic RUE=1.5; cached replay passed |
| Full operational APSIM suite | All 11 checks passed: baseline, native adapters, grid, edges, crash, continuous, calibration, phenology, R preparation, R baseline, R grid |
| Workflow configuration | YAML valid; per-job checkout coverage and duplicate-path checks pass |
| Fixed-width fixtures/templates | 21 inherited regression fixtures and all bundled model templates unchanged byte for byte |
| Dependency metadata | pip check passed; no old package dependencies |

The workflow regression check catches missing checkouts in a second job, found
and repaired in the scheduled integration workflow. The offline lanes retain
Linux PR gates, separate macOS/Windows jobs, pinned actions, Python 3.11/R 4.3,
and always-uploaded test logs. Live providers and real-model runs have separate
scheduled/manual lanes.

## Scope and limits

The model calibration observations used here are synthetic integration fixtures,
not independent field validation. Numerical stochastic parity remains statistical.
Inherited EnKF and forcing assimilation remain uncoupled prototypes. Third-party
GIS warnings and one surrogate convergence warning did not fail offline checks.
Native model validation was performed on macOS; configured Linux/Windows CI has
not run remotely for this local change.

Model binaries, complete study data and study-specific templates remain explicit
inputs. Small default templates are bundled by cropmodel_runtime in both Python
and R; lookup no longer requires the DSSAT tutorial repository. Migrated study
drivers reference the new providers and calibration paths; historical data CSV
filenames are retained.

No commit, push, remote rename, repository publication or old repository deletion
was performed. The new repositories must be published and given cross-repository
read access before GitHub CI can resolve their checkout steps; until then the
original 404 condition remains possible remotely.

Detailed local logs and model JSON reports are under the ignored directory
[validation/independence-20261005](validation/independence-20261005).
Reproduce the offline gates with scripts/validate_workspace.py, public/wheel
checks with scripts/check_public_api.py and scripts/check_wheels.py, R suites
with each package's run_r_tests.R, and models with scripts/validate_all_apsim.py
and scripts/validate_dssat.py. Use the installer in this repository first.
