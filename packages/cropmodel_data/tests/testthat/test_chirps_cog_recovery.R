test_that("future COG dates are not treated as transport failures", {
  safe_end <- Sys.Date() - 2
  expect_equal(tail(cropmodeldata:::.chirps_v3_cog_dates(as.integer(format(safe_end, "%Y"))), 1), safe_end)
  expect_length(cropmodeldata:::.chirps_v3_cog_dates(as.integer(format(Sys.Date(), "%Y")) + 1L), 0)
})

test_that("COG recovery preserves successes and nodata, and uses the same product", {
  dates <- as.Date("2010-03-01") + 0:2
  raster <- terra::rast(nrows = 1, ncols = 1, nlyrs = 3,
                        xmin = 29.5, xmax = 30.5, ymin = -0.5, ymax = 0.5)
  terra::values(raster) <- matrix(c(11, 22, 33), nrow = 1)
  terra::time(raster) <- dates
  path <- tempfile(fileext = ".nc")
  on.exit(unlink(path), add = TRUE)
  terra::writeCDF(raster, path, overwrite = TRUE)
  helper <- cropmodeldata:::.recover_chirps_v3_cog_failures
  env <- new.env(parent = environment(helper))
  calls <- list()
  env$.download_chirps_v3_file <- function(...) {
    calls[[length(calls) + 1L]] <<- list(...)
    path
  }
  environment(helper) <- env
  got <- helper(c(1, NA, NA), c(1, 0, 1), dates, "P", 0, 30, 2010,
                "sat", "final", tempdir())
  expect_equal(got, c(1, 22, NA))
  expect_equal(calls[[1]], list(2010, 3L, tempdir(), "sat", "final", "monthly_netcdf", "p05"))

  env$.download_chirps_v3_file <- function(...) stop("must not fetch successful nodata")
  expect_equal(helper(c(1, NA, NA), c(1, 1, 1), dates, "P", 0, 30, 2010,
                      "rnl", "final", tempdir()), c(1, NA, NA))

  env$.download_chirps_v3_file <- function(...) NULL
  expect_error(helper(c(1, NA, NA), c(1, 0, 1), dates, "P", 0, 30, 2010,
                      "rnl", "final", tempdir()), "recovery unavailable")
  env$.download_chirps_v3_file <- function(...) path
  expect_error(helper(c(1, NA, NA), c(1, 0, 1), dates + 31, "P", 0, 30, 2010,
                      "rnl", "final", tempdir()), "recovery missing dates")

  terra::values(raster) <- matrix(c(11, NA, 33), nrow = 1)
  terra::writeCDF(raster, path, overwrite = TRUE)
  expect_equal(helper(c(1, NA, NA), c(1, 0, 1), dates, "P", 0, 30, 2010,
                      "rnl", "final", tempdir()), c(1, NA, NA))
})
