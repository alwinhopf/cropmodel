# Feature audit — 5 October 2026

The original monorepo migration preserved the shared libraries but omitted the
complete gridded tutorial workflows. This audit identified and corrected that gap.
The owned core covers data providers, execution, grids and calibration for DSSAT
and APSIM. This does not mean every legacy scientific study or experimental script
in the wider workspace has been merged or scientifically validated.

| Original component | Monorepo destination | Audit evidence |
|---|---|---|
| dssatutils | packages/cropmodel_data | All 95 declared public Python callables and 69 explicit R exports present |
| dssatengine | packages/cropmodel_runtime | All 25 public Python callables and 23 declared R functions present |
| dssatcalibrator | packages/cropmodel_calibration | All 184 public Python callables and 176 R exports present; shared writers re-exported from runtime; adapters now a package |
| cropmodelcalibrator | packages/cropmodel_calibration | Owned APSIM adapters and inherited study assets retained; native APSIM and shared calibration integration checks pass |
| DSSAT_Gridded_Run_Tutorial | workflows/gridded | Complete Python/R drivers, config loaders, land-cover helpers, MPI/SLURM runner, R sweep/analysis/validation tools, fixtures and offline tests restored |
| cropmodel_workflows | workflows | Installers, public API and wheel checks, provider checks and DSSAT/APSIM validation tools |

All original top-level/study Python and R scripts in dssatutils, dssatengine and
dssatcalibrator have counterparts in their destination packages. The original
95 migrated fixed-width files and newly restored binary-smoke inputs retain their
source bytes. The carinata management workbook is now included in both runtime
packages. Duplicate backup templates, old remote dependency locks and obsolete
sibling-checkout CI policies are intentionally not active monorepo assets.

## Verification

- 573 offline Python tests passed: data 157, runtime 71, calibration 239, workflow
  tools 75, complete gridded workflow 31. Optional live/user-data skips remain.
- Native R suites: 1,150 passing assertions (374 data, 171 runtime, 605 calibration).
- Clean wheel builds/installations pass with former DSSAT package imports blocked;
  110 inherited public modules load without optional-import skips.
- Real DSSAT direct/adapter comparison: 1,566 records matched exactly.
- Complete R/Python DSSAT pipelines: all 38 output columns matched, both yield maps
  created, and both returned 5,746 kg/ha for the derived operational test inputs.
- Real DSSAT calibration: a five-point parameter search recovered synthetic P1=250
  from start=200; predictions exactly matched five held-out management treatments.
- Real APSIM: all 11 operational checks passed, covering native adapters, grids,
  failure handling, continuous runs, calibration, phenology and R bridges. Synthetic
  calibration includes spatial/year holdouts and leave-one-site-out checks.
- All 13 restored R scripts parse successfully; restored Python sources compile.

Logs and machine-readable reports are retained under validation/feature-audit-20261005
(ignored generated output). The previous migration validation remains in VALIDATION.md.

## Limits and model distinctions

The complete tutorial pipeline and MPI/SLURM runner are DSSAT-specific. APSIM uses
RunSpec/run_grid and its own input adapters; it does not interpret DSSAT FileX,
CUL/ECO/SPE or rotation files. Parameter names and biological models are specific
to each simulator. Shared calibration methods operate through these adapters.

Native R calibration remains available for both models. Model-neutral task/data
conveniences use the documented Python bridge from R. Stochastic estimators have
statistical parity, not identical random draws. EnKF and forcing assimilation
remain inherited uncoupled prototypes; migration does not make them coupled model
state assimilation. Some reporting and experiment-analysis launchers are R-only.

Model binaries, licensed datasets, large rasters, field observations and caches
are external inputs. The raw DSSAT Fortran and APSIM source repositories are not
merged into this Python/R framework. Other study repositories such as LCA/TEA,
subfield MILP and input-comparison studies are outside this consolidation.

Checks ran on local macOS ARM64, Python 3.11 and R 4.5.3. Live provider availability,
distributed MPI/SLURM execution and remote Linux/Windows CI were not established by
this audit. Local real-model checks use synthetic scenarios, not field validation.
These corrections are local and require a commit/push before GitHub uses them.

## Follow-up MPI and prototype verification

Local real-MPI execution now passes eight scenarios. New EnKF/forcing checks
found and fixed numerical/validation defects in both languages. The expanded
Python gate passes 592 tests; native R calibration passes 637 assertions.
See [MPI_ASSIMILATION_VALIDATION.md](../validation/MPI_ASSIMILATION_VALIDATION.md) for results
and the remaining multi-node and model-state coupling limits.
