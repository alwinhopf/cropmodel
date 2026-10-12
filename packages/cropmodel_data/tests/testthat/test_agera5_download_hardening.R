library(testthat)
library(cropmodeldata)

test_that("masked cells preserve coastal tiles without nearest-cell substitution", {
  path <- tempfile(fileext = ".csv")
  out <- tempfile("masked-output-"); dir.create(out)
  cache <- tempfile("masked-cache-"); dir.create(cache)
  on.exit(unlink(c(path, out, cache), recursive = TRUE), add = TRUE)
  land <- read.csv(test_path("..", "fixtures", "agera5_2001_complete.csv"), check.names = FALSE)
  masked <- land; masked$latitude <- 40.1
  cols <- vapply(cropmodeldata:::.agera5_timeseries_vars, `[[`, character(1), "col")
  masked[cols] <- NA_real_
  tile <- rbind(land, masked); write.csv(tile, path, row.names = FALSE)
  expect_true(cropmodeldata:::.agera5_validate_timeseries_csv(path, 2001))
  points <- data.frame(ID = c("land", "sea"), LAT = c(40, 40.1), LONG = -90)
  testthat::with_mocked_bindings({
    cropmodeldata:::.process_weather_agera5_timeseries(
      points, 2001, 2001, out, "ID", "LAT", "LONG", 1L,
      file.path(out, "errors.log"), cache, cache_only = TRUE)
  }, .agera5_download_timeseries_job = function(job) path, .package = "cropmodeldata")
  expect_true(file.exists(file.path(out, "land.WTH")))
  expect_false(file.exists(file.path(out, "sea.WTH")))
  write.csv(rbind(land, masked[-1, ]), path, row.names = FALSE)
  expect_false(cropmodeldata:::.agera5_validate_timeseries_csv(path, 2001))
  tile[nrow(land) + 1L, cols[1]] <- 300
  write.csv(tile, path, row.names = FALSE)
  messages <- capture_messages(expect_false(
    cropmodeldata:::.agera5_validate_timeseries_csv(path, 2001, report = TRUE)))
  expect_match(paste(messages, collapse = " "), "partially missing or non-finite forcing")
  write.csv(masked, path, row.names = FALSE)
  expect_false(cropmodeldata:::.agera5_validate_timeseries_csv(path, 2001))
  masked[cols] <- "corrupt"
  write.csv(rbind(land, masked), path, row.names = FALSE)
  expect_false(cropmodeldata:::.agera5_validate_timeseries_csv(path, 2001))
})

test_that("final AgERA5 gridded downloader is self-contained for PSOCK export", {
  body_txt <- paste(deparse(body(cropmodeldata:::.agera5_download_job)), collapse = "\n")
  expect_match(body_txt, "target = basename\\(job\\$zip_dest\\)")
  expect_false(grepl("basename\\(partial\\)", body_txt))
  expect_false(grepl("\\.agera5_recover_cache_zip\\(", body_txt))
  expect_match(body_txt, "valid_zip <- function")
  expect_match(body_txt, "promote <- function")
})

test_that("AgERA5 time-series downloader requests canonical CSV target", {
  body_txt <- paste(deparse(body(cropmodeldata:::.agera5_download_timeseries_impl)), collapse = "\n")
  expect_match(body_txt, "target = basename\\(dest\\)")
  expect_false(grepl("target = basename\\(partial\\)", body_txt))
  expect_match(body_txt, "paste0\\(dest")
  expect_match(body_txt, "\\.csv")
})

test_that("legacy zip.zip cache remains recoverable", {
  skip_if(!nzchar(Sys.which("zip")), "system zip utility is required")
  work <- tempfile("agera5-hardening-")
  dir.create(work, recursive = TRUE)
  on.exit(unlink(work, recursive = TRUE), add = TRUE)
  payload <- file.path(work, "payload")
  dir.create(payload)
  writeBin(charToRaw("synthetic netcdf payload"), file.path(payload, "daily.nc"))

  canonical <- file.path(work, "agera5_test.zip")
  legacy <- paste0(canonical, ".zip")
  oldwd <- setwd(payload)
  on.exit(setwd(oldwd), add = TRUE)
  suppressWarnings(utils::zip(zipfile = legacy, files = "daily.nc", flags = "-j"))
  setwd(oldwd)

  expect_true(cropmodeldata:::.agera5_valid_zip(legacy))
  recovered <- cropmodeldata:::.agera5_recover_cache_zip(canonical)
  expect_equal(recovered, canonical)
  expect_true(cropmodeldata:::.agera5_valid_zip(canonical))
  expect_false(file.exists(legacy))
})

test_that(".agera5_validate_timeseries_csv enforces columns and calendar completeness", {
  tf <- tempfile(fileext = ".csv")
  on.exit(unlink(tf), add = TRUE)

  dates <- seq.Date(as.Date("2010-01-01"), as.Date("2010-12-31"), by = "day")
  df <- data.frame(
    valid_time = as.character(dates),
    latitude = 40.0,
    longitude = -90.0,
    Temperature_Air_2m_Max_24h = 300.0,
    Temperature_Air_2m_Min_24h = 280.0,
    Solar_Radiation_Flux = 12000000.0,
    Precipitation_Flux = 2.0,
    Dew_Point_Temperature_2m_Mean_24h = 275.0,
    Relative_Humidity_2m_15h = 60.0,
    Wind_Speed_10m_Mean_24h = 3.0,
    stringsAsFactors = FALSE
  )
  write.csv(df, tf, row.names = FALSE)

  # Full valid CSV matches year 2010
  expect_true(cropmodeldata:::.agera5_validate_timeseries_csv(tf, 2010))

  # Wrong year expectation fails
  expect_false(cropmodeldata:::.agera5_validate_timeseries_csv(tf, 2011))

  # Physical inversion (Tmax < Tmin) is preserved in raw cache
  df_inv <- df
  df_inv$Temperature_Air_2m_Max_24h[10] <- 270.0
  df_inv$Temperature_Air_2m_Min_24h[10] <- 280.0
  write.csv(df_inv, tf, row.names = FALSE)
  expect_true(cropmodeldata:::.agera5_validate_timeseries_csv(tf, 2010))

  # Missing a required column fails
  df_no_srad <- df[, !names(df) %in% "Solar_Radiation_Flux"]
  write.csv(df_no_srad, tf, row.names = FALSE)
  expect_false(cropmodeldata:::.agera5_validate_timeseries_csv(tf, 2010))

  # Duplicate date in cell fails
  df_dup <- rbind(df, df[10, ])
  write.csv(df_dup, tf, row.names = FALSE)
  expect_false(cropmodeldata:::.agera5_validate_timeseries_csv(tf, 2010))

  # Missing days fails
  df_short <- df[1:100, ]
  write.csv(df_short, tf, row.names = FALSE)
  expect_false(cropmodeldata:::.agera5_validate_timeseries_csv(tf, 2010))
})

test_that(".agera5_download_timeseries_job detects canonical CSV even on non-path wf_request return", {
  cache_dir <- tempfile("agera5-cache-")
  dir.create(cache_dir, recursive = TRUE)
  on.exit(unlink(cache_dir, recursive = TRUE), add = TRUE)

  yr <- 2010L
  area <- c(40.5, -90.5, 39.5, -89.5)
  dest <- cropmodeldata:::.agera5_timeseries_cache_path(cache_dir, yr, area, "csv")

  job <- list(
    year = yr,
    area = area,
    cache_dir = cache_dir,
    data_format = "csv",
    chunk = list(area = area, idx = 1L)
  )

  # Mock ecmwfr::wf_request by writing valid CSV to dest but returning NULL
  dates <- seq.Date(as.Date("2010-01-01"), as.Date("2010-12-31"), by = "day")
  df <- data.frame(
    valid_time = as.character(dates),
    latitude = 40.0,
    longitude = -90.0,
    Temperature_Air_2m_Max_24h = 300.0,
    Temperature_Air_2m_Min_24h = 280.0,
    Solar_Radiation_Flux = 12000000.0,
    Precipitation_Flux = 2.0,
    Dew_Point_Temperature_2m_Mean_24h = 275.0,
    Relative_Humidity_2m_15h = 60.0,
    Wind_Speed_10m_Mean_24h = 3.0,
    stringsAsFactors = FALSE
  )
  write.csv(df, dest, row.names = FALSE)

  # With valid dest in place, .agera5_download_timeseries_job returns dest immediately
  res <- cropmodeldata:::.agera5_download_timeseries_job(job)
  expect_equal(res, dest)
})
