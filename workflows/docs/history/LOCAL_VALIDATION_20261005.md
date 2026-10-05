# Local native-model validation — 5 October 2026

The complete APSIM operational suite passes on this Apple Silicon Mac using a
pinned native source build. Native R/Python APSIM calibration, live NASA POWER
acquisition and real DSSAT regression also pass. Windows native behavior and
remote GitHub Actions execution remain outside this machine's verified scope.

## Engine and environment

- Host: macOS 27.0.1, ARM64; Python 3.11.15; R 4.5.3.
- APSIM source: official [ApsimX revision
  074d15f51889a386d3667acfed184d03e4e8f65f](https://github.com/APSIMInitiative/ApsimX/tree/074d15f51889a386d3667acfed184d03e4e8f65f).
- Build: .NET SDK 8.0.425, runtime 8.0.31, Release / osx-arm64 / AnyCPU.
  Upstream model source was not edited. The command-line engine runs natively;
  Rosetta and the installed Intel application were not used.
- `Models.dll` SHA-256:
  `bdcfa606e80d0f9b4d983e85bdee8553e76a2be7ca4955ccaf33ddd76aeee90e`.
- Source builds report `APSIM 0.0.0.0`; the source revision, compiler inputs and
  binary hash identify this build. It is not the installed 2026.9.8108.0 binary.
- SDK and source downloads are SHA-512 verified using the native-build
  lock source file. This follows the upstream [compilation workflow](https://docs.apsim.info/docs/development/compile).
  Dependency restoration needed a temporary loopback transport relay on this
  network; upstream HTTPS downloads, package signature verification and audit
  checks remained enabled. The relay was stopped after restoration.

## Defects exposed by native validation and fixed

1. **POSIX lock inheritance on macOS.** A same-descriptor spawn duplication did
   not reliably clear close-on-exec. Killing the scheduler released its cache
   lock while APSIM continued running. The shared `dssatengine` launcher now
   transfers a distinct descriptor and keeps a fresh launcher process alive
   until model completion. It also protects models that close inherited handles.
   A failing-before/passing-after subprocess regression and the real APSIM
   scheduler-death/restart test verify the fix. R RunSpec calls use the same
   implementation through the existing bridge.
2. **Rounded APSIM CSV output.** Native calibration preferred CSV exports over
   SQLite, losing numeric precision in 441 baseline records. Python and R now
   prefer SQLite, retaining CSV-only fallback support. Both native adapters
   match all 1,102 baseline records, including their R/Python units and identities.
3. **Calibration report serialization.** Rich shared calibration diagnostics
   include DataFrames. The operational validators now use the existing bridge
   serializer to retain those tables as JSON records instead of failing during
   report writing.
4. **Misleading observation diagnostics.** RunSpec calibration now explicitly
   maps neutral output variables into shared-framework configuration, avoiding
   warnings that correctly scored observations would be ignored. Both the
   Python task API and R bridge receive the same fix.
5. **Validation artifact placement and reporting.** Generated soil scenarios and
   live response captures stay under the selected output folder. Grid reports
   query the actual engine version, and optimizer evaluation counts use shared
   diagnostics rather than the optimizer's single representative design row.
   R validation launches use `--vanilla`.

## Fresh results

All eleven complete-suite stages pass: baseline, native adapters, grid, edge
cases, scheduler crash/restart, continuous cropping, growth calibration,
phenology calibration, R preparation, R baseline and R grid.

| Check | Result |
| --- | --- |
| APSIM direct execution / RunSpec output | All 1,102 records identical; cached replay and failure isolation pass |
| Native Python/R calibration adapters | 1,102 records match; fixed design selects RUE 1.5; cache replay passes |
| Four-cell grid | 4,408 records match independent direct SQL queries; serial/parallel and fresh-process replay agree |
| Edge cases | No-sow completeness policy, nested weather paths and two internal simulations pass |
| Real scheduler death | Active orphan retains cache lock; safe restart produces 1,102 records; replay is cached |
| Continuous wheat | Both 1999/2000 cycles represented; 2,201 records; no soil reset between years |
| Growth recovery / holdouts | RUE truth 1.63; estimate 1.63015927 after 55 evaluations; spatial/year standardized RMSE 0.00376 / 0.00404 |
| Phenology recovery / holdout | Held-out harvest error improves from seven days to zero; daily-resolution timing does not uniquely identify the coefficient |
| R bridge | Baseline and four-cell records, scores, calibration, construction and failed-task propagation pass |
| Live NASA POWER grid | Four fresh response acquisitions and native runs pass all grid checks; 4,408 oracle records |
| Real DSSAT after launcher change | All 1,566 native/adapter records identical; R cached records also match |
| Affected Python gates | dssatengine 70; cropmodel_runtime 56; cropmodel_calibration 159; cropmodelcalibrator 46; cropmodel_workflows 76 passed |
| Affected R suites | Engine passes; native adapter 46 assertions; calibration front end 8 assertions pass |
| Packaging / API | Seven clean wheels pass; 165 original-to-cropmodel module checks pass; dependency check passes |
| Workflow syntax | All 13 workflow files pass actionlint 1.7.12; shellcheck/pyflakes subprocess checks were not requested |

The Python gates intentionally exclude slow/live tests; runtime skips one
Windows-only test and calibration skips thirteen optional/reference-data tests.
Non-failing dependency deprecation and surrogate convergence warnings remain.
Synthetic observations, explicit template-derived soils and site/year holdouts
validate software behavior; they do not establish field accuracy or biological
interchangeability of APSIM and DSSAT parameters.

## Repeating the validation

Use the workspace Python environment and installed current R sibling packages:

```sh
python cropmodel_workflows/scripts/install_apsim_macos.py cropmodel_workflows/runtime_cache/macos-arm64
python cropmodel_workflows/scripts/validate_all_apsim.py cropmodel_workflows/runtime_cache/macos-arm64 cropmodel_workflows/validation/apsim-macos --rscript /absolute/path/to/Rscript
```

Set `CROPMODEL_PYTHON` to that environment's absolute interpreter path. If NuGet
restoration has already completed, the installer accepts `--no-restore`.
The native installer is command-line tooling; there is no separate R installer.
R execution uses the built engine and the documented native adapter/JSON bridge.

Durable local evidence is under `validation/local-20261005`: suite/provenance,
per-stage logs, JUnit regressions, native records, live provider cache, DSSAT
comparison and packaging logs. These files and the engine cache are ignored
artifacts. Engine build inputs and checksums are recorded in
`runtime_cache/macos-arm64/provenance.json` and the lock source file
`scripts/apsim-macos-arm64-lock.json` (currently an uncommitted new source file).

## Remaining external checks

A Windows environment is still needed to execute the Windows Job Object and
native model branches. The installed UTM application's configuration could not
be inspected because macOS privacy denied access; no Windows model run was
performed. macOS execution cannot certify Windows-specific behaviors. The
existing Windows lane/tests remain ready for a suitable runner.

Remote CI still requires user-authorized commits/publication and private sibling
access. Local workflow syntax checks and exact offline commands pass, but no
remote green status is claimed. CI's R 4.3 environment was not executed here;
local R validation used the installed 4.5.3. GUI support, the official Intel
application, distributed-filesystem locks and independent field validation
remain outside this local run.

All source changes are local. Nothing was committed or pushed.
