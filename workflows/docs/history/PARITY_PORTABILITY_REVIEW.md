# Crop-model migration: feature parity and portability review

**Historical review:** the seven defects below were subsequently addressed. See
[the fix and validation report](FIXES_20260908.md) for current status, including
the remaining Windows validation limitation and simplified dependency policy.

Reviewed 8 September 2026 on macOS 26.6.2, Apple Silicon, Python 3.11.15 and R 4.5.3. This is a review of the four supplied local folders and the current sibling DSSAT implementations. The four new folders do not currently have Git histories/remotes locally.

**Verdict: the preserved DSSAT engine and calibration implementations retain source parity, but the four-package migration is not a feature-complete replacement for the DSSAT stack. Covered local execution paths work; there are reproducible correctness and installation defects, and Windows execution is not validated.**

## Feature parity

| Area | What survives | What is missing from the new shared interface |
|---|---|---|
| dssatengine → cropmodel_runtime | All 3 Python and 3 native R source files are byte-identical. Existing grid generation, master/nested grids, batch/treatment/sequence support and parsers remain accessible through the legacy dssatengine namespace. | The cropmodel_runtime namespace exposes task execution, adapters and caching, rather than a replacement for all legacy grid/pipeline APIs. DSSAT parameter editing through the new adapter only supports cultivar and ecotype targets. |
| dssatcalibrator → cropmodel_calibration | All 48 Python and 22 native R source files are byte-identical. Existing samplers, Bayesian engines, sensitivity, multiobjective calibration, pooling, diagnostics, observation handling, assimilation/nowcast functionality and writers retain their original capabilities and limitations. | The new shared calibrate function supports LHS and differential evolution, standardized weighted RMSE, and site holdout. The rest of the preserved calibration framework is not wired through this shared APSIM/DSSAT API. Species, management, weather and soil editing require the legacy DSSAT path. |
| dssatutils → cropmodel_data | New NASA POWER and SoilGrids providers, weather writers, soil-layer validation/conversion and APSIM input staging exist. SoilGrids still imports a dssatutils pedotransfer helper. | This is not a replacement for dssatutils: the predecessor exports 27 weather and 20 soil process_* entrypoints, plus repair, validation, credentials and configuration utilities. These are not migrated into the new data API. There is no corresponding cropmodel_data R package/bridge. Soil conversion does not supply a complete DSSAT .SOL or all APSIM initial conditions/chemistry/management. |
| Gridded Run Tutorial and study drivers → cropmodel_workflows | Native-model examples and validation scripts exercise shared task execution and a supplied four-cell APSIM scenario. Legacy grid utilities remain in the runtime's dssatengine namespace. | No equivalent end-to-end tutorial driver/configuration layer, cropland masking workflow, broad provider selection/recovery pipeline, MPI/SLURM execution, streaming/scratch workflow or mapping/postprocessing application is supplied. Existing tutorial, input-comparison, subfield and LCA/TEA code has not been rewired to the new shared namespaces. |
| R/Python contract | Native legacy DSSAT sources remain matched. New R runtime/calibration packages delegate to Python, and installed-package bridge execution was tested. | The shared APSIM R API requires Python; it is not an independent native R implementation. Data providers and the full legacy algorithm surface are not available through this bridge. |

These limitations are substantially acknowledged by the migration-preview README. They are scope gaps, not evidence that the preserved source code was lost. Keep the legacy data and tutorial/study layers available until their replacements are implemented and validated.

Whole-repository comparison found 45 identical tracked predecessor files in the engine copy and 280 in calibration. Differences are concentrated in metadata, instructions, dependency tests and CI placement. Calibration's old CI file is retained under legacy-ci. The source-comparison evidence records the exact predecessor revisions and existing working-tree changes.

## Actionable findings

### 1. [P1] Stale DSSAT CSV output can become a cached success

[adapters.py:105](/Users/alwinhopf/Documents/GitHub/cropmodel_runtime/python/cropmodel_runtime/adapters.py:105)

DSSATAdapter.prepare deletes all .OUT files but only three CSV names: summary, plantgro and evaluate. Collection then reads every CSV in the run directory and prefers CSV over its OUT counterpart. An old soilwat.csv, soilni.csv, soilorg.csv or another mapped CSV can therefore survive template staging and be treated as newly produced data.

**Reproduced:** a template contained a single soilwat.csv record with SWTD=123. A subprocess that exited successfully without producing any model output was reported as success with that record, and the runtime wrote its success cache. This is a controlled subprocess probe, not a real crop simulation. The same mechanism can mix stale supplemental CSV output with fresh output from a real simulation.

Remove known/mapped native outputs before execution without deleting legitimate input CSVs; then add a regression proving stale mapped CSVs cannot satisfy collection. This affects both Python callers and the R bridge.

Evidence: [focused probes](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/runs/parity-review-20260908/focused-probes.json).

### 2. [P1] SoilGrids and calibration acquisition extras cannot be installed together

[data dependency:13](/Users/alwinhopf/Documents/GitHub/cropmodel_data/pyproject.toml:13), [calibration dependency:25](/Users/alwinhopf/Documents/GitHub/cropmodel_calibration/pyproject.toml:25)

cropmodel-data[soilgrids] pins dssatutils at 8f258750… (version 0.5.0), whereas cropmodel-calibration[acquire] pins e9c859fa… (version 0.4.0). A clean-environment resolver run with both extras fails with ResolutionImpossible. The base three-package installation succeeds, which is why the ordinary tests do not reveal this.

Choose one verified immutable dssatutils revision for the combined stack, align Python/R manifests and dependency documentation/tests, and test installing both extras in one fresh environment. Do not bypass dependency resolution as a portability solution.

Evidence: [resolver failure](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/runs/parity-review-20260908/combined-provider-extras.log).

### 3. [P2] New providers fail on character-valued numeric responses

[weather validation:49](/Users/alwinhopf/Documents/GitHub/cropmodel_data/python/cropmodel_data/providers.py:49), [SoilGrids conversion:125](/Users/alwinhopf/Documents/GitHub/cropmodel_data/python/cropmodel_data/providers.py:125)

Weather validation converts an array to float for its finite check but continues comparisons and serialization using the original, potentially string-valued columns. SoilGrids divides response values directly without coercion.

**Reproduced:** otherwise valid NASA POWER values supplied as strings raise a str/int comparison TypeError. String SoilGrids means raise a division TypeError. The numeric-valued SoilGrids fixture succeeds using the exact data-package dependency revision. Workspace AGENTS §6 explicitly requires coercing and finite-filtering external numeric values.

Normalize provider fields before sentinel replacement, arithmetic, physical validation and writing; retain regression fixtures with character-valued responses.

Evidence: [focused probes](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/runs/parity-review-20260908/focused-probes.json), [provider checks](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/runs/parity-review-20260908/live-provider-probes.json).

### 4. [P2] Windows lacks the POSIX orphan-process lock protection

[process launch:145](/Users/alwinhopf/Documents/GitHub/cropmodel_runtime/python/cropmodel_runtime/core.py:145), [lock implementation:163](/Users/alwinhopf/Documents/GitHub/cropmodel_runtime/python/cropmodel_runtime/core.py:163)

The model subprocess inherits the cache-lock descriptor only on POSIX. Windows uses a scheduler-owned msvcrt lock without a corresponding child-lifetime lock or job-object arrangement. The timeout path invokes taskkill, but that code does not run when the scheduler itself is abruptly terminated.

The source therefore provides no equivalent Windows protection for the crash/restart guarantee exercised on macOS: a restarted scheduler may attempt to reuse/archive the directory while the previous native process is still active. This is a source-based portability finding; it was not reproduced on a Windows host. The supplied real scheduler-death test explicitly refuses to run on Windows.

Implement Windows process-tree ownership and safe crash/restart behavior, then test it with a real Windows model process before claiming equivalent recovery guarantees.

### 5. [P2] Transporting this Mac folder snapshot to a case-sensitive OS breaks R bridge paths

[R grid validation:3](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/scripts/validate_r_grid.R:3), [R bridge validation:4](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/scripts/validate_r_bridge.R:4)

The actual directory entries in both new packages are uppercase R, containing the bridge packages. Scripts and README installation examples use lowercase r. These paths resolve on this case-insensitive Mac, but the current folder snapshot does not contain an exact lowercase r directory for a case-sensitive filesystem.

Use a single consistent path spelling in the delivered tree, installer instructions and validation scripts, and verify an archive/checkout on a case-sensitive runner. Historical Linux reports from before the Mac extraction are not evidence that this current transported layout works.

Evidence: [directory-name inspection](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/runs/parity-review-20260908/source-comparison.json).

### 6. [P2] APSIM data staging breaks when the entrypoint is in a subdirectory

[apsim.py:53](/Users/alwinhopf/Documents/GitHub/cropmodel_data/python/cropmodel_data/apsim.py:53)

stage_apsim_inputs sets FileName to cell.met but always writes that file at the bundle root. APSIM input validation resolves weather relative to the .apsimx file's parent.

**Reproduced:** staging nested/Wheat.apsimx succeeds, but running the staged result fails before launch because nested/cell.met does not exist. The existing nested-input integration test validates adapter handling of an already correctly arranged bundle; it does not cover this staging-helper error.

Write weather alongside the entrypoint or store a correct relative path, and add a staging-through-execution regression for a nested model file.

Evidence: [nested staging probe](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/runs/parity-review-20260908/nested-staging-probe.json).

### 7. [P2] The retained runtime CI matrix includes an unsupported Python version

[tests.yml:17](/Users/alwinhopf/Documents/GitHub/cropmodel_runtime/.github/workflows/tests.yml:17), [runtime package manifest](/Users/alwinhopf/Documents/GitHub/cropmodel_runtime/pyproject.toml)

The CI matrix still includes Python 3.9, while the new distribution requires Python >=3.10. Its 3.9 installation jobs cannot pass as configured. The central shared-stack workflow only targets Linux, and its R bridge paths also need the case correction above.

Align the supported Python versions and add macOS/Windows shared-stack jobs. Passing preserved-engine tests on an OS does not validate the new adapters, provider setup, calibration bridge or native-model crash recovery there.

## Fresh verification

| Check | Fresh result |
|---|---|
| Python runtime | 51 passed in the existing editable environment and in an isolated wheel-only test setup. |
| Python calibration | 156 passed, 13 skipped, 3 slow tests deselected in both environments, with the declared full extra. |
| Shared runtime/calibration/data contracts | 42 passed in both environments. Total across the three offline suites: 249 passed per environment. |
| Native R runtime/calibration suites | Runtime: 124 passed assertions. Calibration: 389 passed assertions, 1 Windows-only skip. No failures or warnings with the correct runner. |
| Native DSSAT Python | Both the preserved hemp-spawn test and tutorial maize test passed. The new shared adapter separately reproduced maize yield 6,292 kg/ha and biomass 15,971 kg/ha, then replayed the cache. |
| Native DSSAT R | Pooled calibration, selected treatment/species writing, and serial-versus-four-worker score/observation equality passed. |
| Installed R bridge + installed Python wheels | Native DSSAT run, expected yield, zero score against its own output and cache replay passed. |
| Native APSIM operational suite | All 9 checks passed: baseline, four-cell grid, edge cases, scheduler crash/restart, continuous wheat, calibration/holdouts, phenology, R preparation and R grid parity. |
| APSIM grid comparison | All 4,408 normalized records matched the direct SQL oracle; serial/parallel execution and fresh-process cache replay agreed. |
| Package builds/installations | Three Python wheels built and installed; four R packages installed into an isolated library using the available R dependencies. Python pip check passed. |
| Windows core dependency resolution | CPython 3.11 / win_amd64 plan succeeded with 49 distributions, including 21 native Windows wheels. No Windows model execution was performed. |
| Complete optional provider installation | Failed reproducibly: conflicting dssatutils revisions in soilgrids and acquire extras. |
| Additional negative probes | Stale DSSAT CSV acceptance, string-valued provider failures and nested-entrypoint weather-staging failure reproduced. |

The native APSIM suite used the installed macOS APSIM 2026.9.8108.0 application and a fresh output/cache root, not the historical run cache. Its synthetic RUE recovery estimated 1.63015927 against a simulated truth of 1.63; the spatial/year holdout checks passed. This is software validation, not a measured field result.

Evidence: [native APSIM suite](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/runs/parity-review-20260908/apsim/suite.json), [runtime wheel tests](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/runs/parity-review-20260908/wheel-runtime-isolated.log), [calibration wheel tests](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/runs/parity-review-20260908/wheel-calibration-final.log), [shared contracts](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/runs/parity-review-20260908/wheel-contracts.log), [R calibration](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/runs/parity-review-20260908/calibration-r-loaded.log), [R native pooled test](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/runs/parity-review-20260908/r-native-pooled.log), [installed R/native bridge](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/runs/parity-review-20260908/r-installed-native-bridge.log), [Windows resolver plan](/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/runs/parity-review-20260908/windows-dependency-plan.json).


The initial bare R calibration test_dir command failed because it did not load the package functions. The provided run_r_tests.R runner loads them and passes. For this Mac, R was invoked with --vanilla because the user's ordinary startup has an unrelated missing renv activation file.

The first wheel-only calibration test attempt also exposed test setup requirements: run from the calibration directory for its relative fixture path and install its declared [full] extra for the unconditional Sobol test. With that setup, the installed-wheel suite passes. Runtime wheel tests were copied away from the source python directory because two tests otherwise inject that directory into their import path.

The existing editable environment and a new, non-editable wheel installation were checked separately. The latter imports all five new/legacy Python namespaces from its own site-packages and passes pip check. All three Python distributions build as py3-none-any wheels. All four R packages (two preserved native packages and two bridges) install into an isolated R library; an installed R bridge using the wheel-installed Python runtime successfully runs native DSSAT, scores the result, and replays the cache.

## Portability assessment and remaining coverage

- **macOS:** actual native DSSAT and APSIM execution was checked on this machine. DSSAT also passed with spaces and a non-ASCII character in the cache path. These tests do not remove DSSAT's general fixed-length path limits.
- **Windows:** the core Python dependency set resolves for CPython 3.11, win_amd64 using binary wheels: 49 distributions, including 21 Windows wheels. This is dependency resolution, not a Windows installation or native execution test. The conflicting optional provider extras remain excluded from that successful plan.
- **Linux:** earlier native validation reports exist. This review did not run on Linux; the current R path spelling needs correction before transporting this Mac snapshot there.
- **Model installation:** the supplied APSIM installer accepts only Linux x86_64. macOS validation relies on an existing native app and a local command.json descriptor plus the runtime directories expected by the Linux-oriented launcher. Those absolute paths and the Mac virtual environment are not portable artifacts. Windows/macOS need explicit native-install discovery/configuration instructions and their own native binaries.
- **Data:** recorded NASA POWER grid responses were replayed for integration tests. A separate live three-day NASA POWER query succeeded. A live SoilGrids query returned missing profile values and was correctly rejected; a complete successful live SoilGrids-to-model pipeline was not demonstrated. Its numeric response conversion was checked offline against the pinned helper.
- **Scientific coverage:** APSIM calibration and holdout observations are synthetic. Continuous wheat/wheat does not validate mixed-crop rotations, additional APSIM crops, APSIM Classic, distributed filesystem locking, every legacy crop/configuration, or independent field accuracy.

## Recommended order of work

1. Fix stale-output acceptance and align the combined provider dependencies.
2. Fix numeric response coercion, nested weather staging and R path spelling; add focused regressions.
3. Align CI Python versions and validate native Windows process ownership, crash recovery and paths containing spaces using a fresh installation.
4. Publish an explicit migration map: preserved legacy API versus implemented shared API versus unfinished data/tutorial/study functionality. Keep a single canonical owner for each implementation to avoid the duplicated legacy sources drifting.
5. Expand shared provider, calibration and workflow coverage against matched legacy fixtures before retiring the old packages.

This review applies no implementation fixes and makes no commits or pushes. Test outputs are isolated; the validation script regenerated the supplied soil scenario CSVs with hashes identical to their recorded provenance. Source differences from the historical 228-file manifest remain the three pre-existing macOS SQLite/test/host-label changes.
