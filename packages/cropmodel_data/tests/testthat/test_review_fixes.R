# Regression tests for the December 2026 review: provider delay, GridMET, SoilGrids.
# Offline; tests/test_review_fixes.py asserts the same behaviour in Python.
fixes_root <- normalizePath(getwd(), mustWork = FALSE)
while (!file.exists(file.path(fixes_root, "R", "cropmodeldata", "R", "weather_gridmet.R"))) {
  parent <- dirname(fixes_root)
  if (parent == fixes_root) stop("Cannot locate data package source")
  fixes_root <- parent
}
fixes_env <- new.env(parent = globalenv())
for (f in list.files(file.path(fixes_root, "R", "cropmodeldata", "R"), "[.]R$", full.names = TRUE)) sys.source(f, fixes_env)

fixes_daily <- function(last, n = 10) data.frame(
  DATE = format(seq(as.Date(last) - n + 1, by = "day", length.out = n), "%Y%j"),
  TMAX = 30, TMIN = 15, RAIN = 0, SRAD = 20, stringsAsFactors = FALSE)

test_that("unpublished recent days are dropped, older gaps are kept", {
  today <- Sys.Date()
  df <- fixes_daily(today); df$SRAD[8:10] <- -999; df$SRAD[3] <- NA
  expect_message(out <- fixes_env$.weather_trim_latency(df, today), "not published yet")
  expect_equal(nrow(out$data), 7)
  expect_true(is.na(out$data$SRAD[3]))
  expect_equal(out$end, today - 3)
  old <- fixes_daily(today - 200); old$SRAD[10] <- NA
  kept <- fixes_env$.weather_trim_latency(old, today - 200)
  expect_equal(c(nrow(kept$data), as.numeric(kept$end)), c(10, as.numeric(today - 200)))
})

fixes_wth <- function(first, n) {
  path <- tempfile(fileext = ".WTH")
  days <- format(seq(as.Date(first), by = "day", length.out = n), "%Y%j")
  writeLines(c("*WEATHER DATA : X", "", "@ INSI      LAT     LONG  ELEV   TAV   AMP REFHT WNDHT",
               "  XXXX   40.000  -90.000   100  22.0  10.0   2.0   2.0", "@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
               sprintf("%s%6.1f%6.1f%6.1f%6.1f%6.1f%6.1f%6.1f", days, 20, 30, 15, 0, 12, 70, 200)), path)
  path
}

test_that("only weather files that end early are refreshed", {
  start <- as.Date("2020-01-01"); end <- start + 9
  current <- fixes_env$.weather_file_current
  expect_false(current(tempfile(), start, end))
  expect_true(current(fixes_wth(start, 10), start, end))
  expect_false(current(fixes_wth(start, 5), start, end))
  own <- tempfile(); writeLines("my notes", own)
  expect_true(current(own, start, end))
  # Cut short by provider delay: reused for the rest of the day.
  recent <- fixes_wth(Sys.Date() - 9, 7)
  expect_true(current(recent, Sys.Date() - 9, Sys.Date()))
  Sys.setFileTime(recent, Sys.time() - 2 * 86400)
  expect_false(current(recent, Sys.Date() - 9, Sys.Date()))
})

test_that("the GridMET address is current and configurable", {
  expect_equal(fixes_env$.gridmet_url("tmmn", 2020),
               "https://thredds.northwestknowledge.net/thredds/fileServer/MET/tmmn/tmmn_2020.nc")
  url <- fixes_env$.gridmet_url
  environment(url) <- list2env(list(.cropmodeldata_config_get = function(...) "file:///m/{variable}-{year}.nc"),
                               parent = fixes_env)
  expect_equal(url("pr", 1999), "file:///m/pr-1999.nc")
})

test_that("SoilGrids reads have one overall deadline", {
  on.exit(fixes_env$.soilgrids_stop_worker())
  run <- fixes_env$.with_worker_deadline
  expect_equal(run(function(x) x * 2, list(21), 30), 42)
  expect_error(run(function(x) stop("broken layer"), list(1), 30), "broken layer")
  started <- Sys.time()
  expect_error(run(function(x) Sys.sleep(x), list(60), 1), class = "soilgrids_deadline")
  expect_lt(as.numeric(difftime(Sys.time(), started, units = "secs")), 20)
  expect_equal(run(function(x) x + 1, list(1), 30), 2)    # a fresh worker takes over
})
