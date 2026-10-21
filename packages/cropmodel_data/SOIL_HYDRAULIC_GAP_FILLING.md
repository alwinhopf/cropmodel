# Soil hydraulic gap filling: evidence and implementation

19 October 2026. The investigation below informed the shared R/Python hydraulic
resolver and adapter corrections described here. Existing SOL files and completed
study results are not rewritten. This document supplements
[the provider edge-case audit](PROVIDER_EDGE_AUDIT.md).

## Conclusion

Share a **source-aware selection and validation policy** across providers. Do
not apply one equation unconditionally to every soil. Saxton & Rawls is already
used widely, but equation inputs, applicability, source hydraulic information,
depth coverage and existing fallback behavior differ. No Easton implementation
was found in the owned soil modules; the implemented name is Saxton & Rawls.

First distinguish missing hydraulic properties from missing predictor data or
missing horizons. A pedotransfer function (PTF) can estimate water retention from
available soil properties; it cannot recover an unobserved layer without further
assumptions. A network failure is not evidence that an observation is missing.

## Initial audit findings by adapter

These describe the pre-fix adapters, not claims about every variable in
the upstream databases. Each listed family has native R/Python implementations,
except neutral API paths using the documented bridge.

| Adapter family | Current hydraulic path | Recommended treatment |
|---|---|---|
| SoilGrids local/online, neutral SoilGrids API | Texture + OM go into the shared Saxton–Rawls implementation. The neutral API labels hydraulic estimates in provenance. | Keep an explicit PTF option; add an option for SoilGrids water-retention products after verifying product versions, units and coverage. |
| Ordinary SSURGO and gNATSGO | Aggregate texture/OM/BD, then estimate limits with Saxton–Rawls. They do not currently prefer the source tension-water fields. | Offer validated source tension values first, with component/depth weighting and coverage diagnostics; use PTF only for unresolved values. |
| SSURGO Alderman | Source tension values, PTF fallback, density-derived saturation, additional filling and numerical floors. A coefficient intentionally differs from the common PTF. | Preserve the legacy coefficient option; repair observation-selection parity independently. Record every default/fill rather than treating it as an observation. |
| POLARIS | Published van Genuchten parameters supply limits at 33/1500 kPa; texture/OM PTF fills missing limits; numerical floors follow. | Keep usable curve-derived values. Validate the curve parameters, units and joint ordering before fallback. These mapped parameters are estimates, not site measurements. |
| HiHydroSoil | Uses supplied hydraulic rasters; prefers pF2.5 for DUL and falls back to pF2.0. Applies numerical floors, derives BD from saturation; missing carbon can become 1% SOC. | Preserve valid supplied hydraulics, identify the selected suction, and make carbon/density assumptions explicit. The product itself is PTF-derived. |
| HWSD, OpenLandMap, SLGA, WISE30sec, GSDE, China, SLC, ESDB | Shared texture/OM hydraulic estimation; regional raster wrappers require harmonized input rasters. | Common PTF machinery is appropriate after units, depth, texture definition and domain checks. Missing texture/OM must not silently become generic values. |
| WoSIS and FEBR | Processed profile CSVs are passed through `add_physics_texture`, which overwrites SLLL/SDUL/SSAT even if supplied. | Extend the harmonized schema to preserve quality-controlled retention observations, including their suction, basis and method. Estimate only missing fields. |
| iSDAsoil and LUCAS | Texture PTF, with some fixed OM/BD/texture defaults and documented extrapolation below observed depths. | Separate hydraulic estimation from depth extrapolation; report both. Missing predictors need a chosen imputation policy. |
| AgMIP/Han and supplied DSSAT profiles | Import existing SOL profiles rather than rebuilding all water limits. | Preserve valid supplied limits and their provenance. Validate and flag gaps; do not silently replace the profile's hydraulic model. |

Upstream opportunities are real: [WoSIS documents volumetric retention fields](https://docs.isric.org/globaldata/wosis/faq-wosis.html),
and [ISRIC provides mapped retention at three suction levels](https://isric.org/news/updated-soilgrids-and-wosis-web-platform-released/).
The latter are spatial predictions, not additional independent observations.
[HiHydroSoil is also derived from soil maps and PTFs](https://www.futurewater.eu/solutions/hihydrosoil/).

## Methods worth supporting

| Method | Useful when | Limit and proposed role |
|---|---|---|
| Compatible field/laboratory or source hydraulic values | Valid values exist at the needed depth, suction and volume basis | Preferred after quality checks. Preserve whether a value is measured, survey-estimated or mapped. |
| Existing retention curve | Valid van Genuchten or other curve parameters are supplied | Evaluate at explicitly selected suctions; do not mix kPa and cm-head units. Check parameter validity and output ordering. |
| Saxton & Rawls (2006) | Suitable mineral soils with sand, clay and OM | Transparent baseline, already implemented. Add applicability flags and separate the published calculation from compatibility floors. |
| Rosetta | Texture, optionally BD and one/two retention points | Useful alternative when OM is missing, and for conditioning on available retention points. Provides uncertainty; adds a model/version dependency. |
| euptfv2 | European soils with texture and depth, optionally OC, BD and chemistry | Strong regional candidate with uncertainty estimates and several predictor combinations; not a universal replacement for tropical/global soils. |
| Within-profile interpolation or matching donor profiles | Small isolated gaps with adequate neighboring or comparable observations | Explicit secondary option; bound depth/distance, preserve horizon transitions, never extend across known bedrock automatically. |
| Texture-class lookup | Only a texture class remains | Low-information, opt-in screening fallback. Return uncertainty and label the estimate. |

[Saxton & Rawls (2006), DOI](https://doi.org/10.2136/sssaj2005.0117),
[Table 1 and development-data description (PDF)](https://rashms.com/wp-content/uploads/2021/08/soil-characteristics-by-texture-and-organic-rawls.pdf)
use texture fractions and OM percent. Development excluded OM above 8%, clay
above 60%, and BD outside 1.0–1.8 g/cm³; the authors explicitly caution against
applying the equations above 8% OM. This supports domain flags, not clipping
inputs to the boundary. Tropical, organic, strongly structured or compacted soils
need particular validation. Density/gravel corrections must match the intended
soil-volume basis.

[Rosetta's official implementation](https://github.com/usda-ars-ussl/rosetta-soil)
supports hierarchical predictor sets and returns parameter estimates and
uncertainty. [euptfv2](https://gmd.copernicus.org/articles/14/151/2021/)
provides retention, available-water and conductivity predictions with uncertainty,
using European training data and multiple predictor combinations. Neither has
been benchmarked against this workspace's study soils in this investigation.

## Decisions that must precede filling

1. **Define the target.** DSSAT's DUL and LL refer to field drainage and crop
   extraction limits; fixed laboratory suctions are proxies. Retain both 10-kPa
   and 33-kPa observations when available and record the chosen DUL convention.
   See the [DSSAT measurement guidance](https://dssat.net/wp-content/uploads/2011/10/DSSAT-vol4.pdf).
   HiHydroSoil pF2.0 and pF2.5 are different targets, not interchangeable aliases.
   They correspond to 100 and 316.23 cm water head, not exactly 10 and 33 kPa.
   The shared van Genuchten evaluator uses standard gravity 9.80665 m/s² and
   water density 1000 kg/m³: 1 kPa = 10.197162 cm, so 33/1500 kPa correspond
   to 336.51/15295.74 cm. Declare the alpha units: Rosetta uses cm⁻¹, whereas
   [POLARIS publishes log10(alpha in kPa⁻¹)](https://github.com/chaneyn/polaris_api_client).
   POLARIS therefore uses pressure directly after log decoding. The external
   review's assertion that both products use cm⁻¹ is incorrect.
2. **Normalize units and basis.** Volumetric fraction, volumetric percent and
   gravimetric percent differ. Modern SSURGO `wtenthbar`, `wthirdbar` and
   `wfifteenbar` fields are whole-soil volumetric percent according to the
   [NRCS data dictionary](https://sdmdataaccess.nrcs.usda.gov/documents/TableColumnDescriptionsReport.pdf).
   Their conversion by `/100` is appropriate; do not multiply them by BD again.
   Raw laboratory gravimetric observations require a documented density/basis
   conversion. Do not apply rock-fragment correction twice.
   Fine-earth (<2 mm) PTF retention is converted to whole-soil fractions with
   `(1 - Rv)` when coarse-fragment **volume** is known, assuming nonporous
   fragments. SSURGO `fragvol` is already volume percent; it must not undergo
   a mass-to-volume conversion. WoSIS/FEBR laboratory values need an explicit
   method/basis declaration. Canonical processed DSSAT columns default to
   whole-soil volumetric fractions; unknown raw laboratory methods must be
   harmonized before import.
   [SoilGrids retention maps](https://docs.isric.org/globaldata/soilgrids/SoilGrids_faqs_01.html)
   `wv0010`, `wv0033`, `wv1500` use cm³/dm³, equivalent to **10⁻³ cm³/cm³**
   per map unit, and require `/1000`, not `/100`. The external review's
   “10⁻¹ cm³/cm³” wording is dimensionally inconsistent.
3. **Separate OC from OM.** The current factor 1.724 is an assumption, not a
   measurement. Keep its provenance and allow an explicit study convention;
   missing OM is not zero. Validate sand+silt+clay and particle-size definitions.
4. **Preserve compatible information.** A valid observation at the same target
   should survive filling of another field. If the proposed combination violates
   `0 < LL < DUL < SAT <= 1`, report a conflict rather than silently overwriting
   the observation. SAT from `1 - BD/particle_density` is an estimate; the usual
   mineral particle density cannot be assumed for every organic soil.
5. **Treat available water as a derived quantity.** For consistent volumetric
   limits, layer storage in mm is `(DUL - LL) * thickness_mm`. Known AWC plus one
   endpoint can determine the other only when suction, depth, salinity and
   fragment conventions agree. AWC alone cannot identify both endpoints.
6. **Keep conductivity separate.** The common SOL writer currently uses a
   texture-exponential conductivity fallback, while USDA adapters use a
   Saxton–Rawls conductivity function. Estimating retention does not validate
   Ksat. Retain the source/method and validate conductivity independently.

## Concrete findings motivating the fixes

- **Alderman observation-selection mismatch:** Python `_calc_sdul_measured`
  previously returned early when `wthirdbar_r` was missing, before using a valid
  `wtenthbar_r` for coarse texture. Native R selects the latter. A synthetic
  90% sand / 5% silt / 5% clay layer with 12% water at 10 kPa and no 33-kPa
  value returned `None` in Python; the R expression yielded `0.12`. This is a
  targeted parity correction, separate from changing any PTF coefficient.
- **Published versus legacy coefficient:** common and POLARIS PTFs use
  `-0.027 * clay_fraction * OM_percent` in the initial 33-kPa estimate;
  Alderman uses `-0.013`. The latter was explicitly retained in the previous
  audit. With sand 40%, clay 20%, OM 2%, and no coarse fragments, an equal-OM
  comparison gives DUL **0.27411 versus 0.28182** (about **7.71 mm/m** difference).
  This is an arithmetic comparison, not an observed error or yield effect.
- **Numerical safeguards change the soil:** the common PTF floors LL at 0.02
  and DUL−LL at 0.04. POLARIS/HiHydroSoil also impose a saturation gap. These
  affect valid supplied values as well as estimates in some paths. A 0.04
  minimum implies at least 40 mm/m available water. Existing comments associate
  the floor with DSSAT crashes; this investigation did not establish it as a
  universal model requirement. Nonzero, ordered hydraulic limits protect
  denominators involving DUL−LL and SAT−DUL; **0.04 is an agronomic heuristic,
  not the solver's required spacing**. Strict policy accepts smaller positive
  gaps, including 0.01–0.02. Serialized three-decimal values must also remain
  ordered. No universal 0.005/0.01 epsilon is asserted. Legacy policy retains
  the compatibility floors with pre/post provenance; adjustments are not
  observations.
- **Missing inputs can become plausible-looking values:** examples include BD
  1.4 in USDA paths, SOC 1% in HiHydroSoil, OM 1% in LUCAS, and generic texture
  values for partially missing iSDAsoil layers. These need explicit opt-in or
  replacement by an estimator supporting the available predictors.
- **Missing limits are not the same as missing horizons:** retain the recently
  added complete-profile guard. Run any approved property-level gap filling
  before it, and reject profiles still lacking essential information. Do not
  weaken completeness checks to make more SOL files pass.

Code entry points: `soil_soilgrids_online.py::_calculate_soil_physics`,
`soil_raster_common.py::add_physics_texture`, `soil_ssurgo.py::_saxton_rawls`,
`soil_ssurgo_alderman.py::_calc_sdul_measured`,
`soil_polaris.py::water_limits`, `soil_hihydrosoil.py::process_soils_hihydrosoil`,
and their files under `R/cropmodeldata/R/`.

## Implemented policy and remaining research

The shared `soil_hydraulics` modules implement:

- Property-level preservation and filling for harmonized raster/profile inputs,
  including WoSIS/FEBR; invalid joint combinations fail instead of replacing a
  supplied endpoint. No horizons are invented by the resolver.
- A named `published` Saxton–Rawls coefficient and `alderman_legacy` coefficient
  (-0.027 versus -0.013 on clay × OM at 33 kPa), domain flags, explicit unit and
  fine-earth/whole-soil conversion, and validated van Genuchten parameters.
- `soil.hydraulics.policy: legacy` (default compatibility floors) or `strict`
  (no heuristic floors; reject missing, unordered or unserializable limits).
  Compatible supplied canonical SLLL/SDUL/SSAT are preserved under either policy.
  POLARIS, HiHydroSoil and Alderman retain their historical floor behavior only
  under `legacy`, recording the change separately.
- `soil.hydraulics.missing_predictors: error` by default. Adapters which formerly
  invented density/carbon/texture can use explicit `legacy` defaults with
  warnings. Harmonized profile/raster imports still require complete physical
  attributes. LUCAS and iSDAsoil retain their documented depth extrapolation;
  this is separate from hydraulic gap filling and appears in their sidecars.
- Ordinary SSURGO/gNATSGO fetch source tension fields and use them only with
  complete contributing component/horizon coverage. Coarse textures prefer
  available 10-kPa values; otherwise DUL uses 33 kPa. No extra fragment or
  density conversion is applied to those volumetric-percent fields.
- Generated `.SOL.hydraulics.json` sidecars record available per-field methods,
  input units/basis, estimates/adjustments, three-decimal written values and the
  SOL SHA-256. Source version and uncertainty are not invented when unavailable.
  A sidecar is valid only for its matching SOL hash.
- SoilGrids/HWSD mappings are published from successful profiles only; a run
  with no usable profiles fails rather than publishing a misleading mapping.
- The shared Saxton conductivity fallback converts whole-soil limits back to
  fine-earth limits and uses the nonporous fragment-volume correction
  `(1-Rv)/(1+Rv/2)` (equations 19 and 22 of Saxton & Rawls). A supplied Alderman
  conductivity bypasses estimation. Conductivity retains its 33-kPa input even
  when the chosen DUL uses 10 kPa; missing 33-kPa water is estimated separately.
  Incompatible fine-earth limits fail instead of being clipped into agreement.
  The conductivity output clamp of 0.001–999 cm/h is a compatibility policy,
  not a statement of measurement precision or regional predictive accuracy.

Harmonized profiles can supply `SLLL`, `SDUL`, `SSAT`, optional per-field
`*_units`, `*_basis`, `*_method`, and `dul_kpa` (10 or 33). Row-wide
`hydraulic_units`, `hydraulic_basis`, `hydraulic_method` are also accepted.
Fine-earth values require `cfvo` volume percent; when the column is absent,
the zero-fragment assumption is recorded. An explicitly missing `cfvo` is
not zero and cannot support a fine-earth conversion.
Mapped `wv0010/wv0033/wv1500` columns are supported in this harmonized resolver
with a mandatory `retention_basis`; acquisition of additional SoilGrids raster
products remains a separate extension, not a claimed live integration.

The subsequent optional estimators and public-data benchmarks are described in
[SOIL_PTF_VALIDATION.md](SOIL_PTF_VALIDATION.md). Rosetta/euptfv2 now have shared
R/Python interfaces, measured-data comparisons and controlled DSSAT runs.
Donor interpolation and uncertainty recalibration remain separate research work;
the public benchmarks do not establish universal predictive validity.

Remaining source-specific extensions include:

1. Verify product-specific volume bases, methods, versions and spatial/depth
   coverage before acquiring additional mapped retention products. A scale
   conversion alone does not establish their compatibility with DSSAT limits.
2. Extend the initial measured-data benchmark to independently documented dry-end
   observations, full profiles and field water balances. The current public
   collection has limited stone-free dry-end coverage; native soil-water variable
   codes alone do not establish matching observation depth support.

For source comparisons, provide two explicitly different experiments: one using
each source's best supported hydraulics, and one applying the same eligible PTF
to comparable basic properties. Otherwise source differences are confounded with
PTF and gap-filling choices. Shared ancestry of mapped products also means that
agreement among sources is not independent validation.

## Verification scope

Read the native adapters and their R counterparts, reviewed the primary/official
sources linked above, and ran small synthetic calculations. Local probe outputs
are in the ignored `validation/soil-hydraulics-investigation*` files. Mirrored
offline regression tests exercise source preservation, partial filling, units,
fragment scaling, coefficient variants, curve heads and ordering policies.
The optional PTF implementation and later empirical verification are documented
separately in the linked report. Existing study configurations and generated
SOL files are unchanged. Live retention-product integration and reproduction of
every historical DSSAT crash are not established by these checks.
