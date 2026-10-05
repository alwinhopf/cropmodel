# Independent package version policy

Install the three cropmodel source packages together using install_local.py;
install their R twins in data/runtime/calibration order using install_local.R.
No DSSAT-named repository is part of the installation plan. Normal package
requirements describe compatible cropmodel and third-party versions; optional
study constraints remain supported. Updating Python source requires a new
process; R needs reinstalling and restarting. Future changes are owned here.

Preserve implementation/input/binary cache fingerprints and model-download
checksums. Record code versions, working changes, dependencies and study inputs
for scientific reproducibility. Do not change a study environment mid-run.
