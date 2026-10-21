# Optional soil PTFs and public-data validation

20 October 2026. Rosetta and euptfv2 are opt-in estimators. These comparisons do
**not** justify replacing valid supplied hydraulics or changing the default PTF.
See [the hydraulic policy](SOIL_HYDRAULIC_GAP_FILLING.md) for source conventions.

## Implemented interfaces

Python and R export `predict_soil_hydraulics` and `fill_soil_hydraulics`.
Prediction returns scientific estimates on a **fine-earth volumetric basis**;
filling preserves supplied limits, converts only missing estimates to whole-soil
fractions using `cfvo` volume percent, and rejects conflicting ordering. No new
horizon is created. Optional PTFs never apply the legacy 0.04 capacity floor.

| Method | Inputs | Implementation and uncertainty |
|---|---|---|
| `saxton_rawls` | USDA sand/clay %, SOC % | Published 2006 coefficient; OM=1.724×SOC is explicit; no supplied uncertainty |
| `rosetta` | USDA texture; optionally fine-earth BD | Rosetta3, author package `rosetta-soil==0.3.2`; model codes 2/3; correlated bootstrap curves retained |
| `euptfv2` | USDA texture, mean depth in cm; optional SOC and fine-earth BD | Author R package `euptf2` 1.0.0; predictor-specific VG and conductivity forests |

Silt can be calculated as 100−sand−clay when only those two fractions are
provided; this closure is recorded. No fixed texture, carbon or density is
invented. `bdod` means **fine-earth g/cm³**, `soc_pct` means carbon mass percent,
and `depth_mid_cm` means mean depth in cm. `DEPTH_M` in euptf2 also means mean
depth in **cm**, despite its name. SoilGrids raw scaled integers are not these
normalized inputs.

Rosetta can explicitly condition on `theta33` and optionally `theta1500`, with
BD and `conditioning_basis="fine_earth"`, using
`condition_on_retention=True` (R: `TRUE`). This enables model codes 4/5.
These inputs must already be fine-earth fractions at the named suctions.
Filling accepts the row flag `ptf_condition_on_retention`. It does not silently
reinterpret supplied DSSAT limits as laboratory measurements. Benchmarking
always disables conditioning to avoid predicting a target from itself.

Curve heads use water density 1000 kg/m³ and gravity 9.80665 m/s²:
1 kPa = 10.19716213 cm. Thus 33/1500 kPa are distinct from euptfv2's native point
targets of 330/15000 cm. VG outputs use the former; separate `theta_330cm` and
`theta_15000cm` columns and their quantiles use the latter. `SSKS` is cm/h.
Native point heads and forest identifiers are recorded; these intervals are
never relabelled as exact 33/1500-kPa intervals.

Rosetta point estimates are means of bootstrap **water-content predictions**,
with 5th/95th percentiles from the same joint parameter ensemble. They are model
intervals, not total observational prediction intervals. Any invalid bootstrap
curve rejects the prediction rather than silently trimming its distribution.
euptfv2 reports native quantile-regression-forest intervals for point predictions
and marginal VG parameter quantiles. Marginal parameter bounds are not combined
into a fictitious joint retention interval. Uncertainty is not recalibrated on
the benchmark observations.

```python
import pandas as pd
from cropmodel_data import predict_soil_hydraulics, fill_soil_hydraulics

layers = pd.DataFrame([dict(sand=40, silt=40, clay=20, bdod=1.4,
    soc_pct=1, depth_mid_cm=15, cfvo=10, SLLL=0.10)])
estimates = predict_soil_hydraulics(layers, method="rosetta")
filled = fill_soil_hydraulics(layers, method="rosetta")  # SLLL remains 0.10
```

`soil.hydraulics.ptf` (or row `ptf_method`) selects the shared resolver's
estimator; the default remains `saxton_rawls`. Provider paths with authoritative
curves or explicit legacy formulas keep their own documented selection policy.
This is not a claim that a configuration switch replaces every source's physics.
Native PTF conductivity is available in the prediction API; the gap-filling API
fills LL/DUL/SAT only. Existing provider conductivity policies are unchanged.

## Installation and reproducibility

Use Python 3.11+ for Rosetta. Install the data package's `ptf` extra, or
`validation` extra for public archive extraction, in the chosen interpreter.
Other data functions retain Python 3.9 support and do not import optional PTFs.
The `validation` extra adds `py7zr`; no model is downloaded during prediction.

Install euptf2 in R from this exact source revision:

```r
# Run in the selected R installation. Dependencies include ranger, plyr,
# stringr, data.table, Rdpack and jsonlite; do not replace unrelated libraries.
remotes::install_github(
  "tkdweber/euptf2@5075f3300603a2a781e47c7e79db11dad5553cf9",
  upgrade="never")
```

`CROPMODEL_EUPTF_R_LIBRARY` optionally adds an isolated R library. `RSCRIPT`
selects an absolute Rscript executable through shared discovery. R callers set
`CROPMODEL_PYTHON` or `options(cropmodel.python=...)` to the matching interpreter.
The models are external dependencies, not vendored training/model files.
Version checks enforce Rosetta 0.3.2/euptf2 1.0.0; install the specified euptf2
revision because a package version alone cannot verify a source commit.

R/Python parity note: both public APIs use the same optional author backends.
The R API calls the Python bridge; euptfv2 then runs native R in a subprocess.
The single-row euptf2 dimension-drop bug is handled by duplicating the query and
discarding only the duplicate output. The shared R JSON bridge now preserves
full numeric precision in both directions. Validation `.R` entry points invoke
their `.py` twins, so data selection and scoring are shared, not reimplemented.

From the repository root, using the selected absolute Python interpreter:

```powershell
& $Python -m pip install -e './packages/cropmodel_data[validation]'
& $Python workflows/scripts/validate_public_soil_ptfs.py --download --output validation/ptf-measured
& $Python workflows/scripts/validate_public_dssat_soils.py --installation C:/DSSAT48 --output validation/ptf-dssat
```

`$Python` must first be set to that interpreter's absolute path. The model
workflow currently requires a Windows DSSAT installation with `DSSATPRO.v48`.
The measurement workflow is platform-independent. Downloads are reused and
SHA-256 checked; the DSSAT data revision and per-file hashes are pinned in
`workflows/scripts/public_dssat_soil_inputs.json`. Runs are isolated, logged and
hashed. Choose a new output folder when scientific inputs change.

## Laboratory benchmark: evidence and limits

The [Hohenbrink et al. public collection](https://doi.org/10.5880/fidgeo.2023.012)
contains 572 cores (CC-BY-4.0). Only measured retention and measured KSAT are
references; supplied fitted curves and fitted conductivities are not treated as
observations. USDA texture columns are used, not German particle-size classes.
The authors describe new measurements, but record-level independence from the
original PTF training sets has not been independently established.

211 cores have all common comparison predictors and known stone content.
Unknown stone content is excluded, not replaced with zero. The primary cohort
is confirmed stone-free. The additional stony cohort assumes nonporous mineral
fragments of density **2.65 g/cm³ (VERIFY for a study)**: stone *mass* fraction
is converted to volume with measured core BD, and BD is converted to fine-earth
BD. Carbon is treated as fine-earth mass percent. This is an assumption-based
sensitivity cohort, not equivalently strong validation evidence.

Measurements are interpolated in pF only when bracketed within 0.5 pF units;
there is no extrapolation. This bound is an explicit analysis choice, not a
universal scientific tolerance. Change `--max-pf-gap` for a labelled sensitivity
analysis. Sample depth is not horizon thickness, so available water is reported
in mm per metre, not as measured whole-profile storage.

Samples in the same 0.1-degree cell or sharing reported disturbed-sample
predictors stay together. There are six conservative groups in the common-input
cohort. Metrics give groups equal weight; uncertainty in aggregate errors uses
whole-group bootstrap resampling. Results are stratified by stone basis, region,
texture, depth and Saxton applicability screen. Published models are fixed: no
fitting or test-driven model selection is called cross-validation here.

Initial run, 20 October 2026, common prediction support:

| Comparison | Saxton–Rawls | Rosetta3 | euptfv2 VG |
|---|---:|---:|---:|
| 33-kPa RMSE, confirmed stone-free (26 cores, 4 groups), m³/m³ | 0.079 | 0.059 | 0.069 |
| 33-kPa RMSE, all eligible basis cohorts (201 cores, 6 groups), m³/m³ | 0.069 | 0.076 | 0.066 |
| log10 Ksat RMSE, confirmed stone-free (24 cores, 4 groups) | 1.477 | 1.140 | 1.664 |

Two Rosetta core predictions failed strict bootstrap-curve validity. Failure
records remain in the report, and comparative scores use common supported
samples. The confirmed stone-free subset has only **one** usable dry-end/AWC
comparison under the interpolation rule: it cannot establish wilting-point or
available-water predictive accuracy. Across the assumption-based combined
cohort, 24 dry-end comparisons are available.

Rosetta's nominal 90% bootstrap interval covers about 55% of the stone-free
33-kPa observations (group-weighted). euptfv2's native 330-cm point interval
covers about 68% of its corresponding stone-free observations. These are
different targets and uncertainty constructions. Neither is evidence of
calibrated 90% predictive coverage. Conductivity errors are large for all three
methods; lab structure/macropores are not captured reliably by texture alone.

## DSSAT experiments

Public examples from [DSSAT's data repository](https://github.com/DSSAT/dssat-csm-data)
at revision `6f83f1f0197c3e0afee5467a2a4a77249e27a6de`:
Zaragoza, Spain, 1995 and 1996 (`SIAZ9501`, `SIAZ9601`), and Piracicaba, Brazil,
2002 (`BRPI0202`). There are 25 treatments across three site-years.

Nine scenarios per experiment completed: supplied hydraulics, illustrative
available-capacity −10%/+10%, and each PTF with retention-only and
retention-plus-conductivity changes. That is **27 experiment runs / 225 treatment
runs**, with fixed cultivar, weather, management and initial-condition inputs.
The local executable identified itself as DSSAT 4.8.5.017 prerelease; its hash
and exact inputs accompany the report. No cultivar was fitted to hide soil errors.

| Hydraulic replacement | Yield RMSE, kg/ha, equal site-year weight |
|---|---:|
| Supplied baseline | 1230 |
| Saxton retention only / plus K | 1414 / 1642 |
| Rosetta retention only / plus K | 1408 / 1322 |
| euptfv2 retention only / plus K | 1279 / 1302 |

The baseline performs better overall here. Existing soil/cultivar calibration
may advantage it; these historical examples do **not** establish independent
out-of-sample validity. Years are reported separately. The ±10% scenarios are
sensitivity bounds, not confidence limits, and are not used to tune defaults.

Brazilian soil-water comparisons match dates and native SWnD variable codes;
they remain exploratory until measurement depth support is independently
verified against DSSAT's internally subdivided layers. Drainage and water-balance
outputs are sensitivity results because these files supply no measured drainage.
Brazil also exceeds Saxton clay-domain limits and is outside euptfv2's European
training geography. The report retains those limitations rather than selecting
a universal winner.

Reports and per-sample/per-treatment CSVs live under the requested ignored
output directories. These runs validate operation and provide initial empirical
evidence; they do not certify every soil source, climate, crop, or region.

## References

- [Saxton & Rawls (2006)](https://doi.org/10.2136/sssaj2005.0117).
- [Official Rosetta implementation](https://github.com/usda-ars-ussl/rosetta-soil)
  and [Rosetta3 paper](https://doi.org/10.1016/j.jhydrol.2017.01.004).
- [euptfv2 paper](https://doi.org/10.5194/gmd-14-151-2021) and
  [author implementation](https://github.com/tkdweber/euptf2).
- [Hohenbrink et al. measurement methods](https://doi.org/10.5194/essd-15-4417-2023).
