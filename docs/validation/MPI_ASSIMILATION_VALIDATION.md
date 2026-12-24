# Local MPI and assimilation validation — 5 October 2026

Both areas can be tested locally, with different limits. MPI can run multiple
real processes on one Mac. EnKF/forcing can be tested mathematically and through
their observation loops; a model-state forecast/restart connection is not
implemented, so these modes remain uncoupled for both DSSAT and APSIM.

## MPI results

Test environment: macOS ARM64, Python 3.11, mpi4py 4.1.2, MPICH 5.0.2, the existing
DSSAT installation and copies of the validated gridded one-point input folder.
The [optional local requirements](../../workflows/requirements-mpi-local.txt) follow
[the MPI for Python installation guidance](https://mpi4py.readthedocs.io/en/stable/install.html).
No system-wide MPI installation was changed.

The reusable [validator](../../workflows/scripts/validate_mpi.py) passed eight cases:

| Case | Verified behavior |
|---|---|
| One rank | Four real DSSAT point runs establish the serial reference |
| Three ranks | One manager and two workers produce the same sorted result table |
| Separate parts | Both workers produce their own files; combined rows match serial |
| Stale files | Old shared and scratch worker files do not contaminate new results |
| Failed point | Four valid points survive; the invalid fifth point is reported and the MPI job fails |
| Empty workload | Workers stop cleanly with a header-only table and zero results |
| Model timeout | A deliberately slow fixture is terminated; all four timeouts are reported and the job fails |
| Cleanup | Transient model outputs are removed after success; per-point result tables survive |

Real-model cases match all output columns, including 5,746 kg/ha yield for the
synthetic operational inputs. The timeout case uses a slow executable fixture.

Testing exposed and fixed two inherited defects: stale worker files entered
merged results, and failed points left the job exit status at zero. The runner now
clears old parts before processing, removes stale per-point results before reruns,
writes a machine-readable run_status_<run-folder>.json, and exits nonzero on any
reported treatment failure. An optional --timeout bounds each model invocation.
Two offline worker regressions are included in the required CI gate.

This does not validate inter-node networking, a shared cluster filesystem, SLURM
allocation, cluster-specific MPI builds, scale performance or recovery from a
killed MPI rank. Those require the target cluster. Local scratch staging and
manager/worker message exchange are exercised with real MPI processes.

## EnKF and forcing results

The previous Python tests checked mostly the direction of an update. New tests
exercise analytical posterior behavior, degenerate and invalid inputs, immutable
caller state, confidence thresholds, chronological observations, undated-row
exclusion and the opt-in guard for both DSSAT and APSIM.

Testing exposed and corrected the same EnKF defects in both Python and R:

- The gain mixed population and sample covariance normalizations, causing exact
  observations to overshoot.
- Inflation affected the gain numerator but not the forecast and innovation
  covariance consistently.
- Calculations used a configured ensemble count rather than the actual matrix
  rows, causing incorrect results or broadcasting failures.

Both implementations now use the actual row count and a consistent sample
covariance of the inflated forecast ensemble. Exact sigma=0 observations collapse
the observed state without overshoot; noisy scalar updates agree statistically
with analytical posterior moments. Unknown variables and zero-spread cases remain
unchanged. Invalid ensemble shapes, nonfinite values and negative observation
error are rejected. Forcing rejects invalid confidence instead of allowing
extrapolation or silently ignoring NaN; confidence thresholds and smoothing match
between the languages.

All 25 Python assimilation tests pass. The full native R calibration suite passes
637 assertions, including 32 new assimilation assertions. The full offline Python
gate passes 592 tests (14 optional skips, 21 integration tests deselected).

These checks do not create a coupled crop-model assimilation engine. The current
EnKF orchestrator starts a synthetic ensemble, and forcing updates an in-memory
state. Neither writes updated model states into DSSAT/APSIM and advances a forecast
between observation dates. Developing those adapters is separate implementation
work; a remote cluster would not supply the missing connection. The explicit
allow_uncoupled guard remains in place. Parameter recalibration is the existing
coupled in-season alternative.

Logs and reports are in validation/mpi-assimilation-20261005 (ignored outputs).
Changes are local and uncommitted; no remote CI result is claimed.
