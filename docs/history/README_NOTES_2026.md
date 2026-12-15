# README notes, September–November 2026

Moved verbatim from the root README in December 2026; they record CI, parity
and synchronization history rather than current usage.

Local MPI scheduler and EnKF/forcing numerical checks are documented in
[MPI_ASSIMILATION_VALIDATION.md](../validation/MPI_ASSIMILATION_VALIDATION.md).

Native R parity tests now run separately on Linux, Windows and macOS, alongside
the Python platform jobs. CI passes the interpreter's native absolute path from
Python into R (including Windows) and uploads R JUnit XML and logs on failures.
Pytest package gates prioritize their own checkout's source to avoid testing a
different editable installation. Hosted results must be checked after publishing
changes; local macOS validation does not establish hosted Windows/Linux success.

The October 6 synchronization includes the final data serialization/repair fixes,
the native DayCent execution adapter and its R bridge regressions, and the neutral
missing-output penalty fix. Monorepo EnKF/forcing validation and self-contained
genotype fixtures are retained; older sibling versions do not overwrite them.

See [WEATHER_SOIL_PORTABILITY_VALIDATION.md](../validation/WEATHER_SOIL_PORTABILITY_VALIDATION.md)
for the October 6 corrections, local results and hosted-CI limits.

PRISM uses the native ACIS point backend in both data-package languages. Cache
identity includes coordinates and request metadata, and incomplete daily forcing
is rejected before publication. The gridded twins accept `prism_backend: "acis"`
(default) or `"nacse"` for CONUS rasters. See the data package's
[PRISM cache guidance](../../packages/cropmodel_data/README.md#prism-point-downloads-and-cache-integrity).

R 4.3 macOS CI explicitly installs and checks `RcppParallel` 5.1.10 after
dependency resolution because the archived `dtwclust`
binary used by `sensitivity` requires its TBB ABI. Both R workflows verify that
test dependencies load before installing local packages. Calibration parity
fixtures use a package-local Git attribute to retain their committed bytes on
Windows so provenance hashes agree;
APSIM subprocess tests resolve the actual Rscript interpreter, including `.exe`.

An existing Windows checkout may still hold CRLF fixture bytes from before
that attribute was applied. If the provenance-hash test fails, compare the
working files with the committed bytes and restore only verified line-ending
differences. Do not regenerate expected hashes or format fixed-width fixtures
to make the test pass.

The R CI jobs also run the platform-setting regressions after R setup. See the
[October 7 CI audit](../validation/VALIDATION.md#ci-behavior-audit--7-october-2026) for checked
behavior, clean-environment results and hosted validation limits.

The [October 12 CI review](../validation/VALIDATION.md#ci-failure-review--12-october-2026)
records the stale scheduled branch and the Windows Rscript regression fix.
R dependency inputs are evaluated as R expressions, so logical values must use
quoted uppercase `'TRUE'`. Multiline R regression code runs from a temporary
script file to avoid Windows command-line parsing failures.

Cloud review follow-up: the optional `cropmodel-cloud` wheel provides the shared
workflow CLI for gridded runs and dependent study validation/MILP/LCA stages.
See [cloud workflow and release boundaries](../../workflows/cloud/README.md#shared-workflow-contract-and-review-fixes-7-november-2026).
Native scientific R/Python APIs are unchanged; operational cloud workflows and R
launchers intentionally share the Python controller.
