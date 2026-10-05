library(testthat)
test_that("native features are owned by the standalone package", {
  expect_identical(environmentName(environment(getExportedValue("cropmodeldata", "process_weather_daymet"))), "cropmodeldata")
  expect_identical(environmentName(environment(getExportedValue("cropmodeldata", "process_soils_soilgrids"))), "cropmodeldata")
})
