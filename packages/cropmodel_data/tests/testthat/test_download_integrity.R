# Downloads are shared and resumed, and an outage is never mistaken for missing data.
# Mirrors tests/test_download_integrity.py.

integrity_points <- function(ids, lats, lons)
  sf::st_as_sf(data.frame(ID = ids, LAT = lats, LONG = lons), coords = c("LONG", "LAT"), crs = 4326, remove = FALSE)
integrity_dir <- function(env = parent.frame()) {
  path <- tempfile("integrity-"); dir.create(path)
  withr::defer(unlink(path, recursive = TRUE), envir = env)
  path
}
integrity_status <- function(folder) vapply(provider_outcomes(folder), `[[`, character(1), "status")
integrity_outage <- function(...) stop(structure(class = c("dssat_connectivity_error", "error", "condition"),
                                                 list(message = "connection refused", call = NULL)))
integrity_files <- function(folder, pattern) list.files(folder, pattern = paste0("\\.", pattern, "$"))

# A server for .http_get: answers each call with the next reply, list(status, body or file, headers);
# the last one repeats. A character reply is a connection error. Returns a call counter.
integrity_server <- function(..., env = parent.frame()) {
  replies <- list(...); calls <- new.env(); calls$n <- 0L
  local_mocked_bindings(.http_get = function(url, ...) {
    calls$n <- calls$n + 1L
    reply <- replies[[min(calls$n, length(replies))]]
    if (is.character(reply)) stop("connection failed: ", reply)
    body <- if (is.null(reply$body)) "" else reply$body
    for (part in list(...)) if (!is.null(part$output$path)) {
      if (is.null(reply$file)) cat(body, file = part$output$path) else file.copy(reply$file, part$output$path, overwrite = TRUE)
    }
    structure(class = "response", list(
      url = url, status_code = as.integer(reply$status), content = charToRaw(body),
      headers = structure(c(list(`content-type` = "application/json"), reply$headers), class = c("insensitive", "list"))))
  }, .package = "cropmodeldata", .env = env)
  calls
}

# ---------------------------------------------------------------- shared helpers

test_that("an incomplete download is repeated and never replaces the cached file", {
  folder <- integrity_dir(); dest <- file.path(folder, "year.nc"); writeLines("old", dest)
  wait <- function(seconds) NULL
  short <- list(status = 200, body = "ne", headers = list(`content-length` = "3"))
  calls <- integrity_server(short, list(status = 503), list(status = 200, body = "new"))
  expect_true(.download_file("http://x/year.nc", dest, sleep = wait))
  expect_identical(readLines(dest, warn = FALSE), "new"); expect_equal(calls$n, 3L)
  integrity_server(short)
  expect_error(.download_file("http://x/year.nc", dest, sleep = wait), class = "dssat_connectivity_error")
  expect_identical(readLines(dest, warn = FALSE), "new"); expect_identical(list.files(folder), "year.nc")
  calls <- integrity_server(list(status = 404))
  expect_error(.download_file("http://x/none.nc", file.path(folder, "none.nc"), sleep = wait), class = "dssat_file_missing")
  expect_equal(calls$n, 1L)
})

test_that("a yearly file is refreshed until it covers the period", {
  folder <- integrity_dir(); dest <- file.path(folder, "2026.txt"); today <- Sys.Date()
  last_day <- function(path) as.Date(readLines(path, warn = FALSE)[1])
  cached <- function(day) { writeLines(as.character(day), dest); Sys.setFileTime(dest, Sys.time() - 3 * 86400) }
  fetch <- function(start = today - 300) .period_file("http://x/f", dest, last_day, start, today, sleep = function(s) NULL)
  local_mocked_bindings(.same_as_server = function(...) FALSE, .package = "cropmodeldata")
  cached(today - 40)
  calls <- integrity_server(list(status = 200, body = as.character(today - 5)))
  fetch(); fetch()                                       # the second run finds it checked today
  expect_equal(last_day(dest), today - 5); expect_equal(calls$n, 1L)
  cached(today - 5)
  integrity_server("offline")
  expect_message(expect_identical(fetch(), dest), "cached copy")     # recent enough to go on
  cached(today - 200)
  expect_error(fetch(), class = "dssat_connectivity_error")          # old data must not pass as current
  unlink(dest)
  integrity_server(list(status = 404))
  expect_null(fetch(today - 5))                                      # not published yet
  expect_error(fetch(), class = "dssat_file_missing")
})

test_that("a CHIRPS file is accepted and published", {
  folder <- integrity_dir(); source <- file.path(folder, "source.nc"); cache <- file.path(folder, "cache")
  dims <- list(ncdf4::ncdim_def("longitude", "degrees_east", 30:31 + .125), ncdf4::ncdim_def("latitude", "degrees_north", 1:2 + .125),
               ncdf4::ncdim_def("time", "days since 1980-1-1 0:0:0", as.numeric(as.Date("2023-01-01") - as.Date("1980-01-01")) + 0:364))
  nc <- ncdf4::nc_create(source, ncdf4::ncvar_def("precip", "mm/day", dims, -9999), force_v4 = TRUE)     # as CHIRPS publishes it
  ncdf4::ncvar_put(nc, "precip", rep(1:365, each = 4)); ncdf4::nc_close(nc)
  calls <- integrity_server(list(status = 200, file = source))
  path <- suppressMessages(.chirps_year_file(2023, "p25", cache))
  expect_equal(calls$n, 1L); expect_identical(list.files(cache, all.files = TRUE, no.. = TRUE), basename(path))
  rain <- .chirps_extract(path, data.frame(id = "A", lat = 1.1, lon = 30.1), -9999)$A
  expect_equal(rain[["2023032"]], 32); expect_length(rain, 365L)
})

test_that("a station list stays usable during an outage", {
  folder <- integrity_dir(); dest <- file.path(folder, "stations.txt"); writeLines("list", dest)
  Sys.setFileTime(dest, as.POSIXct("2000-01-01", tz = "UTC"))
  integrity_server("offline")
  ok <- function(path) TRUE; wait <- function(seconds) NULL
  expect_message(expect_identical(.refreshed_file("http://x/s", dest, ok, sleep = wait), dest), "cached copy")
  expect_error(.refreshed_file("http://x/t", file.path(folder, "other.txt"), ok, sleep = wait), class = "dssat_connectivity_error")
})

test_that("an outage in a worker process stops the run as an outage", {
  marker <- integrity_dir()
  job <- function(i) {
    file.create(file.path(marker, i))
    if (i == 1) stop(structure(class = c("dssat_connectivity_error", "error", "condition"), list(message = "offline", call = NULL)))
    Sys.sleep(.3)
    i
  }
  expect_error(.provider_map(1:40, job, 2), class = "dssat_connectivity_error")
  expect_lt(length(list.files(marker)), 10)
  expect_identical(.provider_map(3:5, function(i) i * 2, 2), list(6, 8, 10))
})

# ---------------------------------------------------------------- weather

test_that("NASA POWER is asked once per grid cell", {
  out <- integrity_dir(); calls <- 0L
  local_mocked_bindings(.power_daily = function(lat, lon, start, end) {
    calls <<- calls + 1L
    days <- seq(as.Date("2020-01-01"), as.Date("2020-12-31"), by = "day")
    weather <- data.frame(DATE = format(days, "%Y%j"), YEAR = 2020, MM = as.integer(format(days, "%m")))
    values <- c(SRAD = 15, TMAX = 20, TMIN = 10, T2M = 15, TMEAN = 15, RAIN = 1, TDEW = 8, RH2M = 60, WIND = 2)
    for (name in names(.power_parameters)) weather[[name]] <- if (name %in% names(values)) values[[name]] else 1
    weather
  }, .package = "cropmodeldata")
  grid <- integrity_points(c("A", "B", "C"), c(42.01, 42.2, 42.6), c(-93.5, -93.6, -93.5))    # A and B share a cell
  process_weather_nasapower(grid, 2020, 2020, out, "ID", "LAT", "LONG", 1, file.path(out, "err.log"))
  expect_identical(integrity_files(out, "WTH"), c("A.WTH", "B.WTH", "C.WTH")); expect_equal(calls, 2L)
})

test_that("CHIRPS v2 has no rain after 2026", {
  out <- integrity_dir(); calls <- integrity_server(list(status = 404))
  local_mocked_bindings(.published_period = function(...) as.Date(c("2026-01-01", "2027-06-01")), .package = "cropmodeldata")
  expect_error(suppressMessages(process_weather_nasapower_chirps(integrity_points("A", 1, 36), 2026, 2027, file.path(out, "w"),
    "ID", "LAT", "LONG", 1, file.path(out, "e.log"), file.path(out, "cache"))), "CHIRPS v3")
  expect_equal(calls$n, 0L)
})

test_that("ERA5-Land points in a cell share one request", {
  out <- integrity_dir(); calls <- 0L
  local_mocked_bindings(
    .cropmodeldata_ensure_cds_credentials = function(...) NULL,
    .download_era5_land_point_csv = function(...) calls <<- calls + 1L,
    .read_era5_land_hourly_csv = function(...) data.frame(),
    .aggregate_era5_land_to_daily = function(...) structure(data.frame(x = 1), missing_before = 0, missing_after = 0),
    .write_dssat_weather_file = function(output_file, ...) file.create(output_file), .package = "cropmodeldata")
  grid <- integrity_points(c("A", "B", "C"), c(42.01, 42.04, 42.16), c(-93.51, -93.54, -93.5))
  process_weather_era5_land(grid, 2020, 2020, out, "ID", "LAT", "LONG", 1, file.path(out, "err.log"))
  expect_length(integrity_files(out, "WTH"), 3L); expect_equal(calls, 2L)
})

test_that("a failed E-OBS variable stops the run", {
  out <- integrity_dir()
  local_mocked_bindings(.cropmodeldata_ensure_cds_credentials = function(...) NULL,
    .provider_retry = integrity_outage, .package = "cropmodeldata")
  expect_error(process_weather_eobs(integrity_points("A", 50, 8), 2020, 2020, out, "ID", "LAT", "LONG", 1,
                                    file.path(out, "err.log"), eobs_use_cds = TRUE), class = "dssat_connectivity_error")
  expect_length(integrity_files(out, "WTH"), 0L)
})

test_that("the daily limit of Open-Meteo stops the run without waiting", {
  out <- integrity_dir()
  calls <- integrity_server(list(status = 429, body = '{"reason":"Daily API request limit exceeded."}'))
  expect_error(process_weather_openmeteo(integrity_points(c("A", "B"), c(42, 43), -93.5), 2020, 2020, out, "ID", "LAT", "LONG",
                                         1, file.path(out, "err.log")), "Daily API request limit", class = "dssat_connectivity_error")
  expect_equal(calls$n, 1L)
})

test_that("PRISM stops asking an unreachable service", {
  out <- integrity_dir(); calls <- 0L; ids <- paste0("P", 1:8)
  local_mocked_bindings(POST = function(...) { calls <<- calls + 1L; stop("offline") }, .package = "httr")
  local_mocked_bindings(Sys.sleep = function(...) NULL, .package = "base")
  try(process_weather_prism(integrity_points(ids, seq(41, 42, length.out = 8), -93.5), 2022, 2022, out, "ID", "LAT", "LONG", 1,
                            file.path(out, "err.log")), silent = TRUE)
  expect_equal(calls, 9L)                                # three attempts for each of three points
  expect_mapequal(integrity_status(out), setNames(rep("retryable", 8), ids))
})

test_that("an unreadable PRISM grid in the cache is fetched again", {
  cache <- integrity_dir(); day <- as.Date("2022-01-01")
  grid <- terra::rast(nrows = 500, ncols = 500, xmin = -94, xmax = -93, ymin = 41, ymax = 42, crs = "EPSG:4326")
  terra::values(grid) <- seq_len(terra::ncell(grid)) / 7
  folder <- file.path(cache, "tmax", "20220101"); dir.create(folder, recursive = TRUE)
  path <- file.path(folder, "grid.tif"); good <- file.path(cache, "good.tif")
  terra::writeRaster(grid, good)
  blob <- readBin(good, "raw", file.size(good))
  writeBin(blob[seq_len(length(blob) %/% 2)], path)
  local_mocked_bindings(.download_file = function(url, dest, ...) {
    old <- setwd(cache); on.exit(setwd(old))
    utils::zip(dest, "good.tif", flags = "-q")
  }, PRISM_REQUEST_DELAY = 0, .package = "cropmodeldata")
  points <- terra::vect(cbind(-93.1, 41.1), crs = "EPSG:4326")
  suppressMessages(value <- .prism_grid_values("tmax", day, cache, points))
  expect_equal(value, terra::extract(grid, points, ID = FALSE)[1, 1], tolerance = 1e-6)
})

test_that("AgERA5 reuses a larger cached area and retries a failed variable later", {
  cache <- integrity_dir(); spec <- list(var = "2m_temperature", sel = "24_hour_maximum")
  large <- .agera5_job("TMAX", 2020, spec, c(43.2, -94.2, 40.8, -91.8), cache)
  small <- .agera5_job("TMAX", 2020, spec, c(42.2, -93.2, 41.8, -92.8), cache)
  found <- NULL
  local_mocked_bindings(.agera5_data_files = function(nc_path, zip_path, unzip_dir)
    if (file.exists(zip_path)) paste0(zip_path, "/T_C3S_", found, "_x.nc") else character(), .package = "cropmodeldata")
  file.create(large$zip_dest); Sys.setFileTime(large$zip_dest, Sys.time() - 3 * 86400)
  found <- "20201231"
  expect_match(.agera5_cached_files(small), basename(large$zip_dest), fixed = TRUE)
  found <- "20200630"                                     # ends before the year does
  expect_length(.agera5_cached_files(small), 0L)
  file.rename(large$zip_dest, small$zip_dest); found <- "20201231"
  expect_length(.agera5_cached_files(large), 0L)          # a smaller area is not enough

  skip_if_not_installed("ecmwfr")
  out <- integrity_dir()
  local_mocked_bindings(.agera5_ensure_ecmwfr_key = function(...) TRUE, .agera5_download_job = function(job)
    list(ok = FALSE, cached = FALSE, job = job, data_files = character(), message = "request failed"), .package = "cropmodeldata")
  try(process_weather_agera5(integrity_points("A", 42, -93), 2020, 2020, out, "ID", "LAT", "LONG", 1,
                             file.path(out, "err.log"), file.path(out, "cache")), silent = TRUE)
  expect_identical(integrity_status(out), c(A = "retryable")); expect_length(integrity_files(out, "WTH"), 0L)
})

test_that("CMFD skips only the point outside the grid", {
  folder <- integrity_dir(); out <- file.path(folder, "w")
  hours <- seq(as.POSIXct("2018-01-01", tz = "UTC"), as.POSIXct("2018-12-31 21:00", tz = "UTC"), by = "3 hours")
  values <- list(temp = 290 + 5 * sin(seq_along(hours) / 4 * pi), prec = .1, srad = 200, wind = 2, shum = .005, pres = 101325)
  for (token in names(values)) {
    dims <- list(ncdf4::ncdim_def("lon", "degrees_east", c(110.05, 110.15)), ncdf4::ncdim_def("lat", "degrees_north", c(35.05, 35.15)),
                 ncdf4::ncdim_def("time", "hours since 1970-01-01 00:00:00", as.numeric(hours) / 3600))
    nc <- ncdf4::nc_create(file.path(folder, paste0(token, "_CMFD_2018.nc")), ncdf4::ncvar_def(token, "1", dims, -999))
    ncdf4::ncvar_put(nc, token, rep(rep_len(values[[token]], length(hours)), each = 4)); ncdf4::nc_close(nc)
  }
  suppressMessages(process_weather_cmfd(integrity_points(c("IN", "OUT"), c(35.1, 10), c(110.1, 10)), 2018, 2018, out,
                                        "ID", "LAT", "LONG", 1, file.path(folder, "err.log"), cmfd_nc_dir = folder))
  expect_identical(integrity_files(out, "WTH"), "IN.WTH"); expect_identical(integrity_status(out), c(OUT = "no_data"))
})

# ---------------------------------------------------------------- soil

test_that("one unusable soil point does not stop the others", {
  folder <- integrity_dir(); sol <- file.path(folder, "sol"); dir.create(sol); map <- file.path(folder, "map.csv")
  layers <- function(pid, clay = 20) data.frame(ID = pid, latitude = 40, longitude = -90, depth_bottom = c(15, 30),
    depth_center = c(7.5, 22.5), sand = 40, clay = clay, silt = 40, bdod = 1.4, soc_pct = 2, cfvo = 0)
  publish <- function(...) soil_publish_profiles(rbind(...), soil_add_physics, sol, map, "Test", "Test source", "tag",
                                                 c(15, 30), c("sand", "clay"))
  said <- capture_warnings(written <- publish(layers("GOOD"), layers("GAP", c(20, NA)), layers("BAD", 170)))
  expect_match(said, "GAP: incomplete profile", all = FALSE); expect_match(said, "BAD", all = FALSE)
  expect_identical(written, "GOOD"); expect_identical(read.csv(map)$ID, "GOOD")
  expect_mapequal(integrity_status(sol), c(GAP = "no_data", BAD = "no_data"))
  suppressWarnings(expect_error(publish(layers("GAP", c(20, NA))), "no data"))
})

test_that("an unreadable remote raster is an outage, not a default soil", {
  point <- terra::vect(cbind(30, 1), crs = "EPSG:4326")
  expect_error(suppressMessages(soil_sample_remote("http://127.0.0.1:9/none.tif", point, attempts = 2, delay_seconds = 0)),
               class = "dssat_connectivity_error")
  out <- integrity_dir()
  local_mocked_bindings(soil_sample_remote = function(url, pts_vect, bands = 1L, ...) {
    if (grepl("carbon_organic", url)) integrity_outage()
    matrix(30, nrow(pts_vect), bands)
  }, .package = "cropmodeldata")
  expect_error(process_soils_isdasoil(integrity_points("A", -.5, 35), file.path(out, "m.csv"), file.path(out, "sol"), 1,
                                      "ID", "LAT", "LONG"), class = "dssat_connectivity_error")
  expect_length(integrity_files(file.path(out, "sol"), "SOL"), 0L)
})

test_that("the points of a killed worker are reported, not dropped", {
  skip_on_os(c("windows", "mac"))
  grid <- integrity_points(c("A", "B"), c(42, 43), -93.5); out <- integrity_dir()
  parent <- Sys.getpid()
  die <- function(...) if (Sys.getpid() != parent) tools::pskill(Sys.getpid(), tools::SIGKILL)
  local_mocked_bindings(.ssurgo_prefetch = function(block, ...) block, .gnatsgo_prefetch = function(block, ...) block,
    .alderman_prefetch = function(block, ...) block, robust_SDA_spatialQuery = die, gnatsgo_mukey_at_point = die,
    process_one_ssurgo_point = die, .package = "cropmodeldata")
  for (run in list(process_soils_ssurgo, process_soils_gnatsgo, process_soils_ssurgo_alderman)) {
    sol <- tempfile("sol-", out)
    try(suppressMessages(run(grid, file.path(out, "m.csv"), sol, 2, "ID", "LAT", "LONG")), silent = TRUE)
    expect_mapequal(integrity_status(sol), c(A = "retryable", B = "retryable"))
  }
})

test_that("gNATSGO points in a tile share one request", {
  calls <- 0L
  local_mocked_bindings(.gnatsgo_wcs_raster = function(xmin, xmax, ymin, ymax) {
    calls <<- calls + 1L
    r <- terra::rast(xmin = xmin, xmax = xmax, ymin = ymin, ymax = ymax, resolution = 30, crs = "EPSG:5070")
    terra::values(r) <- rep((xmin + 2356125) / 30 + seq_len(terra::ncol(r)) - 1, terra::nrow(r))     # the key is the column
    r
  }, .package = "cropmodeldata")
  keys <- vapply(.gnatsgo_mukeys(c(42, 42.05, 60), c(-93.5, -93.45, -150)), `[[`, character(1), "mukey")
  expect_equal(calls, 1L); expect_true(is.na(keys[3]))
  expect_true((as.numeric(keys[2]) - as.numeric(keys[1])) %in% 130:150)              # 4.1 km of 30 m cells
})

test_that("coordinates do not depend on PROJ's download server", {
  skip_if(toupper(Sys.getenv("PROJ_NETWORK")) %in% c("ON", "YES", "TRUE"))
  invisible(terra::rast(nrows = 1, ncols = 1))           # terra switches PROJ's network on when it loads
  expect_false(suppressWarnings(sf::sf_proj_network()))
  point <- sf::st_as_sf(data.frame(x = -93.5, y = 42), coords = c("x", "y"), crs = 4326)
  expect_equal(unname(sf::st_coordinates(sf::st_transform(point, 5070))[1, ]), c(205641.894, 2113617.410), tolerance = 1e-9)
  # A failed transformation says nothing about the soil.
  found <- .gnatsgo_mukeys(95, -93.5)[[1]]
  expect_false(found$ok); expect_match(found$error, "transformation")
})

polaris_test_tiles <- function(folder, tile, west, north, missing = character()) {
  values <- c(clay = 25, sand = 40, silt = 35, bd = 1.35, om = .3, ph = 6.4, theta_r = .06, theta_s = .46, alpha = -1.3, n = 1.5, ksat = .1)
  for (var in names(values)) for (label in .polaris_dlabel) if (!paste(var, label) %in% missing) {
    path <- file.path(folder, var, "p50", label, paste0(tile, ".tif")); dir.create(dirname(path), recursive = TRUE, showWarnings = FALSE)
    r <- terra::rast(nrows = 10, ncols = 10, xmin = west, xmax = west + 1, ymin = north - 1, ymax = north, crs = "EPSG:4326")
    terra::values(r) <- values[[var]]; terra::writeRaster(r, path)
  }
}

test_that("a POLARIS layer that cannot be read gives no profile", {
  # An unreadable water-retention layer used to be replaced by an estimate from texture.
  for (case in list(c("theta_r", "retryable"), c("clay", "no_data"))) local({
    folder <- integrity_dir(); cache <- file.path(folder, "cache"); sol <- file.path(folder, "sol")
    polaris_test_tiles(cache, "lat4142_lon-94-93", -94, 42)
    polaris_test_tiles(cache, "lat3536_lon-97-96", -97, 36, missing = paste(case[1], "5_15"))
    local_mocked_bindings(.download_file = function(...) if (case[2] == "no_data") .stop_file_missing("HTTP 404") else integrity_outage(),
                          .polaris_connections = function() 1L, .package = "cropmodeldata")
    grid <- integrity_points(c("A", "B"), c(41.35, 35.4), c(-93.4, -96.5))
    suppressWarnings(process_soils_polaris(grid, file.path(folder, "m.csv"), sol, "ID", cache_dir = cache))
    expect_identical(integrity_files(sol, "SOL"), "A.SOL"); expect_identical(integrity_status(sol), c(B = case[2]))
  })
})

test_that("a POLARIS outage stops the run after three tiles", {
  folder <- integrity_dir(); calls <- 0L; ids <- LETTERS[1:5]
  local_mocked_bindings(.polaris_read_tile = function(...) { calls <<- calls + 1L; integrity_outage() }, .package = "cropmodeldata")
  suppressWarnings(expect_error(process_soils_polaris(integrity_points(ids, 35:39 + .5, -96.5), file.path(folder, "m.csv"), folder, "ID"),
                                class = "dssat_connectivity_error"))
  expect_equal(calls, 3L); expect_mapequal(integrity_status(folder), setNames(rep("retryable", 5), ids))
})

test_that("a SoilGrids REST outage differs from a place without soil", {
  folder <- integrity_dir(); ids <- LETTERS[1:5]
  grid <- integrity_points(ids, 42, -93 - 0:4 / 10)
  run <- function(name) process_soils_soilgrids_online(grid, file.path(folder, "m.csv"), file.path(folder, name), "ID", use_rest_api = TRUE)
  local_mocked_bindings(Sys.sleep = function(...) NULL, .package = "base")
  calls <- integrity_server(list(status = 503))
  suppressWarnings(expect_error(run("down"), "connection"))
  expect_equal(calls$n, 15L); expect_mapequal(integrity_status(file.path(folder, "down")), setNames(rep("retryable", 5), ids))
  integrity_server(list(status = 200, body = '{"properties":{"layers":[]}}'))
  expect_error(run("sea"))
  expect_mapequal(integrity_status(file.path(folder, "sea")), setNames(rep("no_data", 5), ids))
})
