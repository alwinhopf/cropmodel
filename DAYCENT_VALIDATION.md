# DayCent revision 491 integration implemented

Implementation is in C:\Users\alwin\Documents\GitHub\cropmodel on branch daycent-491-integration. Changes are uncommitted; existing provider and workflow edits have been preserved. The external DayCent installation was not modified or bundled into the packages.

## Delivered

- Python and R APIs for validated native weather and 13-column soil files; explicit soil enrichment, conservative layer refinement, site climate updates, longitude convention and provenance.
- Native management schedule generation, crop cloning, parameter changes to crop/site/sitepar/soil inputs, and ordered initialization/history/experiment restart execution.
- Native binary extraction through DDlist100, dated reports, explicit yield/carbon/N2O/water units, SOC depth and temporal basis, complete-year aggregation and multi-harvest observation matching.
- Geographic studies using point tables, boundaries, shared weather/soil providers, local dated cropland masks, isolated input bundles, parallel runs, cache, failure records and identity-preserving maps.
- Python/R gridded launcher routing and a prepared-manifest MPI runner.
- Shared calibration and site-holdout integration, runnable external-installation validator, guide and reusable local example study.

## Verification

Actual Windows revision 491 ran a short synthetic initialization/history/experiment chain for two cells: 2 successful cells, 10 neutral records, 5 maps; cache reuse passed. DDlist100 extraction, LHS and differential evolution calibration, and two site-holdout folds passed. Actual R execution and LHS calibration passed. These are software integration checks using synthetic observations, not scientific validation of DayCent predictions or adequate ecological spin-up.

All 14 shared calibration method families passed deterministic external-process adapter fixtures. Python runtime and calibration package suites passed (82 passed/2 skipped; 272 passed/13 skipped/4 deselected respectively at full-suite check). The final focused runtime/study suite passed, including boundary and raster mask selection. R data/runtime suites passed. Three independent clean Python wheels built and installed. Python and R gridded launchers both prepared two cells successfully.

## Broader gate failures and limits

The repository is not fully green. The data gate retains the baseline Windows R process-lock recovery failure. R calibration has four golden-hash assertions caused by existing CRLF/LF fixture byte differences; fixed-width fixture files were preserved. Workflow tests have seven existing CI configuration assertions, and gridded tests have two PRISM test-environment failures plus two R provider-cache subprocess-output failures. These files/features are outside this DayCent change and include concurrent pre-existing provider work. Logs and package status records are retained in this chat's work directory.

Linux/macOS binaries, live data downloads and real multi-node MPI were not executed. Provider conversion cannot supply missing scientific soil properties automatically: root/evaporation fractions, organic matter conversion, hydraulic properties and carbon/nutrient initialization must be declared and reviewed. Multiple crops in a year need explicit cycle identities. EnKF/state-forcing coupling remains the package's prototype feature and is not implemented for DayCent.

## Use

See DayCent_integration_guide.md for Python/R calls and configuration. DayCent_example_study.json references your external installation and local synthetic verification input files. It is a software example, not a production agricultural study. Sample output records/maps and machine-readable native/R validation results are supplied beside this report.
