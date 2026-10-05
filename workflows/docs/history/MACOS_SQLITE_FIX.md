# macOS APSIM SQLite fix — 7 September 2026

## Cause and change

The native APSIM 2026.9.8108.0 executable produced a valid SQLite database in
WAL mode. On this Mac (macOS 26.6.2 arm64, Python 3.11.15, SQLite 3.51.0),
opening a copy with `mode=ro` failed with `unable to open database file` when
WAL sidecars were absent. Opening that same copy with `mode=rw` succeeded and
returned 366 daily rows. The failure occurred during result collection after
successful model execution, not during the crop simulation.

The shared APSIM collector now opens the existing, isolated output database
with `mode=rw` and enables `PRAGMA query_only=ON`. SQLite can initialize/recover
journal state, while SQL data modifications remain disabled. `mode=rw` never
creates a missing database. The connection closes explicitly on success or
failure. Native simulation-error, integrity, report and completeness checks
remain in place before a success is cached. No immutable-database shortcut is
used, so committed records still present in a WAL journal remain visible.

The runtime normally invokes collection after APSIM has exited while holding
the task's cache lock. This change is for runtime-owned output directories,
not a promise to read arbitrary databases on read-only media or while another
process is writing. The R APSIM bridge calls this same implementation; the
README now documents that shared behavior.

## Regression evidence

Before editing, 91 runtime/contract tests passed. A new regression reproducing
a finished WAL-mode database without sidecars failed on the original collector.
After the fix, all 93 runtime/contract tests passed, including both new cases:
a standalone checkpointed WAL-mode database and committed rows remaining in a
copied WAL journal. The fixture also uses a directory containing spaces and `#`.
The native R runtime suite passed.

## Reproduce the native suite in this workspace

```bash
PATH="/Users/alwinhopf/Documents/GitHub/cropmodel_workflows/venv/bin:$PATH" \
R_PROFILE_USER=/dev/null R_ENVIRON_USER=/dev/null \
cropmodel_workflows/venv/bin/python \
  cropmodel_workflows/scripts/validate_all_apsim.py \
  cropmodel_workflows/runtime_cache/macos \
  cropmodel_workflows/runs/macos-fix
```

Run from `/Users/alwinhopf/Documents/GitHub`. The local installation descriptor
created during the preceding review selects
`/Applications/APSIM2026.9.8108.0.app/Contents/Resources/bin/Models` and supplies
the runtime directories expected by the existing Linux-oriented launcher.
The launcher now records the actual host OS in newly generated reports.
R 4.5.3 runs without the unrelated broken user `renv` startup hook. Recorded
NASA POWER responses are replayed; supplied soils and calibration observations
remain synthetic scenarios, not independent field validation.

## Completed native macOS validation

**All nine checks passed:** baseline; four-cell grid; edge cases; abrupt scheduler
crash; continuous wheat; calibration and holdouts; phenology; R preparation; and
R grid parity. See [suite.json](runs/macos-fix/suite.json) and the per-check logs
in [runs/macos-fix](runs/macos-fix).

- All 4,408 grid records matched direct APSIM output; serial/parallel runs agree.
- Timeouts, corrupt caches, missing reports, nested weather paths and recovery pass.
- The orphan APSIM process retained the cache lock after scheduler death; safe
  restart and cache replay pass.
- Continuous wheat retained distinct 1999/2000 harvest cycles.
- Synthetic RUE recovery estimated 1.63015927 against truth 1.63; held-out spatial
  and year-1999 scores were approximately 0.00376 and 0.00404.
- Phenology's held-out harvest error fell from seven days to zero at daily
  resolution; this does not imply unique recovery of the thermal-time parameter.
- R/Python records, cached results, LHS fits, scores and failure propagation agree.

The previously running launcher's hard-coded Linux scope label was corrected
in the completed summary to reflect the actual Darwin host. Check outcomes and
timings were not changed; future runs detect the host automatically.

The historical Linux reports remain untouched. This is macOS operational
validation with one APSIM release and the supplied scenarios, not independent
field validation. Windows, APSIM Classic and distributed filesystem locking
remain unvalidated. No native DSSAT executable was rerun. Nothing was committed
or pushed.
