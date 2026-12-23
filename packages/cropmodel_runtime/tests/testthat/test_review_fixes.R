# R twins of the December 2026 cases in tests/test_review_fixes.py.
fixes_root <- normalizePath(getwd(), mustWork = FALSE)
while (!file.exists(file.path(fixes_root, "R", "cropmodelruntime", "R", "engine.R"))) {
  parent <- dirname(fixes_root)
  if (parent == fixes_root) stop("Cannot locate engine source")
  fixes_root <- parent
}
source(file.path(fixes_root, "R", "cropmodelruntime", "R", "engine.R"))

test_that("a numeric station code is not a weather day", {
  path <- tempfile(fileext = ".WTH")
  station <- "  1234   45.000  -90.000   100"
  writeLines(c("*WEATHER DATA : 1234", "", "@ INSI      LAT     LONG  ELEV", station,
               "@  DATE  SRAD  TMAX  TMIN  RAIN",
               sprintf("2001%03d%6.1f%6.1f%6.1f%6.1f", 1:365, 20, 30, 15, 0)), path)
  extend_weather_repeat_single_ignore_partial(path, 2001, 2001, 2002, verbose = FALSE)
  out <- readLines(path)
  expect_equal(out[4], station)
  expect_equal(sum(grepl("^\\s*2001[0-9]{3}", out)), 365)
  expect_equal(sum(grepl("^\\s*2002[0-9]{3}", out)), 365)
})

test_that("IDs that differ only in padding stay distinct", {
  skip_if_not_installed("sf")
  points <- sf::st_as_sf(data.frame(ID = c("1", "01", "2"), x = c(-90, -91, -92), y = 45),
                         coords = c("x", "y"), crs = 4326)
  folder <- tempfile(); dir.create(folder)
  source_file <- file.path(folder, "in.gpkg")
  sf::st_write(points, source_file, quiet = TRUE)
  out <- load_existing_points(source_file, file.path(folder, "out.shp"))
  expect_equal(anyDuplicated(out$ID), 0)
  expect_true(all(grepl("^[0-9]{8}$", out$ID)))
})
