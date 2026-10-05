library(testthat)
test_that("native features are owned by the standalone package", {
  expect_identical(environmentName(environment(getExportedValue("cropmodelcalibration", "validate_loeo"))), "cropmodelcalibration")
  expect_identical(environmentName(environment(getExportedValue("cropmodelcalibration", "forecast_lai"))), "cropmodelcalibration")
  expect_identical(environmentName(environment(getExportedValue("cropmodelcalibration", "run_impact_atlas"))), "cropmodelcalibration")
})


test_that("owned default templates are installed", {
  withr::local_envvar(DSSAT_TEMPLATE_DIR = NA)
  template <- resolve_template_dir(list(), required = TRUE)
  expect_true(file.exists(file.path(template, "UFGA8201.MZX")))
  expect_true(file.exists(file.path(template, "BCGRO048.CUL")))
})
