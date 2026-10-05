# cropmodelcalibrator retirement — 5 October 2026

cropmodel_calibration is the sole calibration implementation. Python imports use
cropmodel_calibration; R imports use cropmodelcalibration; the command is
cropmodel-calibrate. APSIM support is built in; no extension package is required.

All 63 study files from the four former study folders are preserved
in this repository. Intentional differences migrate provider names and paths to
the independent cropmodel stack. The previously missing config_apsim_example.yaml
is now included. All previous behavioral Python test names are represented in the
consolidated suite; only retired namespace/checkout tests were excluded.

The former checkout, its Git history, uncommitted changes and generated files are
preserved at `/Users/alwinhopf/Documents/GitHub-retired/cropmodelcalibrator-20261005`. It has been moved outside the active GitHub workspace,
not deleted irrecoverably. Its obsolete shared-DSSAT-core forwarding checks and
compatibility-only tests are preserved there, not shipped in the new package.
The old distribution was uninstalled from both managed Python environments;
reinstalling cropmodel-calibration restores its CLI after removing the old shim.

Calibration package CI checks out only calibration, data and runtime. It declares
private sibling access explicitly; combined checks remain in cropmodel_workflows.
The old compatibility workflow no longer exists in the active workspace.

No commit, push or GitHub repository deletion/archival was performed. Publish the
consolidated repository and migrate any external old-name consumers before
archiving/removing the old GitHub repository. Original DSSAT repositories retain
their historical adapters; APSIM users of those old repositories should migrate
to this package.

## Completed validation

239 Python tests passed with imports of cropmodelcalibrator and all old DSSAT
packages blocked (13 optional/platform skips, 4 slow tests deselected). Native R
passed 605 assertions with no retired namespace loaded (2 documented skips).
All three clean cropmodel wheels passed public API checks with retired imports
blocked. The consolidated CLI works, and cropmodelcalibrator is absent from the
managed Python package inventory. Calibration CI YAML has exactly the intended
three checkouts in each lane. No model-format files were reformatted.
