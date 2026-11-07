# Cropmodel workflow tools

These tools install and verify packages/ in this monorepo. Run from the repository
root; default workspace arguments identify that root automatically. CI definitions
live in ../.github/workflows and use one checkout with the ordinary GitHub token.
There are no sibling source checkouts or private read-token secrets.

- scripts/install_local.py and install_local.R install local Python/R packages.
- scripts/validate_workspace.py runs all four offline gates and records results.
- scripts/check_public_api.py verifies packaged inherited function inventories.
- scripts/check_wheels.py builds isolated sources and rejects retired imports.
- The CI requirements also install `workflows/cloud`. The isolated wheel check
  imports the cloud modules used by consumer applications and checks the four
  worker/orchestrator scripts, so source-tree imports cannot conceal packaging
  omissions. All four package builds must be included in a coordinated release.
- scripts/validate_r_contracts.R validates the installed R/Python task bridge.
- scripts/validate_all_apsim.py runs all eleven operational model checks.
- scripts/validate_dssat.py compares explicit model execution with the adapter.
- scripts/validate_public_soil_ptfs.py benchmarks fixed PTFs against DOI-pinned
  laboratory measurements with geographic grouping and explicit volume bases.
- scripts/validate_public_dssat_soils.py runs isolated, fixed-cultivar public maize
  comparisons using an explicit Windows DSSAT installation. R twins use the same
  implementation and arguments. See the [soil validation guide](../packages/cropmodel_data/SOIL_PTF_VALIDATION.md).

Examples and tests use committed small inputs. Model downloads/caches and validation
output are ignored. Historical reports in docs/history describe previous layouts;
../README.md and ../VALIDATION.md describe the current repository.

For the complete offline gate, run the root `scripts/pre-push.sh`. It includes
both workflow test directories. Workflow and gridded tests use
`-m "not slow and not integration"`; package tests use
`-m "not slow and not live"`. Excluding only `live` does not exclude the gridded
provider tests in `test_e2e_comprehensive.py`, which carry the `integration` mark.
