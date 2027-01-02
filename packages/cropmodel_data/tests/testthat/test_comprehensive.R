library(testthat)
library(cropmodeldata)

# Helper: assert a .WTH file is valid
assert_wth_valid <- function(path) {
  expect_true(file.exists(path))
  content <- readLines(path)
  expect_true(any(grepl("\\$WEATHER DATA", content)))
  expect_true(any(grepl("@  DATE", content)))
  # DSSAT reads each station field from the columns its header label spans,
  # so every value must be read back exactly as it was printed.
  i <- grep("^@\\s*INSI\\b", content)[1]
  tokens <- strsplit(trimws(content[i + 1]), "\\s+")[[1]]
  labels <- c("INSI", "LAT", "LONG", "ELEV", "TAV", "AMP", "REFHT", "WNDHT")
  expect_length(tokens, length(labels))
  read <- cropmodeldata:::.dssat_station_fields(content[i], content[i + 1])
  expect_identical(read$INSI, tokens[1])
  for (k in 2:length(labels)) {
    expect_equal(read[[labels[k]]], as.numeric(tokens[k]), info = paste(labels[k], content[i + 1]))
  }
}

# Helper: assert a .SOL file is valid
assert_sol_valid <- function(path) {
  expect_true(file.exists(path))
  content <- readLines(path)
  has_header <- any(grepl("\\*SOILS:", content)) || any(grepl("^\\*", content))
  expect_true(has_header)
  expect_true(any(grepl("@  SLB", content)))
}

# ===================================================================
# WEATHER SOURCES
# ===================================================================

test_that("process_weather_openmeteo runs successfully with mocks", {
  work_dir <- tempfile()
  dir.create(work_dir)
  on.exit(unlink(work_dir, recursive = TRUE))
  
  shapefile <- data.frame(ID = "TEST1", LAT = 40.0, LONG = -90.0)
  log_file <- file.path(work_dir, "error.log")
  
  local_mocked_bindings(
    GET = function(...) {
      mock_response <- list(
        status_code = 200,
        content = charToRaw(jsonlite::toJSON(list(daily = list(
          time = format(seq(as.Date("2010-01-01"),as.Date("2010-12-31"),by="day"),"%Y-%m-%d"),
          temperature_2m_max = rep(25,365), temperature_2m_min = rep(15,365),
          precipitation_sum = rep(1.2,365), shortwave_radiation_sum = rep(18,365),
          wind_speed_10m_mean = rep(3,365), dew_point_2m_mean = rep(12,365), relative_humidity_2m_mean = rep(70,365)
        )),auto_unbox=TRUE))      )
      class(mock_response) <- "response"
      mock_response
    },
    status_code = function(r) r$status_code,
    content = function(r, as = "text", encoding = "UTF-8") rawToChar(r$content),
    .package = "httr"
  )
  
  process_weather_openmeteo(
    shapefile = shapefile,
    start_year = 2010,
    end_year = 2010,
    output_dir = work_dir,
    id_col = "ID",
    lat_col = "LAT",
    lon_col = "LONG",
    n_cores = 1,
    log_file = log_file
  )
  
  wth <- file.path(work_dir, "TEST1.WTH")
  assert_wth_valid(wth)
  lines <- readLines(wth)
  expect_length(lines[grepl("^\\s*2010", lines)], 365L)
  expect_true(any(grepl("12\\.0\\s+70\\.0", lines)))
})

test_that("Open-Meteo maps daily dewpoint and humidity to DSSAT fields", {
  daily <- data.frame(
    time = c("2010-01-01", "2010-01-02"),
    temperature_2m_max = c(25, 26),
    temperature_2m_min = c(15, 16),
    precipitation_sum = c(0, 1.2),
    shortwave_radiation_sum = c(18, 19),
    wind_speed_10m_mean = c(3, 4),
    dew_point_2m_mean = c(12, 13),
    relative_humidity_2m_mean = c(70, 72)
  )
  got <- cropmodeldata:::.openmeteo_daily_to_weather(daily)
  expect_equal(got$TDEW, c(12, 13))
  expect_equal(got$RH2M, c(70, 72))
  expect_equal(got$WIND, c(3, 4) * 0.748)
})

test_that("process_weather_nasapower runs successfully with mocks", {
  work_dir <- tempfile()
  dir.create(work_dir)
  on.exit(unlink(work_dir, recursive = TRUE))
  
  shapefile <- data.frame(ID = "TEST1", LAT = 40.0, LONG = -90.0)
  log_file <- file.path(work_dir, "error.log")
  
  local_mocked_bindings(
    get_power = function(community, lonlat, pars, dates, temporal_api) {
      d <- seq(as.Date(dates[1]), as.Date(dates[2]), by = "day")
      data.frame(YEAR=as.integer(format(d,"%Y")), MM=as.integer(format(d,"%m")), DOY=as.integer(format(d,"%j")),
        T2M_MAX=25, T2M_MIN=15, ALLSKY_SFC_SW_DWN=18, PRECTOTCORR=1.2, T2MDEW=12, RH2M=80, WS2M=3)
    },
    .package = "nasapower"
  )
  
  process_weather_nasapower(
    shapefile = shapefile,
    start_year = 2010,
    end_year = 2010,
    output_dir = work_dir,
    id_col = "ID",
    lat_col = "LAT",
    lon_col = "LONG",
    n_cores = 1,
    log_file = log_file
  )
  
  assert_wth_valid(file.path(work_dir, "TEST1.WTH"))
})

test_that("process_weather_daymet runs successfully with mocks", {
  work_dir <- tempfile()
  dir.create(work_dir)
  on.exit(unlink(work_dir, recursive = TRUE))
  
  shapefile <- data.frame(ID = "TEST1", LAT = 30.8166, LONG = -100.0723)
  log_file <- file.path(work_dir, "error.log")
  
  local_mocked_bindings(
     .daymet_download_range = function(lat, lon, start_year, end_year) {
      data.frame(
          year = rep(2010,365), yday = 1:365,
          tmax..deg.c. = rep(25,365), tmin..deg.c. = rep(15,365), prcp..mm.day. = rep(1.2,365),
          srad..W.m.2. = rep(200,365), dayl..s. = rep(43200,365), vp..Pa. = rep(1200,365)
      )
    },
    .package = "cropmodeldata"
  )
  
  process_weather_daymet(
    shapefile = shapefile,
    start_year = 2010,
    end_year = 2010,
    output_dir = work_dir,
    id_col = "ID",
    lat_col = "LAT",
    lon_col = "LONG",
    n_cores = 1,
    log_file = log_file
  )
  
  assert_wth_valid(file.path(work_dir, "TEST1.WTH"))
  station <- readLines(file.path(work_dir, "TEST1.WTH"))[3]
  expect_equal(as.numeric(substr(station, 8, 15)), 30.8166)
  expect_equal(as.numeric(substr(station, 17, 25)), -100.0723)
})

test_that("process_weather_nasapower_chirps runs successfully with mocks", {
  work_dir <- tempfile()
  dir.create(work_dir)
  on.exit(unlink(work_dir, recursive = TRUE))
  
  shapefile <- data.frame(ID = "TEST1", LAT = 40.0, LONG = -90.0)
  log_file <- file.path(work_dir, "error.log")
  
  local_mocked_bindings(
    vect = function(...) "mock_vect",
    project = function(...) "mock_project",
    crs = function(...) "mock_crs",
    extract = function(...) data.frame(lyr1 = 5.0, lyr2 = 6.0),
    rast = function(...) "mock_rast",
    time = function(...) as.Date(c("2010-01-01", "2010-01-02")),
    .package = "terra"
  )
  
  local_mocked_bindings(
    .period_file = function(urls, dest, ...) dest,
    .package = "cropmodeldata"
  )
  
  local_mocked_bindings(
    get_power = function(community, lonlat, pars, dates, temporal_api) {
      d <- seq(as.Date(dates[1]), as.Date(dates[2]), by = "day")
      data.frame(YEAR=as.integer(format(d,"%Y")), MM=as.integer(format(d,"%m")), DOY=as.integer(format(d,"%j")),
        T2M_MAX=25, T2M_MIN=15, ALLSKY_SFC_SW_DWN=18, PRECTOTCORR=1.2, T2MDEW=12, RH2M=80, WS2M=3)
    },
    .package = "nasapower"
  )
  
  process_weather_nasapower_chirps(
    shapefile = shapefile,
    start_year = 2010,
    end_year = 2010,
    output_dir = work_dir,
    id_col = "ID",
    lat_col = "LAT",
    lon_col = "LONG",
    n_cores = 1,
    log_file = log_file,
    chirps_cache_dir = file.path(work_dir, "chirps_cache")
  )
  
  assert_wth_valid(file.path(work_dir, "TEST1.WTH"))
})

test_that("process_weather_nasapower_chirps_v3 runs successfully with mocks", {
  work_dir <- tempfile()
  dir.create(work_dir)
  on.exit(unlink(work_dir, recursive = TRUE))
  
  shapefile <- data.frame(ID = "TEST1", LAT = 40.0, LONG = -90.0)
  log_file <- file.path(work_dir, "error.log")
  
  local_mocked_bindings(
    extract_chirps_v3_rainfall = function(...) {
      list(TEST1 = setNames(c(5.0, 6.0), c("2010001", "2010002")))
    },
    .package = "cropmodeldata"
  )
  
  local_mocked_bindings(
    get_power = function(community, lonlat, pars, dates, temporal_api) {
      d <- seq(as.Date(dates[1]), as.Date(dates[2]), by = "day")
      data.frame(YEAR=as.integer(format(d,"%Y")), MM=as.integer(format(d,"%m")), DOY=as.integer(format(d,"%j")),
        T2M_MAX=25, T2M_MIN=15, ALLSKY_SFC_SW_DWN=18, PRECTOTCORR=1.2, T2MDEW=12, RH2M=80, WS2M=3)
    },
    .package = "nasapower"
  )
  
  process_weather_nasapower_chirps_v3(
    shapefile = shapefile,
    start_year = 2010,
    end_year = 2010,
    output_dir = work_dir,
    id_col = "ID",
    lat_col = "LAT",
    lon_col = "LONG",
    n_cores = 1,
    log_file = log_file,
    chirps_cache_dir = file.path(work_dir, "chirps_v3_cache"),
    chirps_product = "rnl",
    chirps_stream = "final",
    chirps_fetch_mode = "monthly_netcdf",
    chirps_months = c(1)
  )
  
  assert_wth_valid(file.path(work_dir, "TEST1.WTH"))
})

test_that("process_weather_agera5 runs successfully with mocks", {
  # AgERA5 is an optional source: ecmwfr is in Suggests, so it may be absent on
  # CI. Mocking requires the namespace to load, hence skip when not installed.
  skip_if_not_installed("ecmwfr")

  work_dir <- tempfile()
  dir.create(work_dir)
  on.exit(unlink(work_dir, recursive = TRUE))

  shapefile <- data.frame(ID = "TEST1", LAT = 40.0, LONG = -90.0)
  log_file <- file.path(work_dir, "error.log")

  local_mocked_bindings(
    # Credentials are outside the offline conversion contract.
    .agera5_ensure_ecmwfr_key = function(...) invisible(NULL),
    .agera5_download_job = function(job) list(
      ok = TRUE, cached = TRUE, job = job,
      data_files = paste0("fake_", job$tag, ".nc"), message = "mock cache hit"
    ),
    .package = "cropmodeldata"
  )
  
  local_mocked_bindings(
    vect = function(...) "mock_vect",
    extract = function(r, ...) {
      value <- if (grepl("24_hour_maximum", r, fixed = TRUE)) 298.15
      else if (grepl("24_hour_minimum", r, fixed = TRUE)) 288.15
      else if (grepl("solar_radiation", r, fixed = TRUE)) 15e6
      else if (grepl("precipitation", r, fixed = TRUE)) 2
      else if (grepl("dewpoint", r, fixed = TRUE)) 283.15
      else if (grepl("relative_humidity", r, fixed = TRUE)) 60
      else if (grepl("wind_speed", r, fixed = TRUE)) 3
      else stop("unexpected mocked AgERA5 variable")
      matrix(rep(value, 365), nrow = 1)
    },
    rast = function(path) path,
    time = function(...) seq(as.Date("2010-01-01"), as.Date("2010-12-31"), by = "day"),
    .package = "terra"
  )
  
  process_weather_agera5(
    shapefile = shapefile,
    start_year = 2010,
    end_year = 2010,
    output_dir = work_dir,
    id_col = "ID",
    lat_col = "LAT",
    lon_col = "LONG",
    n_cores = 1,
    log_file = log_file,
    agera5_cache_dir = file.path(work_dir, "agera5_cache")
  )
  
  assert_wth_valid(file.path(work_dir, "TEST1.WTH"))
})

test_that("process_weather_gridmet runs with complete provider variables", {
  work <- tempfile(); dir.create(work)
  on.exit(unlink(work, recursive = TRUE))
  dates <- seq(as.Date("2010-01-01"), as.Date("2010-12-31"), by = "day")
  cache <- file.path(work, "cache"); dir.create(cache)
  values <- c(tmmn=280, tmmx=295, pr=2, srad=150, vs=2, rmin=30, rmax=80)
  for (v in names(values)) {
    raster <- terra::rast(nrows=3, ncols=3, nlyrs=365, xmin=-91, xmax=-89, ymin=39, ymax=41, crs="EPSG:4326")
    terra::values(raster) <- values[[v]]
    terra::time(raster) <- dates
    terra::writeCDF(raster, file.path(cache,paste0(v,"_2010.nc")), varname=v, overwrite=TRUE)
  }
  process_weather_gridmet(data.frame(ID="TEST1",LAT=40,LONG=-90),2010,2010,work,"ID","LAT","LONG",1,file.path(work,"error.log"),cache)
  assert_wth_valid(file.path(work,"TEST1.WTH"))
})

# ===================================================================
# SOIL SOURCES
# ===================================================================

test_that("process_soils_soilgrids runs successfully with mocks", {
  work_dir <- tempfile()
  dir.create(work_dir)
  on.exit(unlink(work_dir, recursive = TRUE))
  
  # Create a dummy master SOL file
  master_sol <- file.path(work_dir, "master.SOL")
  writeLines(c(
    "*SOILS: Dummy Master",
    "*TEST0001     TEST_SOIL       40.000   -90.000",
    "@SITE        COUNTRY          LAT     LONG SCS FAMILY",
    " TEST_SOIL   World         40.000   -90.000",
    "@ SCOM  SALB  SLU1  SLDR  SLRO  SLNF  SLPF  SMHB  SMPX  SMKE",
    "    BN   .13     6    .6    73     1     1 IB001 IB001 IB001",
    "@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF  SLNI  SLHW  SLHB  SCEC  SADC",
    "     5   -99 0.100 0.200 0.300  1.00  10.0  1.40  1.00  20.0  40.0   0.0   -99   -99   -99   -99   -99"
  ), master_sol)
  
  shapefile <- data.frame(ID = "TEST1", LAT = 40.0, LONG = -90.0)
  output_csv <- file.path(work_dir, "soil_map.csv")
  output_sol_dir <- file.path(work_dir, "individual_sol")
  
  local_mocked_bindings(
    st_as_sf = function(x, coords, crs, ...) {
      class(x) <- c("sf", "data.frame")
      x
    },
    st_transform = function(x, ...) x,
    st_coordinates = function(x, ...) {
      matrix(c(-90.0, 40.0), nrow = nrow(x))
    },
    st_nearest_feature = function(x, y) {
      rep(1, nrow(x))
    },
    .package = "sf"
  )
  
  process_soils_soilgrids(
    grid_points = shapefile,
    source_sol_file = master_sol,
    output_csv_path = output_csv,
    output_sol_dir = output_sol_dir,
    id_col = "ID",
    numeric_only_ids = FALSE
  )
  
  expect_true(file.exists(output_csv))
  sol_path <- file.path(output_sol_dir, "TEST1.SOL")
  assert_sol_valid(sol_path)
  sol_lines <- readLines(sol_path, warn = FALSE)
  site_idx <- grep("^@SITE", sol_lines)[1] + 1L
  expect_equal(as.numeric(substr(sol_lines[site_idx], 26, 33)), 40.0, tolerance = 1e-3)
  expect_equal(as.numeric(substr(sol_lines[site_idx], 35, 42)), -90.0, tolerance = 1e-3)
})

test_that("process_soils_soilgrids_online runs successfully with mocks", {
  work_dir <- tempfile()
  dir.create(work_dir)
  on.exit(unlink(work_dir, recursive = TRUE))
  
  # Inject USE_REST_API = TRUE in the global scope for the test
  assign("USE_REST_API", TRUE, envir = globalenv())
  on.exit(rm("USE_REST_API", envir = globalenv()), add = TRUE)
  
  # Mock JSON REST response
  local_mocked_bindings(
    GET = function(...) {
      mock_response <- list(
        status_code = 200,
        content = charToRaw('{"properties": {"layers": [
          {"name": "clay", "depths": [{"label": "0-5cm", "values": {"mean": 200}}]},
          {"name": "sand", "depths": [{"label": "0-5cm", "values": {"mean": 400}}]},
          {"name": "silt", "depths": [{"label": "0-5cm", "values": {"mean": 400}}]},
          {"name": "soc", "depths": [{"label": "0-5cm", "values": {"mean": 150}}]},
          {"name": "bdod", "depths": [{"label": "0-5cm", "values": {"mean": 130}}]},
          {"name": "cfvo", "depths": [{"label": "0-5cm", "values": {"mean": 10}}]}
        ]}}')
      )
      payload <- jsonlite::fromJSON(rawToChar(mock_response$content),simplifyVector=FALSE)
      payload$properties$layers <- lapply(payload$properties$layers,function(layer) {
        value <- layer$depths[[1]]$values
        layer$depths <- lapply(c("0-5cm","5-15cm","15-30cm","30-60cm","60-100cm","100-200cm"),
                              function(label) list(label=label,values=value))
        layer
      })
      mock_response$content <- charToRaw(jsonlite::toJSON(payload,auto_unbox=TRUE))
      class(mock_response) <- "response"
      mock_response
    },
    status_code = function(r) r$status_code,
    content = function(r, as = "text", encoding = "UTF-8") rawToChar(r$content),
    .package = "httr"
  )
  
  # sf methods mock
  local_mocked_bindings(
    st_transform = function(x, ...) x,
    st_coordinates = function(x, ...) matrix(c(-90.0, 40.0), nrow = 1),
    .package = "sf"
  )
  
  shapefile <- data.frame(ID = "TEST1", LAT = 40.0, LONG = -90.0)
  shapefile[["geometry"]] <- sf::st_sfc(sf::st_point(c(-90.0, 40.0)))
  class(shapefile) <- c("sf", "data.frame")
  attr(shapefile, "sf_column") <- "geometry"
  
  output_csv <- file.path(work_dir, "soil_map.csv")
  output_sol_dir <- file.path(work_dir, "individual_sol")
  dir.create(output_sol_dir, recursive = TRUE, showWarnings = FALSE)
  
  process_soils_soilgrids_online(
    gridfile = shapefile,
    soilfile_csv_path = output_csv,
    output_sol_dir = output_sol_dir,
    id_col = "ID"
  )
  
  expect_true(file.exists(output_csv))
  sol_path <- file.path(output_sol_dir, "TEST1.SOL")
  assert_sol_valid(sol_path)
  sol_lines <- readLines(sol_path, warn = FALSE)
  site_idx <- grep("^@SITE", sol_lines)[1] + 1L
  expect_equal(as.numeric(substr(sol_lines[site_idx], 26, 33)), 40.0, tolerance = 1e-3)
  expect_equal(as.numeric(substr(sol_lines[site_idx], 35, 42)), -90.0, tolerance = 1e-3)
})

test_that("process_soils_ssurgo runs successfully with mocks", {
  work_dir <- tempfile()
  dir.create(work_dir)
  on.exit(unlink(work_dir, recursive = TRUE))
  
  shapefile <- data.frame(ID = "TEST1", LAT = 40.0, LONG = -90.0)
  shapefile[["geometry"]] <- sf::st_sfc(sf::st_point(c(-90.0, 40.0)))
  class(shapefile) <- c("sf", "data.frame")
  attr(shapefile, "sf_column") <- "geometry"
  
  local_mocked_bindings(
    robust_SDA_spatialQuery = function(point_sf, what, ...) {
      list(ok = TRUE, data = data.frame(mukey = "12345"), error = NA_character_)
    },
    robust_SDA_query = function(query, ...) {
      if (grepl("brockdepmin", query)) {
        # SDA commonly returns numeric-looking columns as character data.
        # Keep the mock faithful so the R path cannot regress to min() on text.
        list(ok = TRUE, data = data.frame(mukey = "12345", brockdepmin = "200.0"), error = NA_character_)
      } else {
        list(ok = TRUE, data = data.frame(
          mukey = "12345",
          cokey = "cokey1",
          comppct_r = 100,
          hzdept_r = 0,
          hzdepb_r = 15,
          claytotal_r = 20.0,
          sandtotal_r = 40.0,
          om_r = 1.5,
          dbthirdbar_r = 1.4
        ), error = NA_character_)
      }
    },
    .package = "cropmodeldata"
  )
  
  local_mocked_bindings(
    st_as_sf = function(...) {
      sf_obj <- data.frame(ID = "TEST1")
      sf_obj[["geometry"]] <- sf::st_sfc(sf::st_point(c(-90.0, 40.0)))
      class(sf_obj) <- c("sf", "data.frame")
      attr(sf_obj, "sf_column") <- "geometry"
      sf_obj
    },
    st_drop_geometry = function(x) {
      x[["geometry"]] <- NULL
      class(x) <- "data.frame"
      x
    },
    st_coordinates = function(...) matrix(c(-90.0, 40.0), nrow = 1),
    .package = "sf"
  )
  
  local_mocked_bindings(
    pblapply = function(X, FUN, ..., cl = NULL) {
      expect_null(cl) # A four-core macOS request must never select fork workers.
      lapply(X, FUN, ...)
    },
    .package = "pbapply"
  )

  output_csv <- file.path(work_dir, "soil_map.csv")
  output_sol_dir <- file.path(work_dir, "individual_sol")
  dir.create(output_sol_dir, recursive = TRUE, showWarnings = FALSE)
  
  process_soils_ssurgo(
    grid_points = shapefile,
    output_dir_csv = output_csv,
    output_dir_individual = output_sol_dir,
    n_cores = if (Sys.info()[["sysname"]] == "Darwin") 4L else 1L,
    id_col = "ID",
    lat_col = "LAT",
    long_col = "LONG",
    format_sql_func = function(x) paste0("('", x, "')")
  )
  
  expect_true(file.exists(output_csv))
  sol_path <- file.path(output_sol_dir, "TEST1.SOL")
  assert_sol_valid(sol_path)
  sol_lines <- readLines(sol_path, warn = FALSE)
  site_idx <- grep("^@SITE", sol_lines)[1] + 1L
  expect_equal(as.numeric(substr(sol_lines[site_idx], 26, 33)), 40.0, tolerance = 1e-3)
  expect_equal(as.numeric(substr(sol_lines[site_idx], 35, 42)), -90.0, tolerance = 1e-3)
})

test_that("process_soils_ssurgo_alderman runs successfully with mocks", {
  work_dir <- tempfile()
  dir.create(work_dir)
  on.exit(unlink(work_dir, recursive = TRUE))
  
  shapefile <- data.frame(ID = "TEST1", LAT = 40.0, LONG = -90.0)
  shapefile[["geometry"]] <- sf::st_sfc(sf::st_point(c(-90.0, 40.0)))
  class(shapefile) <- c("sf", "data.frame")
  attr(shapefile, "sf_column") <- "geometry"
  
  local_mocked_bindings(
    robust_SDA_spatialQuery_alderman = function(point_sf, what, ...) {
      data.frame(mukey = "12345")
    },
    robust_SDA_query_alderman = function(query, ...) {
      if (grepl("muaggatt", query)) {
        data.frame(mukey = "12345", brockdepmin = "200.0")
      } else if (grepl("component", query)) {
        data.frame(
          compname = "Miami",
          cokey = "cokey1",
          mukey = "12345",
          comppct_r = 100,
          hydgrp = "B",
          slope_r = 2.0,
          drainage = "Well drained",
          albedodry_r = 0.13
        )
      } else {
        data.frame(
          hzdept_r = 0,
          hzdepb_r = 15,
          dbovendry_r = 1.45,
          dbtenthbar_r = 1.4,
          dbthirdbar_r = 1.4,
          dbfifteenbar_r = 1.5,
          wsatiated_r = 45.0,
          wtenthbar_r = 25.0,
          wthirdbar_r = 20.0,
          partdensity = 2.65,
          ksat_r = 15.0,
          wfifteenbar_r = 10.0,
          sandtotal_r = 40.0,
          claytotal_r = 20.0,
          silttotal_r = 40.0,
          om_r = 1.5,
          hzname = "Ap",
          fragvol_r = NA_real_,
          cokey = "cokey1"
        )
      }
    },
    .package = "cropmodeldata"
  )
  
  local_mocked_bindings(
    st_as_sf = function(...) {
      sf_obj <- data.frame(ID = "TEST1")
      sf_obj[["geometry"]] <- sf::st_sfc(sf::st_point(c(-90.0, 40.0)))
      class(sf_obj) <- c("sf", "data.frame")
      attr(sf_obj, "sf_column") <- "geometry"
      sf_obj
    },
    st_drop_geometry = function(x) {
      x[["geometry"]] <- NULL
      class(x) <- "data.frame"
      x
    },
    st_coordinates = function(...) matrix(c(-90.0, 40.0), nrow = 1),
    st_as_text = function(...) "POINT(-90 40)",
    .package = "sf"
  )
  
  local_mocked_bindings(
    pblapply = function(X, FUN, ..., cl = NULL) {
      expect_null(cl) # A four-core macOS request must never select fork workers.
      lapply(X, FUN, ...)
    },
    .package = "pbapply"
  )

  output_csv <- file.path(work_dir, "soil_map.csv")
  output_sol_dir <- file.path(work_dir, "individual_sol")
  dir.create(output_sol_dir, recursive = TRUE, showWarnings = FALSE)
  
  process_soils_ssurgo_alderman(
    grid_points = shapefile,
    output_dir_csv = output_csv,
    output_dir_individual = output_sol_dir,
    n_cores = if (Sys.info()[["sysname"]] == "Darwin") 4L else 1L,
    id_col = "ID",
    lat_col = "LAT",
    long_col = "LONG",
    format_sql_func = function(x) paste0("('", x, "')")
  )
  
  expect_true(file.exists(output_csv))
  sol_path <- file.path(output_sol_dir, "TEST1.SOL")
  assert_sol_valid(sol_path)
  sol_lines <- readLines(sol_path, warn = FALSE)
  site_idx <- grep("^@SITE", sol_lines)[1] + 1L
  expect_equal(as.numeric(substr(sol_lines[site_idx], 26, 33)), 40.0, tolerance = 1e-3)
  expect_equal(as.numeric(substr(sol_lines[site_idx], 35, 42)), -90.0, tolerance = 1e-3)
})

test_that("process_soils_hwsd runs successfully with mocks", {
  # HWSD uses DBI + RSQLite, both in Suggests, so they may be absent on CI.
  skip_if_not_installed("DBI")
  skip_if_not_installed("RSQLite")

  work_dir <- tempfile()
  dir.create(work_dir)
  on.exit(unlink(work_dir, recursive = TRUE))

  # Create a dummy raster TIFF file
  dummy_tif <- file.path(work_dir, "dummy_hwsd.tif")
  writeLines("", dummy_tif)
  
  # Create a dummy SQLite DB
  dummy_db <- file.path(work_dir, "dummy_hwsd.sqlite")
  con <- DBI::dbConnect(RSQLite::SQLite(), dummy_db)
  DBI::dbExecute(con, "CREATE TABLE HWSD2_LAYERS (
    HWSD2_SMU_ID INTEGER, SEQUENCE INTEGER, SHARE REAL,
    TOPDEP REAL, BOTDEP REAL, SAND REAL, CLAY REAL, SILT REAL,
    BULK REAL, ORG_CARBON REAL, COARSE REAL
  )")
  DBI::dbExecute(con, "INSERT INTO HWSD2_LAYERS VALUES (1, 1, 100, 0, 15, 40.0, 20.0, 40.0, 1.40, 1.0, 0.0)")
  DBI::dbDisconnect(con)
  
  local_mocked_bindings(
    rast = function(...) "mock_rast",
    vect = function(...) "mock_vect",
    same.crs = function(...) TRUE,
    extract = function(...) data.frame(lyr1 = 1),
    .package = "terra"
  )
  
  shapefile <- data.frame(ID = "TEST1", LAT = 40.0, LONG = -90.0)
  output_csv <- file.path(work_dir, "soil_map.csv")
  output_sol_dir <- file.path(work_dir, "individual_sol")
  
  process_soils_hwsd(
    grid_points = shapefile,
    hwsd_raster_file = dummy_tif,
    hwsd_db_file = dummy_db,
    output_csv_path = output_csv,
    output_sol_dir = output_sol_dir,
    id_col = "ID",
    lat_col = "LAT",
    long_col = "LONG"
  )
  
  expect_true(file.exists(output_csv))
  sol_path <- file.path(output_sol_dir, "TEST1.SOL")
  assert_sol_valid(sol_path)
  sol_lines <- readLines(sol_path, warn = FALSE)
  site_idx <- grep("^@SITE", sol_lines)[1] + 1L
  expect_equal(as.numeric(substr(sol_lines[site_idx], 26, 33)), 40.0, tolerance = 1e-3)
  expect_equal(as.numeric(substr(sol_lines[site_idx], 35, 42)), -90.0, tolerance = 1e-3)
})

test_that("process_weather_era5_land runs successfully with mocks", {
  skip_if_not_installed("ecmwfr")

  work_dir <- tempfile()
  dir.create(work_dir)
  on.exit(unlink(work_dir, recursive = TRUE))

  shapefile <- data.frame(ID = "TEST1", LAT = 40.0, LONG = -90.0)
  log_file <- file.path(work_dir, "error.log")

  # Mock downloading by writing a synthetic CSV to the raw_csv destination
  local_mocked_bindings(
    # Never consult a developer keyring or require CI secrets.
    .cropmodeldata_ensure_cds_credentials = function(...) invisible(NULL),
    .download_era5_land_point_csv = function(latitude, longitude, start_date, end_date, target_file, ...) {
      df <- data.frame(
        time = seq(as.POSIXct("2010-01-01 00:00:00", tz = "UTC"), as.POSIXct("2010-12-31 23:00:00", tz = "UTC"), by = "hour"),
        `2m_temperature` = runif(8760, 280, 295),
        `2m_dewpoint_temperature` = runif(8760, 275, 285),
        `total_precipitation` = runif(8760, 0, 0.005),
        `surface_solar_radiation_downwards` = runif(8760, 1e5, 1e6),
        `10m_u_component_of_wind` = runif(8760, -5, 5),
        `10m_v_component_of_wind` = runif(8760, -5, 5),
        check.names = FALSE
      )
      readr::write_csv(df, target_file)
    },
    .package = "cropmodeldata"
  )

  process_weather_era5_land(
    shapefile = shapefile,
    start_year = 2010,
    end_year = 2010,
    output_dir = work_dir,
    id_col = "ID",
    lat_col = "LAT",
    lon_col = "LONG",
    n_cores = 1,
    log_file = log_file
  )

  assert_wth_valid(file.path(work_dir, "TEST1.WTH"))
})
