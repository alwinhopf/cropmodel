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
match across all 38 result columns. See [FEATURE_AUDIT.md](../history/FEATURE_AUDIT.md) for
the latest checks, scope and limits.

## CI behavior audit — 7 October 2026

Audited the pending changes against `b934720` from a clean source snapshot and a
fresh Python 3.11.15 environment. Local R is 4.5.3; hosted jobs use R 4.3.

- Exact root CI gate: **654 passed**, 14 skipped, 21 deselected across all five suites.
- Fresh local R installations: all three native suites and the installed R/Python
  execution, cache, scoring, calibration and error contracts passed.
- All three isolated wheels passed; all 110 public modules loaded without optional
  import skips. `pip check` found no dependency conflicts.
- `actionlint` 1.7.12 accepted both workflows, including their expressions and shells.
- Seven CI regressions passed: nested Git attribute precedence, enforced installed
  RcppParallel version, and five actual workflow commands with injected failures.
  The command checks verified nonzero exit status, preserved logs and artifact coverage.
- The R matrix now runs those regressions explicitly after R setup so the R check
  cannot silently skip because the Python-only lane lacks R.
- The actual macOS 6.2.1 binary was replaced by the CI dependency script with 5.1.10;
  the archived sensitivity/dtwclust binaries then loaded. This reproduction used
  local R 4.5.3 with the R 4.3 branch selected, not a hosted R 4.3 runner.

The live-provider lane selects three CHIRPS/NASA POWER tests; Earth Engine needs
its optional package and authentication. Live downloads and the real APSIM suite
were inspected but not executed in this audit. No integration workflow appeared
in the latest 100 hosted runs. Latest hosted main at `b934720` still has the two
known platform failures; pending changes need a new hosted run after publication.
Local logs, JUnit reports and the audit summary are under
`validation/ci-audit-20261007/` (ignored generated artifacts).

## CI failure review — 12 October 2026

- Scheduled integration run [38288178272](https://github.com/alwinhopf/cropmodel/actions/runs/38288178272)
  used `build/monorepo` at `abda834`. Live providers passed. The real-APSIM lane
  failed before model execution because `dependencies: 'true'` was interpolated
  into R, raising `object 'true' not found`. Repository-index HTTP 404 diagnostics
  also appeared, but were not the terminating error.
- `main` at `08dbe37` already contains `dependencies: 'TRUE'` in both workflows.
  The remote default remains `build/monorepo` at the older commit. Scheduled runs
  need the corrected code on the default branch (or a deliberate default-branch
  change to `main`); rerunning `abda834` cannot apply the existing correction.
- Check run [37586881362](https://github.com/alwinhopf/cropmodel/actions/runs/37586881362)
  passed every job except Windows language parity. Its RcppParallel regression
  crashed Rscript with exit 3221225477 while passing multiline code through `-e`.
  The regression now writes a temporary R script, retains the offline mocked
  installation/version assertions, and includes stdout/stderr on failure.
- Added checks that both dependency inputs are strings and evaluate to R `TRUE`.
  Windows shell checks now skip when Git Bash is unavailable instead of launching
  the unrelated WSL shim.
- Local Windows validation with R 4.5.2: four focused checks passed using committed
  fixture bytes; five Git Bash checks skipped because Git Bash is unavailable.
  The existing working-copy fixture hash check fails on local fixture bytes;
  the same check passes with the committed files. No fixtures were rewritten.

No commits, pushes or default-branch changes were made. Hosted R 4.3 confirmation
and real APSIM execution remain pending after publication. These are CI-tooling
changes only; there is no change to the public R/Python model APIs.

## Gridded CI follow-up — 13 October 2026

Reviewed all six failed jobs in [run 38301701224](https://github.com/alwinhopf/cropmodel/actions/runs/38301701224)
at `72bcf23`. The earlier CI platform regressions passed on every R platform.
The remaining failures were in the gridded test harness:

- Plotting tests omitted `gridfile`, now required by the single-point map guard.
  Both language tests now supply actual point rows and check that two-point maps
  render with available, missing, unreadable and existing-point backdrops, while
  one-point runs produce no map.
- PRISM dispatch tests omitted the radiation method and point chunk size. Both
  twins now verify defaults and explicit overrides for both backends. Cache paths
  are compared as paths, allowing R and Python's different Windows separators.
- Windows cache-binding tests passed multiline R code via `-e`, producing invalid
  JSON output. PRISM and cache-binding tests now run temporary R script files.

The original focused suite reproduced all 12 failures locally before the fixes.
After the fixes, the full offline gridded command passed on Windows with Python
3.14 and R 4.5.2: **43 passed, 2 skipped, 14 deselected**. The two skips require an
installed `cropmodeldata` R package; all changed R/Python checks ran and passed.
`git diff --check` passed. The JUnit report is `workflows/gridded/test-results.xml`
(ignored generated output).

Changes are limited to tests and documentation on `fix/gridded-ci-72bcf23`.
No commit or push was made. Hosted Python 3.11 / R 4.3 confirmation remains pending.

## Audit packaging follow-up — 16 October 2026

The external audit's proposed fixes were checked against the current checkout.
The data R package now declares R >= 4.1.0; runtime excludes DSSAT's `write_wth`
import while preserving the selected cropmodeldata writer. The roxygen source
matches that namespace change. SoilGrids north-up VRT bounds use direct affine
coefficients, retaining Affine 2/3 compatibility without deprecated multiplication.
R cache acquisition shares this Python implementation; native R extraction is
unchanged. Calibration exports remain intact because attachment masking is not
the same as conflicting namespace imports and some interfaces differ.

The three local calibration fixtures (`sample.CUL`, `sample.ECO`, `PlantGro.OUT`)
were restored to exact HEAD bytes only after verifying that CRLF line endings
were their sole difference. Expected hashes and fixed-width columns were not
changed. The test/library-path guidance now explains the supported runners,
marker differences and preservation of existing R library paths. Generated
`.r-library/` installations are ignored.

Local checks use Python 3.12 and R 4.5.2 on Windows:

- Offline Python suites: data 288 passed/1 skipped; runtime 90/2;
  calibration 272/13; workflows 79/5; gridded 43/2. Total: 772 passed,
  23 skipped, zero failures. The formerly failing Windows fixture-hash
  regression passed. Five workflow skips require unavailable Git Bash.
- SoilGrids cache suite: 9 passed with installed Affine 3.0.1 and separately
  with Affine 2.4.0 installed into an isolated test directory. A non-unit,
  translated-grid bounds regression treats pending deprecations as errors.
- Data R source build passed without the undeclared native-pipe dependency
  warning. Data/runtime source installs passed; runtime namespace loading with
  warnings treated as errors passed and its imported writer was checked against
  `cropmodeldata::write_wth`.
- All three installed native R suites passed: JUnit records 730 data cases
  (1 skipped), 189 runtime cases, and 638 calibration cases (4 skipped), with
  zero failures/errors. These are testthat reporter cases, not provider coverage.
- Three isolated Python wheels built and passed namespace/public API checks
  without legacy sibling imports or skipped optional module imports.

The Python offline gates are invoked with the same package directories, pytest
selections and JUnit outputs as `scripts/pre-push.sh`, through PowerShell because
Git Bash is unavailable. Logs/XML remain ignored alongside their package suites;
additional build/compatibility logs are under `validation/audit-fixes/`.
Rasterio-origin deprecations and local R locale/package-build warnings remain.
These checks do not establish full provider parity, live-model scientific
validity, or hosted Python 3.11/R 4.3 success. No commit or push was made.

## Windows optional R sampling parity — 17 October 2026

Reviewed [run 39002351407](https://github.com/alwinhopf/cropmodel/actions/runs/39002351407)
at `d90e379`. Only `platform-compat (windows-latest)` failed. The runner's
incidental R 4.6.1 installation lacked `sf`, but the sampling test checked only
for an Rscript executable. All three dedicated language-parity jobs succeeded.

The sampling test now uses shared executable discovery and probes `sf`, `terra`
and `jsonlite` through a saved R script. Missing optional dependencies cause a
clear skip in Python-only runs. Dedicated language-parity jobs set
`CROPMODEL_REQUIRE_R_PARITY=1` and explicitly run the sampling suite on all three
platforms, writing an additional JUnit report. Missing dependencies fail those
jobs; unexpected probe failures remain failures in every mode. Regression cases
cover missing R, missing packages, ready dependencies and unexpected errors in
both optional and required modes.

Local Windows checks with Python 3.12/R 4.5.2:

- The original failure reproduced with isolated R user/site libraries.
- With the fix, the sampling suite passed 13 tests and skipped the native grid
  comparison in that same environment, naming the unavailable packages.
- The complete runtime Python suite in that restricted R environment passed
  97 tests with 3 skips, reproducing the Python-only Windows lane successfully.
- Required mode with those libraries failed explicitly, as intended; this is a
  negative control confirming that CI cannot silently lose required coverage.
- With normal R libraries and required mode enabled, the full runtime Python
  suite passed 98 tests with 2 unrelated skips; its installed native R suite
  passed as well.
- Existing CI platform regressions passed 4 tests with 5 Git Bash checks skipped
  because Git Bash is unavailable locally. Bioenergy's dependency-pin checks
  passed all 4 tests.
- All three isolated Python wheels built and passed namespace/public API checks.

No package implementation, API or version changed, so existing immutable pins
in MILP, tutorial and Bioenergy remain appropriate. Their earlier local fixes
are preserved. Probe logs and test XML are under
`validation/windows-r-parity-20261017/` (ignored). Hosted confirmation awaits
publication; no commit or push was made.
