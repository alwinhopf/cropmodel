# Mirrors test_wth_station_header.py: the .WTH station line must line up with
# its header the way DSSAT's PARSE_HEADERS and IPWTH read it.
station_labels <- c("INSI", "LAT", "LONG", "ELEV", "TAV", "AMP", "REFHT", "WNDHT")
classic_header <- "@ INSI      LAT     LONG  ELEV   TAV   AMP REFHT WNDHT"

assert_station_line_aligned <- function(path, lat = NULL, lon = NULL, elev = NULL) {
  lines <- readLines(path)
  i <- grep("^@\\s*INSI\\b", lines)[1]
  tokens <- strsplit(trimws(lines[i + 1]), "\\s+")[[1]]
  expect_length(tokens, length(station_labels))
  read <- .dssat_station_fields(lines[i], lines[i + 1])
  expect_identical(names(read), station_labels)
  expect_identical(read$INSI, tokens[1])
  for (k in 2:length(station_labels)) {
    expect_equal(read[[station_labels[k]]], as.numeric(tokens[k]), info = paste(station_labels[k], lines[i + 1]))
  }
  if (!is.null(lat)) expect_lt(abs(read$LAT - lat), 5e-4)
  if (!is.null(lon)) expect_lt(abs(read$LONG - lon), 5e-4)
  if (!is.null(elev)) expect_equal(read$ELEV, elev)
  read
}

station_year_frame <- function() {
  dates <- seq(as.Date("2023-01-01"), as.Date("2023-12-31"), by = "day")
  doy <- as.integer(format(dates, "%j"))
  tmean <- 12.3 - 12.7 * cos(2 * pi * (doy - 15) / 365)
  data.frame(DATE = format(dates, "%Y%j"), YEAR = 2023L, MM = as.integer(format(dates, "%m")),
             DOY = doy, SRAD = 15, TMAX = tmean + 5, TMIN = tmean - 5, RAIN = 1,
             TDEW = tmean - 6, RH2M = 70, WIND = 2.5, stringsAsFactors = FALSE)
}

test_that("reader reproduces DSSAT misreads of the old layouts", {
  read <- .dssat_station_fields(classic_header, "  CMFD  45.1234    7.1234   -99  12.0  19.7   2.0  10.0")
  expect_equal(c(read$ELEV, read$TAV, read$AMP), c(-9, 12, 19))
  read <- .dssat_station_fields(classic_header, "  DWD   45.1234    7.1234   450  12.0  19.7   2.0  10.0")
  expect_equal(read$ELEV, 45)
  read <- .dssat_station_fields(classic_header, "E5LD     45.1234    7.1234   -99  12.3  25.4   2.0  10.0")
  expect_equal(c(read$TAV, read$AMP, read$WNDHT), c(9, 3, 0))
})

test_that("shared formatter round-trips through the DSSAT reader", {
  cases <- list(
    list(45.1234, 7.1234, NULL, 12.3, 25.4, 2.0, 10.0),
    list(-33.9, -100.1234, 450, -5.6, 31.2, 2.0, 2.0),
    list(89.9999, -179.9999, 4321, 99.9, 0.0, NULL, NULL),
    list(0.0, 180.0, NaN, -12.3, 9.9, 1.5, 3.0))
  for (cs in cases) {
    out <- strsplit(.format_wth_station("TEST", cs[[1]], cs[[2]], cs[[3]], cs[[4]], cs[[5]], cs[[6]], cs[[7]]), "\n")[[1]]
    expect_identical(out[1], .WTH_STATION_HEADER)
    read <- .dssat_station_fields(out[1], out[2])
    elev <- if (is.null(cs[[3]]) || !is.finite(cs[[3]])) -99 else cs[[3]]
    expected <- c(LAT = cs[[1]], LONG = cs[[2]], ELEV = elev, TAV = cs[[4]], AMP = cs[[5]],
                  REFHT = if (is.null(cs[[6]])) -99 else cs[[6]], WNDHT = if (is.null(cs[[7]])) -99 else cs[[7]])
    expect_identical(read$INSI, "TEST")
    for (key in names(expected)) expect_lt(abs(read[[key]] - expected[[key]]), 5e-5, label = key)
  }
})

test_that("shared formatter refuses values that would shift columns", {
  expect_error(.format_wth_station("TEST", 0, 0, NULL, 1234.5, 1), "TAV")
  expect_error(.format_wth_station("TEST", 0, 0, 123456, 1, 1), "ELEV")
  expect_error(.format_wth_station("TOOLONG", 0, 0), "INSI")
})

test_that("direct writers' station lines match DSSAT", {
  df <- station_year_frame()
  lat <- -33.9123; lon <- -100.1234
  writers <- list(
    gridded_common = function(out) weather_write_wth(df, "TEST", lat, lon, out, "test", "TEST", wndht = 10),
    era5land = function(out) .write_dssat_weather_file(df, lat, lon, file.path(out, "TEST.WTH"), "TEST"),
    dwd = function(out) .dwd_write_wth(df, "TEST", lat, lon, 450, out),
    cmfd = function(out) .cmfd_write_wth(df, "TEST", lat, lon, out),
    xavier = function(out) .xavier_write_wth(df, "TEST", lat, lon, out),
    eobs = function(out) .eobs_write_wth(df, "TEST", lat, lon, out),
    agera5 = function(out) .agera5_write_wth(df, "TEST", lat, lon, out))
  tav <- mean((df$TMAX + df$TMIN) / 2)
  for (provider in names(writers)) {
    out <- tempfile(); dir.create(out)
    writers[[provider]](out)
    read <- assert_station_line_aligned(file.path(out, "TEST.WTH"), lat, lon,
                                        if (provider == "dwd") 450 else -99)
    expect_lt(abs(read$TAV - tav), 0.051, label = provider)
    expect_lt(abs(read$AMP - 25.4), 0.6, label = provider)
    expect_false(read$AMP == round(read$AMP), info = provider)
    expect_true(read$WNDHT %in% c(2, 10), info = provider)
    unlink(out, recursive = TRUE)
  }
})
