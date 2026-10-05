library(testthat)
library(cropmodeldata)

# Offline tests for the new gNATSGO (soil), DWD and E-OBS (weather) sources.
# The network-bound lookups are isolated from the physics/formatting helpers,
# which are exercised here with deterministic synthetic inputs (no network, no
# DSSAT install). Mirrors python/tests/test_new_sources.py.

# ===================================================================
# DWD: solar radiation from sunshine duration + dew point
# ===================================================================
test_that("DWD extraterrestrial radiation peaks in summer", {
  Ra_win <- cropmodeldata:::.dwd_extraterrestrial(50, 15)$Ra
  Ra_sum <- cropmodeldata:::.dwd_extraterrestrial(50, 196)$Ra
  expect_gt(Ra_sum, Ra_win)
  expect_gt(Ra_win, 0)
})

test_that("DWD SRAD from sunshine is in a physical range", {
  e <- cropmodeldata:::.dwd_extraterrestrial(50, 196)
  N <- 24 / pi * e$ws
  rs_full <- cropmodeldata:::.dwd_srad_from_sunshine(50, 196, N)       # clear sky
  expect_true(rs_full > 18 && rs_full < 32)
  rs_zero <- cropmodeldata:::.dwd_srad_from_sunshine(50, 196, 0)       # diffuse only
  expect_true(rs_zero > 0 && rs_zero < rs_full)
  expect_true(is.na(cropmodeldata:::.dwd_srad_from_sunshine(50, 196, NA)))
})

test_that("DWD dew point from vapour pressure", {
  td <- cropmodeldata:::.dwd_tdew_from_vp(12.27)
  expect_lt(abs(td - 10.0), 0.5)
})

# ===================================================================
# E-OBS: dew point from RH + .WTH writer
# ===================================================================
test_that("E-OBS dew point from RH and writer", {
  td <- cropmodeldata:::.eobs_tdew_from_rh(23.0, 65.0)
  expect_true(td > 15 && td < 17)

  dates <- seq(as.Date("2019-01-01"), as.Date("2019-12-31"), by = "day")
  df <- data.frame(
    DATE = sprintf("%d%03d", as.integer(format(dates, "%Y")), as.integer(format(dates, "%j"))),
    YEAR = as.integer(format(dates, "%Y")), MM = as.integer(format(dates, "%m")),
    SRAD = 15, TMAX = 20, TMIN = 9, RAIN = 1, TDEW = 8, RH2M = 70, WIND = 3)
  work <- tempfile(); dir.create(work); on.exit(unlink(work, recursive = TRUE))
  cropmodeldata:::.eobs_write_wth(df, "EOBS_T", 50.0, 8.0, work)
  out <- file.path(work, "EOBS_T.WTH")
  expect_true(file.exists(out))
  ln <- readLines(out)
  expect_true(grepl("\\$WEATHER DATA: E-OBS", ln[1]))
  expect_true(any(grepl("@  DATE", ln)))
  expect_equal(sum(grepl("^2019", ln)), 365)
})

# ===================================================================
# gNATSGO: the .SOL writer (no network)
# ===================================================================
test_that("gNATSGO .SOL writer produces a valid profile", {
  `%>%` <- dplyr::`%>%`
  profile <- data.frame(
    ID = "00000099", latitude = 42.0, longitude = -93.0,
    depth_range = c("0-5cm", "5-20cm"),
    clay_pct = c(25, 26), sand_pct = c(35, 34), silt_pct = c(40, 40),
    om_pct = c(3.0, 2.5), bulk_density = c(1.3, 1.35),
    SLLL = c(0.12, 0.13), SDUL = c(0.28, 0.29), SSAT = c(0.45, 0.45))
  work <- tempfile(); dir.create(work); on.exit(unlink(work, recursive = TRUE))
  cropmodeldata:::format_dssat_soil_gnatsgo(profile, work)
  out <- file.path(work, "00000099.SOL")
  expect_true(file.exists(out))
  txt <- readLines(out)
  expect_true(any(grepl("USA gNATSGO Soil Profiles", txt)))
  expect_true(any(grepl("@  SLB", txt)))
})

# ===================================================================
# iSDAsoil (Africa): uint8 back-transformation
# ===================================================================
test_that("iSDAsoil back-transform converts stored values correctly", {
  expect_equal(cropmodeldata:::.isda_back_transform("clay_content", 42), 42)
  expect_equal(cropmodeldata:::.isda_back_transform("bulk_density", 117), 1.17)
  expect_equal(cropmodeldata:::.isda_back_transform("carbon_organic", 30), exp(3) - 1, tolerance = 1e-6)
  expect_true(is.na(cropmodeldata:::.isda_back_transform("clay_content", 255)))  # nodata
})

# ===================================================================
# Xavier (Brazil): Rs passes through (already MJ/m^2/day)
# ===================================================================
test_that("Xavier writer does not rescale solar radiation", {
  dates <- seq(as.Date("2015-01-01"), as.Date("2015-12-31"), by = "day")
  df <- data.frame(
    DATE = sprintf("%d%03d", as.integer(format(dates, "%Y")), as.integer(format(dates, "%j"))),
    YEAR = as.integer(format(dates, "%Y")), MM = as.integer(format(dates, "%m")),
    SRAD = 22, TMAX = 32, TMIN = 22, RAIN = 3, TDEW = 20, RH2M = 75, WIND = 2.5)
  work <- tempfile(); dir.create(work); on.exit(unlink(work, recursive = TRUE))
  cropmodeldata:::.xavier_write_wth(df, "BR1", -15.8, -47.9, work)
  ln <- readLines(file.path(work, "BR1.WTH"))
  expect_true(grepl("BR-DWGD/Xavier", ln[1]))
  expect_equal(as.numeric(substr(ln[5], 8, 13)), 22.0, tolerance = 0.05)
})

# ===================================================================
# CMFD (China): RH/TDEW from specific humidity
# ===================================================================
test_that("CMFD derives plausible RH/TDEW from specific humidity", {
  rt <- cropmodeldata:::.cmfd_rh_tdew(0.004, 10.0, 90000.0)
  expect_true(rt$rh > 30 && rt$rh < 70)
  expect_true(rt$tdew < 10)
})

# ===================================================================
# LUCAS (Europe): .SOL writer
# ===================================================================
test_that("LUCAS .SOL writer flags topsoil extrapolation", {
  profile <- data.frame(
    ID = "L1", latitude = 50.8, longitude = 6.1, depth_top = c(0, 20), depth_bottom = c(20, 150),
    clay_pct = 22, sand_pct = 40, silt_pct = 38, om_pct = 3.1, bulk_density = 1.5,
    SLLL = 0.13, SDUL = 0.26, SSAT = 0.40)
  work <- tempfile(); dir.create(work); on.exit(unlink(work, recursive = TRUE))
  cropmodeldata:::format_dssat_soil_lucas(profile, work)
  txt <- readLines(file.path(work, "L1.SOL"))
  expect_true(any(grepl("LUCAS Topsoil", txt)))
  expect_true(any(grepl("EXTRAPOLATED", txt)))
})

# ===================================================================
# Shared gridded weather / raster-soil helpers
# ===================================================================
test_that("gridded weather writer produces DSSAT WTH", {
  dates <- seq(as.Date("2001-01-01"), as.Date("2001-12-31"), by = "day")
  df <- data.frame(
    DATE = sprintf("%d%03d", as.integer(format(dates, "%Y")), as.integer(format(dates, "%j"))),
    YEAR = as.integer(format(dates, "%Y")), MM = as.integer(format(dates, "%m")),
    SRAD = 18, TMAX = 25, TMIN = 12, RAIN = 2, TDEW = 9, RH2M = 70, WIND = 2)
  work <- tempfile(); dir.create(work); on.exit(unlink(work, recursive = TRUE))
  cropmodeldata:::weather_write_wth(df, "WX1", 35, -90, work, "TESTGRID", "TGRD")
  txt <- readLines(file.path(work, "WX1.WTH"))
  expect_true(grepl("\\$WEATHER DATA: TESTGRID", txt[1]))
  expect_true(any(grepl("@  DATE", txt)))
  expect_equal(cropmodeldata:::weather_convert_units(300, "K", "temp"), 26.85, tolerance = 1e-6)
  expect_equal(cropmodeldata:::weather_convert_units(100, "W m-2", "srad"), 8.64, tolerance = 1e-6)
})

test_that("raster soil texture helper maps USDA class", {
  expect_equal(as.numeric(cropmodeldata:::soil_texture_to_pct(9)), c(32, 34, 34))
})

test_that("corrupt NetCDF validators reject bogus cache files", {
  bad <- tempfile(fileext = ".nc")
  writeBin(charToRaw("not a netcdf"), bad)
  expect_false(cropmodeldata:::.gridmet_valid_netcdf(bad))
  expect_false(cropmodeldata:::.chirps_valid_netcdf(bad))
  expect_false(cropmodeldata:::.chirps_v3_valid_netcdf(bad))
})

test_that("rainfall merge helper replaces matching dates only", {
  df <- data.frame(DATE = c("2010001", "2010002", "2010003"),
                   RAIN = c(1L, 1L, 1L))
  res <- merge_rainfall_into_weather(df, c("2010002" = 9.5, "2010004" = 4.0))
  expect_equal(res$n_replaced, 1)
  expect_equal(res$weather_data$RAIN, c(1, 9.5, 1))
  expect_true(is.double(res$weather_data$RAIN))
})

test_that("CDS credential setup writes temporary cdsapirc", {
  old <- Sys.getenv(c("CDSAPI_KEY", "CDSAPI_URL", "CDSAPI_RC"), unset = NA)
  on.exit({
    for (nm in names(old)) {
      if (is.na(old[[nm]])) {
        Sys.unsetenv(nm)
      } else {
        do.call(Sys.setenv, stats::setNames(as.list(old[[nm]]), nm))
      }
    }
  }, add = TRUE)
  Sys.unsetenv(c("CDSAPI_KEY", "CDSAPI_URL", "CDSAPI_RC"))

  work <- tempfile(); dir.create(work); on.exit(unlink(work, recursive = TRUE), add = TRUE)
  rc <- file.path(work, ".cdsapirc")
  meta <- setup_cds_credentials(
    token = "dummy-token",
    rc_path = rc,
    overwrite = TRUE,
    prompt = FALSE,
    set_ecmwfr_key = FALSE,
    quiet = TRUE
  )
  txt <- readLines(rc)
  expect_true(any(grepl("url: https://cds.climate.copernicus.eu/api", txt, fixed = TRUE)))
  expect_true(any(grepl("key: dummy-token", txt, fixed = TRUE)))
  expect_equal(meta$path, rc)
  expect_equal(Sys.getenv("CDSAPI_KEY"), "dummy-token")
})

test_that("CHIRPS v3 path builder supports rnl and sat", {
  info <- cropmodeldata:::.chirps_v3_file_info(2010, 3, product = "rnl",
                                            stream = "final",
                                            fetch_mode = "monthly_netcdf")
  expect_equal(info$fname, "chirps-v3.0.2010.03.days_p05.nc")
  expect_true(grepl("/daily/final/rnl/netcdf/byMonth/", info$url, fixed = TRUE))

  info <- cropmodeldata:::.chirps_v3_file_info(1998, product = "sat",
                                            stream = "final",
                                            fetch_mode = "yearly_netcdf")
  expect_equal(info$fname, "chirps-v3.0.sat.1998.days_p05.nc")
  expect_true(grepl("/daily/final/sat/netcdf/byYear/", info$url, fixed = TRUE))
  months <- cropmodeldata:::.chirps_v3_months_for_range(2010, 2010, months = 3)
  expect_equal(unname(months[1, ]), c(2010, 3))
})

test_that("CHIRPS v3 options validation supports gee and remote_cog", {
  opt_cog <- cropmodeldata:::.chirps_v3_options(fetch_mode = "remote_cog")
  expect_equal(opt_cog$fetch_mode, "remote_cog")

  opt_gee <- cropmodeldata:::.chirps_v3_options(fetch_mode = "gee")
  expect_equal(opt_gee$fetch_mode, "gee")

  expect_error(cropmodeldata:::.chirps_v3_options(fetch_mode = "gee", stream = "prelim"))
})

test_that("CHIRPS v3 public path handles points outside its latitude coverage", {
  points <- data.frame(ID = "OUT", LAT = 65, LONG = 20)
  work <- tempfile(); dir.create(work); on.exit(unlink(work, recursive = TRUE), add = TRUE)
  result <- extract_chirps_v3_rainfall(
    points, 2010, 2010, "ID", "LAT", "LONG", work,
    fetch_mode = "remote_cog", months = 3
  )
  expect_named(result, "OUT")
  expect_length(result$OUT, 0)
  expect_error(
    extract_chirps_v3_rainfall(points, 2010, 2010, "ID", "LAT", "LONG", work,
                               fetch_mode = "remote_cog", months = 13),
    "1..12", fixed = TRUE
  )
})

test_that("AgERA5 time-series helpers match the Python API and unit conversions", {
  args <- names(formals(process_weather_agera5))
  expect_true(all(c("agera5_backend", "agera5_data_format",
                    "agera5_timeseries_chunk_degrees") %in% args))

  chunks <- cropmodeldata:::.agera5_split_timeseries_chunks(
    c(40, 40.1), c(-90, -89.9), chunk_degrees = 3.5
  )
  expect_length(chunks, 1)
  expect_lte(chunks[[1]]$area[1] - chunks[[1]]$area[3], 5)
  expect_lte(chunks[[1]]$area[4] - chunks[[1]]$area[2], 5)

  first <- cropmodeldata:::.agera5_split_timeseries_chunks(
    33.6816, -102.5220, chunk_degrees = 0.1
  )
  same_cell <- cropmodeldata:::.agera5_split_timeseries_chunks(
    33.7040, -102.4960, chunk_degrees = 0.1
  )
  adjacent <- cropmodeldata:::.agera5_split_timeseries_chunks(
    33.7510, -102.4490, chunk_degrees = 0.1
  )
  expect_equal(unname(first[[1]]$area), c(33.75, -102.55, 33.65, -102.45),
               tolerance = 1e-9)
  expect_gt(first[[1]]$area[1], first[[1]]$area[3])
  expect_gt(first[[1]]$area[4], first[[1]]$area[2])
  expect_equal(same_cell[[1]]$area, first[[1]]$area, tolerance = 1e-9)
  expect_false(isTRUE(all.equal(adjacent[[1]]$area, first[[1]]$area)))

  work <- tempfile(fileext = ".csv")
  on.exit(unlink(work), add = TRUE)
  readr::write_csv(data.frame(
    valid_time = "2010-01-01", latitude = 40, longitude = -90,
    Temperature_Air_2m_Max_24h = 300,
    Temperature_Air_2m_Min_24h = 280,
    Solar_Radiation_Flux = 12000000,
    Precipitation_Flux = 2,
    Dew_Point_Temperature_2m_Mean_24h = 275,
    Relative_Humidity_2m_15h = 60,
    Wind_Speed_10m_Mean_24h = 3
  ), work)
  parsed <- cropmodeldata:::.agera5_read_timeseries_csv(work)
  expect_equal(parsed$DATE, "2010001")
  expect_equal(parsed$TMAX, 26.85, tolerance = 1e-9)
  expect_equal(parsed$SRAD, 12)
})

test_that("AgERA5 time-series backend writes a complete weather file", {
  work <- tempfile(); dir.create(work); on.exit(unlink(work, recursive = TRUE), add = TRUE)
  csv_path <- file.path(work, "agera5_timeseries.csv")
  dates <- seq(as.Date("2010-01-01"), as.Date("2010-12-31"), by = "day")
  readr::write_csv(data.frame(
    valid_time = dates, latitude = 40, longitude = -90,
    Temperature_Air_2m_Max_24h = 300,
    Temperature_Air_2m_Min_24h = 280,
    Solar_Radiation_Flux = 12000000,
    Precipitation_Flux = 2,
    Dew_Point_Temperature_2m_Mean_24h = 275,
    Relative_Humidity_2m_15h = 60,
    Wind_Speed_10m_Mean_24h = 3
  ), csv_path)
  local_mocked_bindings(
    .agera5_download_timeseries_job = function(job) csv_path,
    .package = "cropmodeldata"
  )
  points <- data.frame(ID = "P1", LAT = 40, LONG = -90)
  cropmodeldata:::.process_weather_agera5_timeseries(
    points, 2010, 2010, file.path(work, "out"), "ID", "LAT", "LONG", 1,
    file.path(work, "errors.log"), file.path(work, "cache")
  )
  out <- file.path(work, "out", "P1.WTH")
  expect_true(file.exists(out))
  expect_equal(sum(grepl("^2010", readLines(out))), 365)
})

test_that("AgERA5 R time-series cache supports concurrent cache hits", {
  work <- tempfile(); dir.create(work); on.exit(unlink(work, recursive = TRUE), add = TRUE)
  cache <- file.path(work, "cache"); dir.create(cache)
  points <- data.frame(ID = "P1", LAT = 33.6816, LONG = -102.5220)
  chunk <- cropmodeldata:::.agera5_split_timeseries_chunks(
    points$LAT, points$LONG, chunk_degrees = 0.1
  )[[1]]
  for (year in 2010:2011) {
    dates <- seq(as.Date(sprintf("%d-01-01", year)),
                 as.Date(sprintf("%d-12-31", year)), by = "day")
    path <- cropmodeldata:::.agera5_timeseries_cache_path(cache, year, chunk$area, "csv")
    readr::write_csv(data.frame(
      valid_time = dates, latitude = 33.7, longitude = -102.5,
      Temperature_Air_2m_Max_24h = 300,
      Temperature_Air_2m_Min_24h = 280,
      Solar_Radiation_Flux = 12000000,
      Precipitation_Flux = 2,
      Dew_Point_Temperature_2m_Mean_24h = 275,
      Relative_Humidity_2m_15h = 60,
      Wind_Speed_10m_Mean_24h = 3
    ), path)
  }
  cropmodeldata:::.process_weather_agera5_timeseries(
    points, 2010, 2011, file.path(work, "out"), "ID", "LAT", "LONG", 2,
    file.path(work, "errors.log"), cache,
    agera5_timeseries_chunk_degrees = 0.1
  )
  out <- file.path(work, "out", "P1.WTH")
  expect_true(file.exists(out))
  expect_equal(sum(grepl("^201[01]", readLines(out))), 730)
})

test_that("Alderman coordinate APIs accept lon and long aliases", {
  point_from_lon <- cropmodeldata:::.alderman_point_geometry(lat = 40, lon = -90,
                                                          required = TRUE)
  point_from_long <- cropmodeldata:::.alderman_point_geometry(lat = 40, long = -90,
                                                           required = TRUE)
  expect_equal(sf::st_coordinates(point_from_lon), sf::st_coordinates(point_from_long))
  expect_error(
    cropmodeldata:::.alderman_point_geometry(lat = 40, lon = -90, long = -91),
    "different values"
  )
  expect_true("lon" %in% names(formals(pull_profile_by_name_alderman)))
  expect_true("lon" %in% names(formals(pull_profile_by_coords_alderman)))
})

# ===================================================================
# AgMIP/Han: wrapper around external .SOL mapper
# ===================================================================
test_that("AgMIP wrapper maps external DSSAT profiles", {
  master <- c(
    "*AGMIP001 AgMIP test profile A",
    "@SITE        COUNTRY          LAT     LONG SCS FAMILY",
    " SITEA       Test          10.0000  20.0000 -99",
    "@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI",
    "    15   -99 0.100 0.250 0.430 1.00  -99 1.30 1.20 22.0 38.0",
    "*AGMIP002 AgMIP test profile B",
    "@SITE        COUNTRY          LAT     LONG SCS FAMILY",
    " SITEB       Test         -12.0000  35.0000 -99",
    "@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI",
    "    15   -99 0.120 0.270 0.440 1.00  -99 1.25 1.40 28.0 34.0"
  )
  work <- tempfile(); dir.create(work); on.exit(unlink(work, recursive = TRUE))
  master_path <- file.path(work, "AGMIP_TEST.SOL")
  writeLines(master, master_path, useBytes = TRUE)
  points <- data.frame(ID = "P7", LAT = -12.1, LONG = 35.1)
  mapping <- process_soils_agmip(points, master_path, file.path(work, "soil.csv"),
                                 file.path(work, "sol"))
  expect_equal(mapping$SOURCE_SOIL_ID[1], "AGMIP002")
  out <- file.path(work, "sol", "00000007.SOL")
  expect_true(file.exists(out))
  expect_true(startsWith(readLines(out, n = 1), "*00000007"))
})

# ===================================================================
# Public exports present
# ===================================================================
test_that("new public entry points are exported", {
  for (fn in c("process_soils_gnatsgo", "process_weather_dwd", "process_weather_eobs",
               "process_soils_isdasoil", "process_soils_lucas",
               "process_weather_xavier", "process_weather_cmfd",
               "process_soils_agmip",
               "process_weather_chelsa_w5e5", "process_weather_agmerra",
               "process_weather_agcfsr", "process_weather_silo",
               "process_weather_prism", "process_soils_hihydrosoil",
               "process_soils_slga", "process_weather_mswx",
               "process_weather_mswep", "process_weather_crujra",
               "process_weather_terraclimate", "process_soils_wise30sec",
               "process_soils_wosis",
               "process_weather_era5_land",
               "process_weather_aphrodite", "process_weather_anusplin",
               "process_weather_tamsat", "process_weather_ghcn",
               "process_weather_pgf", "process_weather_merra2",
               "process_soils_gsde", "process_soils_china",
               "process_soils_febr", "process_soils_slc",
               "process_soils_esdb", "process_soils_openlandmap",
               "extract_chirps_v3_rainfall", "process_weather_nasapower_chirps_v3",
               "merge_rainfall_into_weather", "setup_cds_credentials",
               "era5land_set_cds_key")) {
    expect_true(exists(fn, where = asNamespace("cropmodeldata")))
  }
})

test_that("Saxton & Rawls SSKS calculation and SOL formatting works across soil sources", {
  ssks <- cropmodeldata:::.saxton_rawls_ssks(theta_s = 0.45, theta_33 = 0.28, theta_1500 = 0.15, coarse_fraction = 0, bulk_density = 1.35)
  expect_true(ssks >= 0.1 && ssks <= 100.0)

  prof <- data.frame(
    ID = "P1", latitude = 30.0, longitude = -85.0,
    depth_range = "0-20cm",
    clay_pct = 15.0, sand_pct = 60.0, silt_pct = 25.0,
    om_pct = 1.5, bulk_density = 1.35,
    SLLL = 0.15, SDUL = 0.28, SSAT = 0.45,
    SSKS = ssks,
    stringsAsFactors = FALSE
  )

  work <- tempfile(); dir.create(work); on.exit(unlink(work, recursive = TRUE))
  cropmodeldata:::format_dssat_soil_single(prof, work)
  txt <- readLines(file.path(work, "P1.SOL"))
  expect_true(any(grepl(sprintf("%.2f", ssks), txt)))
  expect_false(any(grepl("  1.00   -99", txt)))

  work2 <- tempfile(); dir.create(work2); on.exit(unlink(work2, recursive = TRUE), add = TRUE)
  cropmodeldata:::format_dssat_soil_gnatsgo(prof, work2)
  txt2 <- readLines(file.path(work2, "P1.SOL"))
  expect_true(any(grepl(sprintf("%.2f", ssks), txt2)))
  expect_false(any(grepl("  1.00   -99", txt2)))
})
