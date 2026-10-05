**5 October update:** the current complete suite passes on Apple Silicon using a
pinned native source build. See [local validation](LOCAL_VALIDATION_20261005.md)
for the exact source/runtime, newly discovered fixes and remaining platform limits.
The results below describe the earlier runtime and remain historical evidence.

# APSIM operational integration validation — 6 September 2026

**7 September macOS follow-up:** all nine operational checks also passed on
macOS after fixing SQLite WAL collection. See [MACOS_SQLITE_FIX.md](MACOS_SQLITE_FIX.md).
The report below preserves the original Linux run and its scope.

The integration was exercised with the real APSIM Next Generation 2026.9.8108.0 engine on Linux x86_64, Python 3.12 and R 4.5.3. This validates the tested software workflows. It does not establish agronomic prediction accuracy against independent field observations or compatibility with every APSIM version or operating system.

## Executed coverage

| Area | Check |
|---|---|
| Baseline | Daily LAI, biomass, Zadoks stage, seasonal biomass/yield and harvest timing; direct executable output versus adapter |
| Spatial execution | Four cells in a 2x2 grid near Dalby, using distinct NASA POWER point requests and explicit supplied soil scenarios |
| Independent oracle | 4,408 normalized grid records matched independent direct SQLite queries from direct model runs |
| Concurrency | Serial and four-worker results agree; separate input and output workspaces; original templates unchanged |
| Restart | Cache replay in a fresh Python process; corrupted results recomputed while unaffected cells stayed cached |
| Failed tasks | Missing weather, an invalid native report expression, an actual model timeout, repeated failure and repaired task |
| Abrupt interruption | Python scheduler killed during a real APSIM simulation; the child retained the POSIX lock; safe restart and cache replay passed |
| Model structure | Two enabled simulations in one file; nested .apsimx with a relative weather path; complete report identities |
| No sowing | Fallow daily output succeeds when requested; a required harvest report fails explicitly when there is no harvest |
| Continuous runs | Two years of wheat with soil carry-over and separate harvest-cycle identities |
| Calibration | Real differential evolution recovery starting away from truth; held-out cells and an unseen prior year; two site LHS cross-validation folds |
| Phenology | Separate thermal-time fit with growth fixed, plus spatial holdout |
| R | Four cells/4,408 records, cache replay, objective scores, LHS fit and failure propagation agree with Python |
| Regression | 238 Python tests; 124 native R engine assertions and 375 native R calibrator assertions passed |

The regression counts include 51 existing Python engine tests, 147 calibrator tests and 40 integration contract tests. The Python calibrator also skipped 22 tests and deselected three slow tests. Six native R calibrator tests were skipped for optional dependencies or platform applicability. This is not evidence that those skipped backends ran. The original 76 legacy DSSAT R/Python source files are byte-for-byte unchanged from the recovered delivery. The earlier direct DSSAT binary comparison remains a historical baseline; that executable was not available to rerun after workspace recovery.

## Input and output findings

The initial grid used the example's rainfall-triggered sowing rule. Two cells never sowed and therefore produced no seasonal report. These were genuine management outcomes, not crashes. The controlled grid uses 1 June sowing with zero rain/ESW thresholds so all cells can be compared. A separate no-sow case checks both daily-only and harvest-required behavior.

Weather came from live NASA POWER requests covering 31 December 1998 through 1 January 2001, including adjacent days needed by the weather component. Frozen responses are committed for offline replay. The soil CSVs are deliberately constructed scenarios based on the complete supplied APSIM soil; they are **not measured soil profiles at the grid coordinates**. Hydraulic capacity and organic carbon differ between scenarios. Climatological TAV/AMP and other template properties are explicit scenario assumptions.

SoilGrids returned missing mean values for the sampled profile. The response is saved and rejected; the workflow does not pretend it downloaded a valid soil or silently impute one. The live response also exposed a parser mismatch: its depth-unit key is `unit_depth`, which is now supported alongside the previous schema.

Native APSIM error messages now prevent successful cache writes even when report tables exist. Optional explicit output checks enforce expected simulations, row counts, date coverage and finite variables. Required mappings cannot silently match zero rows. Spatial coordinates remain in task metadata and provider provenance and can be joined to normalized records using task ID.

## Calibration results and limits

The synthetic RUE truth was **1.63**, while the initial value was **1.30**. Differential evolution estimated **1.63015927** in 56 objective evaluations. The starting standardized RMSE was **8.20944**; training, held-out spatial and held-out 1999 scores were approximately **0.00354**, **0.00376** and **0.00404**. The three held-out cells and 1999 observations were not used in fitting. Two LHS site-validation folds had held-out scores of approximately **0.08107** and **0.07952**.

A separate phenology example used grain-fill thermal-time truth **575**, starting at **450**, with RUE fixed. LHS selected **568.15325**, matching both training and held-out harvest dates at daily resolution; the starting held-out harvest-date error was seven days. This is a useful identifiability limit: multiple thermal-time values can produce the same calendar harvest date. A zero date error does not demonstrate recovery of the true physiological parameter.

All observations in these recovery tests were generated by APSIM. They validate parameter edits, optimizer wiring, scoring and holdout separation, **not independent crop-model accuracy**. The tested parameter bounds are software-test choices, not recommended calibration priors for field applications.

## Fixes and reproducibility

- Model subprocesses inherit the POSIX cache-lock descriptor, preventing concurrent writes after scheduler death.
- Cache roots inside input templates are rejected to prevent recursive copying.
- APSIM input references are checked relative to the .apsimx location; nested staged files work.
- APSIM SQLite integrity and native error messages are checked; strict output requirements are available per task.
- The grid scheduler owns the model worker count.
- Soil staging requires complete explicit crop-extraction and initial-water fields and matching template layers.
- NASA POWER responses, supplied soil CSVs and their checksums are included under `examples/apsim_grid/`.

Run the suite from the parent of the four repositories after installing their Python packages and R dependencies:

```bash
python cropmodel_workflows/scripts/install_apsim.py runtime_cache/apsim
python cropmodel_workflows/scripts/validate_all_apsim.py runtime_cache/apsim validation/apsim_complete --rscript Rscript
```

Add `--live-weather` to refresh NASA POWER responses; the default replays the committed responses. The runner records each check and its status in `suite.json`, with detailed reports and execution logs. The original `validate_apsim.py` remains available as a shorter smoke test.

Not covered: macOS/Windows execution, APSIM Classic, every APSIM crop, mixed-crop rotations, distributed/network-filesystem locking, production-scale grid performance, a complete live SoilGrids profile, field validation, or GitHub Actions execution. Those limits should not be inferred away from the passing Linux suite.

Source references: [official APSIM repository](https://github.com/APSIMInitiative/ApsimX), [pinned MessageType severity definition](https://github.com/APSIMInitiative/ApsimX/blob/678c05afdca2c120011a1d224f369710537dcc15/Models/Core/MessageType.cs), and [official Docker project](https://github.com/APSIMInitiative/APSIM.Docker). Engine/configuration hashes and raw provider provenance are included with the bundle.
