# Local validation — 5 October 2026

Completed on macOS ARM64 with a fresh Python 3.11 environment and newly installed
native R packages (local R 4.5.3; CI specifies R 4.3). Every Python package imported
from this monorepo. No former DSSAT Python or R package was required.

| Check | Result |
|---|---|
| Exact root offline CI gate | 542 passed, 14 skipped, 7 live tests deselected |
| Python data/runtime/calibration/workflows | 157 / 71 / 239 / 75 passed |
| Native R data/runtime/calibration | 374 / 171 / 605 assertions passed; 3 optional skips |
| Installed R/Python contracts | Passed execution, cache, scoring, calibration and failure contracts |
| Isolated wheel builds/installations | All three passed, including 110 public modules; old imports blocked |
| Real APSIM operational suite | All 11 checks passed, including grids, failures, continuous runs, calibration, phenology and R bridges |
| Real DSSAT comparison | 1,566 parsed records exactly matched the native adapter; six yield outputs verified |
| Migration integrity | 95 original fixed-width files byte-identical; four source-history bundles verified |

Cultivar, ecotype and species writer regression fixtures are now committed test
inputs, with their original hashes recorded in tests/fixtures/genotype/PROVENANCE.json.
These nine checks previously needed a neighboring DSSAT installation. Remaining
skips concern optional live/user study inputs. Third-party GIS deprecation warnings
and one Gaussian-process convergence warning occurred without test failures.

The fresh Python environment is /tmp/cropmodel-monorepo-venv; native R packages are
in /tmp/cropmodel-monorepo-r. Local logs and model/bridge JSON reports are retained
under validation/local-20261005 (ignored generated artifacts).

APSIM used the existing user-provided model cache. DSSAT used the user-provided
4.8.5.017 prerelease executable; neither is redistributed. Integration observations
are synthetic and verify software behavior, not scientific calibration accuracy.
Live provider downloads and GitHub-hosted Linux/Windows CI were not run locally.
The unified CI definitions and portability checks are in place; remote results
will require publishing this repository, which was not requested.

Reproduce the offline gate after installing with workflows/scripts/install_local.py
--dev and activating its environment: bash scripts/pre-push.sh. Native R suites use
each package's run_r_tests.R; the workflows scripts reproduce installed bridges,
clean wheels and model checks with explicit model paths.

## Follow-up feature audit

The direct legacy comparison identified and restored the full gridded drivers and
helpers. The expanded gate now passes 573 Python tests; both complete DSSAT twins
match across all 38 result columns. See [FEATURE_AUDIT.md](FEATURE_AUDIT.md) for
the latest checks, scope and limits.
