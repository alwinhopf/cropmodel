test_that("repair occurs before original and fallback weather validation", {
  for (missing_original in c(FALSE,TRUE)) {
    work <- tempfile(); dir.create(work)
    grid <- sf::st_as_sf(data.frame(ID="A",x=-85,y=32),coords=c("x","y"),crs=4326)
    calls <- 0L
    provider <- function(gridfile,output_dir,id_col,start_year,end_year) {
      calls <<- calls+1L
      if (missing_original && calls==1L) return(NULL)
      dir.create(output_dir,showWarnings=FALSE)
      lines <- vapply(1:365,function(d) sprintf("%7s%6.1f%6.1f%6.1f%6.1f%6.1f%6.1f%6.1f",sprintf("2021%03d",d),20,15,if (d %in% 10:12) 16 else 5,0,4,70,-99),character(1))
      writeLines(c("$WEATHER DATA: fixture","@ INSI LAT LONG ELEV TAV AMP REFHT WNDHT"," TEST 32 -85 -99 15 2 -99 -99","@ DATE SRAD TMAX TMIN RAIN TDEW RH2M WIND",lines),file.path(output_dir,"A.WTH"))
    }
    settings <- list(enabled=TRUE,mode="nearest_valid",max_candidates=2,
      repair=function(directory,ids) repair_fallback_weather(directory,ids,list(repair_weather_temperature_inversions=TRUE,weather_repair_inversion_method="swap",weather_repair_max_inversion_c=2)))
    spatial_fallback_provider(provider,settings)(grid,work,"ID",2021,2021)
    expect_equal(calls,if(missing_original) 2L else 1L)
    expect_true(is_wth_valid(file.path(work,"A.WTH"),start_year=2021,end_year=2021))
    unlink(work,recursive=TRUE)
  }
})

test_that("Daymet server error splits years at original location", {
  calls <- list()
  testthat::local_mocked_bindings(.daymet_request_range=function(lat,lon,start_year,end_year) {
    calls[[length(calls)+1L]] <<- c(lat,lon,start_year,end_year)
    if (start_year != end_year) { e<-simpleError("Daymet HTTP 500");e$http_status<-500L;stop(e) }
    data.frame(year=start_year,yday=1)
  },.package="cropmodeldata")
  got <- cropmodeldata:::.daymet_download_range(36.08,-77.964,1984,1985)
  expect_equal(got$year,c(1984,1985))
  expect_length(calls,3)
  expect_true(all(vapply(calls,function(x) identical(x[1:2],c(36.08,-77.964)),logical(1))))
})

test_that("missing POLARIS and query failures remain distinct", {
  expect_equal(classify_provider_error("No usable POLARIS data for any point."),"no_data")
  expect_equal(classify_provider_error("POLARIS connection timed out"),"retryable")
  testthat::local_mocked_bindings(SDA_query=function(...) stop("offline"),.package="soilDB")
  expect_error(cropmodeldata:::robust_SDA_query_alderman("query",max_retries=1,retry_delay_seconds=0),"SDA query failed")
})

test_that("R lock excludes Python and releases cleanly", {
  python <- Sys.which("python")
  skip_if(!nzchar(python),"Python unavailable")
  directory <- tempfile();dir.create(directory)
  on.exit(unlink(directory,recursive=TRUE),add=TRUE)
  script <- file.path(directory,"probe.py")
  module <- normalizePath(testthat::test_path("..","..","python"),winslash="/")
  writeLines(c(sprintf("import sys;sys.path.insert(0,%s)",encodeString(module,quote='"')),
    "from cropmodel_data.input_lock import acquire_input_lock,release_input_lock",
    "try:","    lock=acquire_input_lock(sys.argv[1],0)","except TimeoutError:","    sys.exit(7)","release_input_lock(lock)"),script)
  lock <- acquire_input_lock(directory)
  on.exit(try(release_input_lock(lock),silent=TRUE),add=TRUE)
  expect_equal(suppressWarnings(system2(python,c(shQuote(script),shQuote(directory)),stdout=FALSE,stderr=FALSE)),7L)
  release_input_lock(lock);lock<-NULL
  expect_equal(system2(python,c(shQuote(script),shQuote(directory)),stdout=FALSE,stderr=FALSE),0L)
})

test_that("Daymet 2025 srad HTTP 500 recovers via Bristow-Campbell at same coordinates", {
  calls <- list()
  mk_daymet_df <- function(year, include_srad = TRUE) {
    df <- data.frame(
      year = rep(as.integer(year), 365L),
      yday = seq_len(365L),
      dayl..s. = rep(43200.0, 365L),
      prcp..mm.day. = rep(1.5, 365L),
      tmax..deg.c. = rep(24.0, 365L),
      tmin..deg.c. = rep(10.0, 365L),
      vp..Pa. = rep(1200.0, 365L)
    )
    if (include_srad) df$srad..W.m.2. <- rep(350.0, 365L)
    df
  }
  testthat::local_mocked_bindings(
    .daymet_request_range = function(lat, lon, start_year, end_year) {
      calls[[length(calls) + 1L]] <<- list(fn = "srad", lat = lat, lon = lon, sy = start_year, ey = end_year)
      if (start_year == 2024L && end_year == 2024L) {
        return(mk_daymet_df(2024L, TRUE))
      }
      e <- simpleError("Daymet HTTP 500")
      e$http_status <- 500L
      stop(e)
    },
    .daymet_request_range_no_srad = function(lat, lon, start_year, end_year) {
      calls[[length(calls) + 1L]] <<- list(fn = "no_srad", lat = lat, lon = lon, sy = start_year, ey = end_year)
      df <- mk_daymet_df(start_year, FALSE)
      df$srad..W.m.2. <- NA_real_
      df
    },
    .package = "cropmodeldata"
  )

  tmp_dir <- tempfile("daymet_bc_")
  dir.create(tmp_dir, recursive = TRUE)
  on.exit(unlink(tmp_dir, recursive = TRUE), add = TRUE)
  pts <- sf::st_sf(
    ID = "00000001",
    LAT = 36.08,
    LONG = -77.964,
    geometry = sf::st_sfc(sf::st_point(c(-77.964, 36.08)), crs = 4326)
  )
  process_weather_daymet(
    shapefile = pts, start_year = 2024L, end_year = 2025L,
    output_dir = tmp_dir, id_col = "ID", lat_col = "LAT", lon_col = "LONG",
    n_cores = 1L, log_file = file.path(tmp_dir, "dm.log")
  )

  expect_true(any(vapply(calls, function(c) c$fn == "no_srad" && c$sy == 2025L, logical(1))))
  expect_true(all(vapply(calls, function(c) isTRUE(all.equal(c(c$lat, c$lon), c(36.08, -77.964))), logical(1))))

  wth <- file.path(tmp_dir, "00000001.WTH")
  expect_true(is_wth_valid(wth, start_year = 2024L, end_year = 2025L))
  lines <- readLines(wth, warn = FALSE)
  rows <- lines[grepl("^(2024|2025)", lines)]
  dat <- utils::read.table(
    text = paste(rows, collapse = "\n"),
    col.names = c("DATE", "SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND"),
    colClasses = c("character", rep("numeric", 7)),
    stringsAsFactors = FALSE
  )
  r2024 <- dat[startsWith(dat$DATE, "2024"), ]
  r2025 <- dat[startsWith(dat$DATE, "2025"), ]
  expect_equal(nrow(r2024), 366L)
  expect_equal(nrow(r2025), 365L)
  expect_true(all(r2025$SRAD > 0))
})

test_that("two-step raw weather write and optional inversion repair work together", {
  tmp_dir <- tempfile("two_step_")
  dir.create(tmp_dir, recursive = TRUE)
  on.exit(unlink(tmp_dir, recursive = TRUE), add = TRUE)

  df <- data.frame(
    DATE = sprintf("2024%03d", 1:6),
    YEAR = rep(2024L, 6L),
    MM = rep(1L, 6L),
    SRAD = rep(15.0, 6L),
    TMAX = c(20.0, 22.0, 5.0, 24.0, 26.0, 28.0),
    TMIN = c(10.0, 12.0, 15.0, 14.0, 16.0, 18.0),
    RAIN = rep(0.0, 6L),
    TDEW = rep(8.0, 6L),
    RH2M = rep(60.0, 6L),
    WIND = rep(2.0, 6L),
    stringsAsFactors = FALSE
  )

  expect_error(
    cropmodeldata:::weather_write_wth(df, "00000002", 34.0, -89.0, tmp_dir, "TEST", "TEST")
  )
  cropmodeldata:::weather_write_wth(
    df, "00000002", 34.0, -89.0, tmp_dir, "TEST", "TEST",
    allow_temperature_inversion = TRUE
  )
  wth <- file.path(tmp_dir, "00000002.WTH")
  expect_false(is_wth_valid(wth, allow_temperature_inversion = FALSE))
  expect_true(is_wth_valid(wth, allow_temperature_inversion = TRUE))

  repair_weather_temperature_inversions(tmp_dir, max_gap_days = 3L, window_days = 2L)
  expect_true(is_wth_valid(wth, allow_temperature_inversion = FALSE))
})
