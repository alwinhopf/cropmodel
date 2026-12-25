test_that("temperature inversion repair uses neighboring Tmax/Tmin means", {
  wth <- tempfile(fileext = ".WTH")
  log_file <- tempfile(fileext = ".log")
  writeLines(c(
    "$WEATHER DATA: TEST",
    "@ INSI      LAT     LONG  ELEV   TAV   AMP REFHT WNDHT",
    "  TEST   0.0000   0.0000   -99  20.0  10.0   2.0   2.0",
    "@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
    "2024001  15.0  20.0  10.0   0.0   8.0  60.0   2.0",
    "2024002  15.0  22.0  12.0   0.0   9.0  60.0   2.0",
    "2024003  15.0   5.0  15.0   0.0  10.0  60.0   2.0",
    "2024004  15.0  24.0  14.0   0.0  11.0  60.0   2.0",
    "2024005  15.0  26.0  16.0   0.0  12.0  60.0   2.0",
    "2024006  15.0  28.0  18.0   0.0  13.0  60.0   2.0"
  ), wth, useBytes = TRUE)

  summary <- repair_weather_file_temperature_inversions(
    wth,
    max_gap_days = 3,
    window_days = 2,
    log_file = log_file
  )

  expect_equal(summary$status, "repaired")
  expect_equal(summary$repaired_count, 1L)

  rows <- readLines(wth, warn = FALSE)
  rows <- rows[grepl("^\\s*2024", rows)]
  dat <- utils::read.table(
    text = paste(rows, collapse = "\n"),
    col.names = c("DATE", "SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND"),
    colClasses = c("character", rep("numeric", 7)),
    stringsAsFactors = FALSE
  )
  repaired <- dat[dat$DATE == "2024003", ]

  expect_equal(repaired$TMAX, 23)
  expect_equal(repaired$TMIN, 13)
  expect_lte(repaired$TMIN, repaired$TMAX)
  expect_true(any(grepl("issue=TMIN_GT_TMAX status=repaired", readLines(log_file))))
})

test_that("temperature inversion repair supports bounded swap", {
  wth <- tempfile(fileext = ".WTH")
  log_file <- tempfile(fileext = ".log")
  writeLines(c(
    "$WEATHER DATA: TEST",
    "@ INSI      LAT     LONG  ELEV   TAV   AMP REFHT WNDHT",
    "  TEST   0.0000   0.0000   -99  20.0  10.0   2.0   2.0",
    "@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
    "2024001  15.0  20.0  10.0   0.0   8.0  60.0   2.0",
    "2024002  15.0  14.0  15.0   0.0   9.0  60.0   2.0",
    "2024003  15.0  10.0  15.0   0.0  10.0  60.0   2.0",
    "2024004  15.0  24.0  14.0   0.0  11.0  60.0   2.0"
  ), wth, useBytes = TRUE)

  summary <- repair_weather_file_temperature_inversions(
    wth,
    method = "swap",
    max_inversion_c = 2.0,
    log_file = log_file
  )

  expect_equal(summary$status, "repaired")
  expect_equal(summary$repaired_count, 1L)
  expect_equal(summary$unrepaired_count, 1L)

  rows <- readLines(wth, warn = FALSE)
  rows <- rows[grepl("^\\s*2024", rows)]
  dat <- utils::read.table(
    text = paste(rows, collapse = "\n"),
    col.names = c("DATE", "SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND"),
    colClasses = c("character", rep("numeric", 7)),
    stringsAsFactors = FALSE
  )
  expect_equal(dat[dat$DATE == "2024002", "TMAX"], 15.0)
  expect_equal(dat[dat$DATE == "2024002", "TMIN"], 14.0)
  expect_equal(dat[dat$DATE == "2024003", "TMAX"], 10.0)
  expect_equal(dat[dat$DATE == "2024003", "TMIN"], 15.0)
})

test_that("date gap repair inserts missing DSSAT date row from neighbor means", {
  wth <- tempfile(fileext = ".WTH")
  log_file <- tempfile(fileext = ".log")
  rows <- c(
    "$WEATHER DATA: TEST",
    "@ INSI      LAT     LONG  ELEV   TAV   AMP REFHT WNDHT",
    "  TEST   0.0000   0.0000   -99  20.0  10.0   2.0   2.0",
    "@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
    "2024001  15.0  20.0  10.0   0.0   8.0  60.0   2.0",
    "2024002  15.0  22.0  12.0   0.0   9.0  60.0   2.0",
    "2024004  15.0  24.0  14.0   0.0  11.0  60.0   2.0",
    "2024005  15.0  26.0  16.0   0.0  12.0  60.0   2.0",
    "2024006  15.0  28.0  18.0   0.0  13.0  60.0   2.0"
  )
  writeLines(rows, wth, useBytes = TRUE)

  summary <- repair_weather_file_date_gaps(
    wth,
    max_gap_days = 3,
    window_days = 2,
    log_file = log_file
  )

  expect_equal(summary$status, "repaired")
  expect_equal(summary$repaired_count, 1L)

  rows <- readLines(wth, warn = FALSE)
  rows <- rows[grepl("^\\s*2024", rows)]
  dat <- utils::read.table(
    text = paste(rows, collapse = "\n"),
    col.names = c("DATE", "SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND"),
    colClasses = c("character", rep("numeric", 7)),
    stringsAsFactors = FALSE
  )
  inserted <- dat[dat$DATE == "2024003", ]

  expect_equal(inserted$TMAX, 23)
  expect_equal(inserted$TMIN, 13)
  expect_true(any(grepl("issue=DATE_GAP status=repaired", readLines(log_file))))
})

test_that("missing-value repair accepts literal provider NA tokens", {
  wth <- tempfile(fileext = ".WTH")
  writeLines(c(
    "$WEATHER DATA: TEST",
    "@ INSI      LAT     LONG  ELEV   TAV   AMP REFHT WNDHT",
    "  TEST   0.0000   0.0000   -99  20.0  10.0   2.0   2.0",
    "@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
    "2024001  10.0  20.0  10.0   0.0   8.0  60.0   2.0",
    "2024002  12.0  22.0  12.0   0.0   9.0  60.0   2.0",
    "2024003    NA  23.0  13.0   0.0  10.0  60.0   2.0",
    "2024004  14.0  24.0  14.0   0.0  11.0  60.0   2.0",
    "2024005  16.0  26.0  16.0   0.0  12.0  60.0   2.0"
  ), wth, useBytes = TRUE)

  summary <- repair_weather_file_missing_values(
    wth, max_gap_days = 3, window_days = 2, variables = "SRAD"
  )

  expect_equal(summary$status, "repaired")
  expect_equal(summary$repaired_count, 1L)
  repaired <- readLines(wth, warn = FALSE)
  expect_true(any(grepl("^2024003\\s+13\\.0", repaired)))
  expect_false(any(grepl("\\bNA\\b", repaired)))
})

test_that("weather quality audit flags suspicious rows without modifying file", {
  wth <- tempfile(fileext = ".WTH")
  writeLines(c(
    "$WEATHER DATA: TEST",
    "@ INSI      LAT     LONG  ELEV   TAV   AMP REFHT WNDHT",
    "  TEST   0.0000   0.0000   -99  20.0  10.0   2.0   2.0",
    "@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
    "2024001  15.0  20.0  10.0   0.0   8.0  60.0   2.0",
    "2024002  15.0  22.0  12.0   0.0   9.0  60.0   2.0",
    "2024003  15.0   5.0  15.0   0.0  10.0  60.0   2.0",
    "2024004  15.0  24.0  14.0   0.0  11.0  60.0   2.0"
  ), wth, useBytes = TRUE)

  audit <- audit_weather_file_quality(wth, flatline_days = 3)

  expect_true("tmin_gt_tmax" %in% audit$issue)
  expect_true("RAIN_flatline" %in% audit$issue)
})


test_that("all repairs retain adjacent full-width wind and every day", {
  wth <- tempfile(fileext = ".WTH")
  file.copy(testthat::test_path("..", "fixtures", "weather_adjacent_wind.txt"), wth)
  writeLines(paste0(readLines(wth), "  "), wth)
  dat <- .weather_repair_parse_wth(wth)$dat
  expect_equal(nrow(dat), 7L)
  expect_equal(dat$WIND, rep(1062.7, 7))
  repair_weather_file_missing_values(wth)
  repair_weather_file_temperature_inversions(wth, method = "swap")
  rows <- readLines(wth)
  writeLines(rows[!grepl("^1984004", rows)], wth)
  gap <- repair_weather_file_date_gaps(wth)
  expect_equal(gap$repaired_count, 1L)
  audit_weather_file_quality(wth)
  dat <- .weather_repair_parse_wth(wth)$dat
  expect_equal(nrow(dat), 7L)
  expect_equal(dat$WIND, rep(1063, 7))
  expect_equal(dat$RH2M, rep(76.9, 7))
  expect_equal(dat$RAIN[4], 1.7)
  expect_equal(dat$TMAX[3], 19)
  expect_equal(dat$TMAX[1], 0.04)
  expect_equal(dat$TMIN[1], 0.01)
  expect_error(.weather_repair_parse_daily_rows("1984001 broken"), "Malformed")
})
test_that("zero radiation uses the preceding and following day", {
  p <- tempfile(fileext = '.WTH')
  writeLines(c('$WEATHER DATA: TEST', '@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND',
    '2024001   4.8  20.0  10.0   0.0   8.0  60.0   2.0',
    '2024002   0.0  22.0  12.0   0.0   9.0  60.0   2.0',
    '2024003  13.0  24.0  14.0   0.0  10.0  60.0   2.0'), p)
  before <- readLines(p)
  repair_weather_file_missing_values(p, variables = 'TMIN')
  expect_identical(readLines(p), before)
  repair_weather_file_missing_values(p, variables = 'SRAD', dry_run = TRUE)
  expect_identical(readLines(p), before)
  result <- repair_weather_file_missing_values(p, variables = 'SRAD')
  expect_equal(sum(result$repaired_count), 1)
  fields <- strsplit(trimws(readLines(p)[4]), '\\s+')[[1]]
  expect_equal(as.numeric(fields[2]), 8.9)
  expect_equal(as.numeric(fields[3:4]), c(22,12))
})

test_that("shared repair cases match Python", {
  # The same cases run in tests/test_weather_repair.py.
  cases <- jsonlite::fromJSON(testthat::test_path("..", "fixtures", "weather_repair_cases.json"),
                              simplifyVector = FALSE)
  repair <- list(missing_values = repair_weather_file_missing_values,
                 temperature_inversions = repair_weather_file_temperature_inversions,
                 date_gaps = repair_weather_file_date_gaps)
  for (case in cases) {
    wth <- tempfile(fileext = ".WTH")
    log_file <- tempfile(fileext = ".log")
    rows <- unlist(case$rows)
    writeLines(c("$WEATHER DATA: TEST", case$header, rows), wth, useBytes = TRUE)
    args <- lapply(case$args, unlist)
    summary <- do.call(repair[[case$`function`]], c(list(wth, log_file = log_file), args))
    expect_equal(sum(summary$repaired_count), case$repaired, info = case$name)
    expect_equal(sum(summary$unrepaired_count), case$unrepaired, info = case$name)
    expect_equal(sum(grepl("status=unrepaired", readLines(log_file))), as.integer(case$unrepaired > 0), info = case$name)
    expected <- if (is.null(case$expected)) rows else unlist(case$expected)
    expect_identical(readLines(wth)[-(1:2)], expected, info = case$name)
  }
})

test_that("files without one daily table are reported", {
  wth <- tempfile(fileext = ".WTH")
  writeLines(c("@ INSI  LAT", " TEST  1.0"), wth)
  expect_equal(repair_weather_file_missing_values(wth)$status, "skipped_no_header")
  writeLines(c("@DATE  SRAD", "82001   5.0", "@DATE  RAIN", "82001   1.0"), wth)
  expect_error(repair_weather_file_missing_values(wth), "more than one daily table")
})
