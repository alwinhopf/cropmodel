# Validation record — 5 September 2026

Executed locally on Linux x86_64, Python 3.12 and R 4.5.3. This records executed checks, not prospective CI results.

| Check | Measured result |
|---|---|
| Preserved Python DSSAT engine suite | 51 passed |
| Preserved Python calibrator suite, including updated packaging assertion | 147 passed, 22 skipped, 3 slow tests deselected |
| Shared adapter/calibration/provider contracts | 32 passed |
| Native R DSSAT engine suite | 124 assertions passed, no skips |
| Native R calibrator suite | 375 assertions passed, 6 tests skipped |
| New R bridge against real APSIM | Passed: output records, cache replay, LHS parameters/scores, missing-data penalty and constructor |
| New R package installation | Both packages installed and loaded; real APSIM cache replay passed |
| Legacy source preservation | All 6 DSSAT engine and 70 calibrator R/Python source files compared byte-for-byte unchanged |
| Real DSSAT direct invocation versus adapter | Exact equality across 1,566 normalized records and six treatments |
| Real APSIM direct invocation versus adapter | Exact equality across 1,102 normalized records |
| Real APSIM failed task, retry and recovery | Passed; failed work does not become a successful cache hit |
| Crash recovery of cache lock | Passed; another process can acquire the OS lock after owner termination |
| Continuous APSIM wheat/wheat | Passed: 731 daily rows, two harvest cycles, 2,201 normalized records |

The R skips are the Windows-only worker test and unavailable optional `sensitivity`, `DEoptim`, `mco` and `DiceKriging` backends. CRAN installation of sensitivity was attempted but the R client could not retrieve the index. Its test now uses the same dependency guard as the other optional engines. This is a dependency-related skip, not an executed Sobol test. The generic DE implementation is tested through Python with synthetic subprocess fixtures; the new R API delegates to that implementation.

The DSSAT maize benchmark yielded 2,293, 2,293, 8,207, 11,854, 7,718 and 10,293 kg/ha. The test executable is a prerelease build with recorded binary hash; compatibility with every installed DSSAT version is not implied.

The APSIM Dalby wheat 2000 benchmark, run with APSIM 2026.9.8108.0, produced 366 daily rows, peak LAI 3.8781206128, harvest biomass 8,128.4331564 kg/ha and yield 3,093.2019846 kg/ha, harvested on 18 November. Expanded resource parameters reproduce the embedded-resource baseline. Continuous 1999–2000 wheat produced 3,906.5272108 and 2,635.0727529 kg/ha respectively; the second year is intentionally affected by carried-over soil state.

The real APSIM LHS smoke design used RUE [1.2,1.8] and grain-filling thermal time [450,650], seed 17, with baseline [1.5,545] included. That baseline matches synthetic observations at score zero; other candidates change outputs and receive positive scores. **This is a software recovery check, not independent scientific calibration or proof of identifiability.** Cross-language scores are compared with a 1e-10 tolerance for JSON floating-point roundtrips.

The original DSSAT calibration APIs remain unchanged. The new generic score is explicitly weighted standardized RMSE; it is not numerically interchangeable with every legacy configurable objective or likelihood. Its preserved LHS/DE algorithms consume that new score. Model-independent observation handling fails on missing predictions and unit mismatches rather than dropping difficult observations.

Actual output records, machine-readable summaries, and suite logs are under `validation/`. Generated validation manifests record the original execution paths; regenerate them with the supplied scripts on another machine.

Not yet validated: a live weather/soil-provider grid across both models; mixed-crop APSIM rotations; additional APSIM crops; APSIM Classic; independent multi-environment field observations; downstream application migration; Windows/macOS execution; and GitHub Actions execution. These remain follow-up work, not completed migration stages.
