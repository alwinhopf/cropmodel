library(testthat)
test_that("native features are owned by the standalone package", {
  expect_identical(environmentName(environment(getExportedValue("cropmodelruntime", "parse_summary"))), "cropmodelruntime")
  expect_identical(environmentName(environment(getExportedValue("cropmodelruntime", "yyddd_to_date"))), "cropmodelruntime")
  expect_identical(environmentName(environment(getExportedValue("cropmodelruntime", "create_master_grid_points"))), "cropmodelruntime")
})
