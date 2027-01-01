# AGENTS.md — DSSAT crop-modeling workspace

Guidance for AI agents and human maintainers working anywhere in this workspace.
Individual repos may add their own `README.md` / `AGENTS.md`; this file holds the
cross-cutting rules that every repo here is expected to honor. Read it before
editing, and keep the section numbers stable — other docs cite them (e.g. a repo
README may reference "AGENTS §8").

## 1. Workspace map

This is the single cropmodel repository. Python and R package APIs are unchanged.

- packages/cropmodel_data — owned provider/conversion implementations.
- packages/cropmodel_runtime — execution, grids, parsers, task/cache management.
- packages/cropmodel_calibration — all calibration algorithms, APSIM adapters and studies.
- workflows — installers, examples, public/wheel checks and operational integration.
- .github/workflows — single-checkout offline, platform, parity and integration lanes.

Read package README/AGENTS guidance. Do not depend on the former sibling or DSSAT
repositories. Model installations, scientific study inputs and caches are explicit
external inputs. The source repos are preserved during migration; do not commit,
push, publish or delete a remote repository without user authorization.

## 2. The golden rule — R / Python parity is a contract

Most pipelines ship **mirrored R and Python implementations** with matching
function names and behavior. Parity is a contract, not a nicety:

- When you change one language, change its twin in the same edit, or explicitly
  record the divergence (see below). A bug fix or new analysis in `*.py` that is
  not also in `*.R` (or vice-versa) is an incomplete change.
- Keep public function names and output schemas identical across twins so
  downstream consumers are language-agnostic.
- **Documented divergences are allowed but must be written down** in the repo
  README's "R/Python parity note." Existing examples: the raw `Summary.OUT`
  Fortran read path is R-only (the Python engine always emits CSV); some plot
  panels are R-only. If you add a divergence, document it; if you remove one,
  delete the note.
- Numerical parity is **statistical, not bit-exact**, for stochastic engines
  (Monte Carlo draws are not seed-aligned across languages); point estimates
  should match, interval endpoints may differ run-to-run.

## 3. Before you edit

- Read the repo's `README.md` and this file. Check for an offline test suite
  (`tests/`) and run it first to establish a baseline.
- Prefer fixing the shared library over patching a symptom in one driver.
- Do not commit generated artifacts (per-point `dssat_runs/` folders, weather/
  soil caches, `*.OUT`, large rasters). Respect each repo's `.gitignore`.

## 4. Running pipelines & where artifacts live

- The engine reads owned code/templates/static data from `packages/cropmodel_runtime/`
  but **writes generated artifacts under the calling study's folder** (its own
  `gridpoints/`, `weather/`, `soil/`, `dssat_runs/`, `results/`). Set the
  `*_ROOT` / `*_dir` config keys to redirect.
- DSSAT run folders are large. Enable `cleanup_run_folders` for big sweeps and
  trim FileX `OUTPUTS` to what downstream code consumes (Summary.OUT is usually
  enough; the per-day growth/water/N files dwarf it). Watch free disk.
- DSSAT FileX experiment names must be **8 characters** before the extension
  (e.g. `UFJA1803.BCX`); longer base names fail with "File not found".
- Keep the DSSAT install folder at **51 characters or fewer**. DSSAT reads 80 columns
  per line of its `DSSATPRO` file and cuts longer paths and model names off;
  `cropmodel_data.dssat_path_issue(exe)` names the entry. The Rust version of DSSAT
  (`dssat-csm`) has no such limit.
- **`DSSBatch.V48` formatting:** The FileX path must start at column 1 (no leading
  spaces). A leading space causes Fortran `CSM.for` substring indexing crashes.
- **Fixed-width DSSAT file formats:** `.WTH`, `.SOL`, `.CUL`, `.ECO`, `.SPE` files
  are strict fixed-column tables. **Never run generic code/document formatters on them**,
  as altered column widths break the DSSAT Fortran reader.

## 5. Testing & verification

- **Multi-lane CI architecture:** Continuous integration across all repositories is
  split into modular lanes to isolate blast radiuses:
  1. *Fast unit tests* — deterministic, offline, <2 min, no network/live tool requirements,
     runs on Linux (`ubuntu-24.04` / `ubuntu-latest`). This is the required PR gate.
  2. *Language-parity tests* — behavioral contract tests comparing Python and R outputs.
  3. *Platform compatibility* — matrix job for `windows-latest` and `macos-latest`,
     isolated from the primary PR lane so secondary OS quirks do not block development.
  4. *Live provider / integration* — external downloads (Daymet, NASA POWER, AgERA5,
     SSURGO, SoilGrids, Polaris), scheduled nightly/weekly and manual dispatch.
  5. *Real model tests* — scheduled/dispatch. `integration.yml` runs real APSIM and
     a DSSAT built from its public source (`validate_dssat.py` and the gridded
     `test_dssat_model_e2e.py`). Full gridded runs are verified locally.
- **Never invoke external tools by bare names:** Centralize discovery for `Rscript`,
  DSSAT (`dscsm048`, Rust `dssat-csm`), MPI (`mpirun`/`mpiexec`). When launching subprocesses, always
  pass the resolved absolute `Path` or string, never bare `'Rscript'` or `'dscsm048'`.
- **Behavioral contract tests over source inspection:** Parity tests must verify
  runtime behavioral contracts (functions, schemas, calculations) rather than scanning
  or grepping source text of sibling repositories. Skip gracefully when optional sibling
  packages are absent.
- **Environment pinning & diagnostics:** Workflows use pinned GitHub Actions, explicit
  Python (`3.11`) and R (`4.3`) versions, and produce JUnit XML (`--junit-xml=test-results.xml`).
  Always upload test logs and XML artifacts with `if: always()`.
- **Local pre-push command:** Every repository provides an executable `scripts/pre-push.sh`
  that runs the exact fast unit test suite executed by the PR CI lane. Run it locally
  before pushing.
- Offline analytical tests live in `tests/` and run without the DSSAT binary or
  a live sweep, on small committed fixtures in `tests/fixtures/`. Both language
  twins assert the same invariants; **keep the fixtures committed** and run both
  suites after touching analysis code.
- Declare Python dependencies in the repo's `requirements.txt` (e.g.
  `statsmodels` for Type-II variance, `seaborn`/`matplotlib` for figures,
  `openpyxl` for `.xlsx` metadata). A test or feature that needs a package the
  environment lacks is an incomplete change.

## 6. Data sources & caches

- Weather (DAYMET, NASA POWER, GRIDMET, …) and soil (SSURGO, gNATSGO,
  SoilGrids, …) are fetched per point and cached. Reuse the cache; do not
  re-download in a loop. Some single-pixel weather endpoints fail over open
  water — coastal/offshore cropland cells legitimately drop out.
- Landcover/cropland masks (NLCD class 82 = Cultivated Crops) come from a local
  raster or the MRLC WCS. Record the source year of any mask you build.
- **Coordinate Reference Systems (CRS):** Use geographic coordinates (EPSG:4326)
  for API downloads and point exchange. Use an appropriate projected/equal-area
  CRS (e.g., EPSG:6933, EPSG:5070) for grid spacing, distance, and area calculations.
- **Lazy loading:** Shared Python packages (e.g. `dssatutils`) use PEP 562 lazy
  loading in `__init__.py` to keep package import fast and avoid hard-failing when
  heavy optional GIS packages (xarray, rasterio) are absent.
- **External response types:** Soil and weather services may return numeric
  columns as character data. Coerce and finite-filter external numeric fields
  before `min`, `max`, comparisons, or fixed-width formatting, and keep an
  offline regression fixture that exercises the character-valued response.

## 7. Documentation discipline

- Keep READMEs honest: if a driver is not feature-equivalent to its twin, say
  so; do not claim parity you have not verified. Fix dangling references rather
  than leaving them (this file exists because several repos referenced it).
- When you change behavior, update the README and any cited section here in the
  same change.

## 8. Scientific assumptions & reference values

Model outputs feed scientific and policy-relevant conclusions, so assumptions
must be explicit and sourced — never silently asserted.

- **Reference/threshold values are user-supplied inputs, not asserted facts.**
  CI thresholds, fossil-fuel baselines, required percent-reductions, and the
  like are *illustrative placeholders* until set to the benchmark a given study
  targets. Shipped defaults (e.g. a `Reference target = 40` CI line) are
  placeholders; set them per study and document provenance in the manuscript.
- **Mark unverified domain constants.** Search-greppable markers (e.g. `VERIFY`)
  flag defensible defaults that materially affect results — facility capacities,
  crop oil content, emission factors, calorific values, benchmark CI lines.
  Replace them with study-specific data before publishing; do not let a
  placeholder become an implied result.
- **State the framework.** Where standards differ (CORSIA vs GREET vs RED II on
  soil organic carbon, co-product allocation, N₂O method), name the convention
  in code comments and outputs rather than hard-coding one silently.
- **Do not over-state precision.** Distinguish point estimates from uncertainty
  bands; report the basis (which treatment, which years, which input sources) of
  any aggregate.
- **Calibration discipline:** Keep parameter search spaces bounded within
  physiologically realistic ranges. Never calibrate cultivar coefficients to hide
  known weather, soil, or observation errors. Always validate with leave-one-environment-out
  (LOEO) or cross-validation rather than evaluating only on training sites.

## 9. Commits & changes

- Branch off the default branch; do not commit or push unless asked.
- Keep changes scoped; flag out-of-scope issues separately rather than bundling.
- Agent commits carry the co-author trailer their tool provides; do not
  hard-code a model name or version here.
