testthat::test_that("independent language packages expose native features", {
  testthat::expect_true(is.function(cropmodelruntime::parse_summary))
  testthat::expect_true(is.function(cropmodelcalibration::validate_loeo))
  testthat::expect_true(is.function(cropmodeldata::process_weather_daymet))
})
