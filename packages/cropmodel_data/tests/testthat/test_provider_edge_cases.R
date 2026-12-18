test_that("character weather is normalized before publication without changing inputs", {
  x <- read.csv(testthat::test_path("..", "fixtures", "provider_edge_weather.csv"), colClasses = "character")
  root <- tempfile(); dir.create(root); on.exit(unlink(root, recursive = TRUE))
  weather_write_wth(x, "P", 40, -90, root, "test", "TEST")
  target <- file.path(root, "P.WTH")
  expect_true(is_wth_valid(target, required_columns = c("TMAX", "TMIN", "RAIN", "SRAD")))
  expect_identical(x$TMAX[1], "10")
  expect_equal(strsplit(trimws(readLines(target)[5]), "\\s+")[[1]][6], "-99")
  for (item in list(c("TMIN", "20"), c("RAIN", "-1"), c("SRAD", "-999"), c("TMAX", "Inf"))) {
    bad <- x; bad[1, item[1]] <- item[2]
    before <- readLines(target)
    expect_error(weather_write_wth(bad, "P", 40, -90, root, "test", "TEST"))
    expect_identical(readLines(target), before)
  }
  got <- weather_tdew_from_rh(rep(20, 5), c(-999, -99, NA, 150, 50))
  expect_true(all(is.na(got[1:4])))
  expect_equal(got[5], 9.2611066, tolerance = 1e-7)
})

test_that("DWD, CMFD and Xavier writers use normalized character weather", {
  x <- read.csv(testthat::test_path("..", "fixtures", "provider_edge_weather.csv"), colClasses = "character")
  root <- tempfile(); dir.create(root); on.exit(unlink(root, recursive = TRUE))
  for (provider in c("dwd", "cmfd", "xavier")) {
    writer <- get(paste0(".", provider, "_write_wth"))
    args <- list(df = x, pid = "P", lat = 40, lon = -90, output_dir = root)
    if (provider == "dwd") args$elev <- 100
    do.call(writer, args)
    target <- file.path(root, "P.WTH")
    expect_true(is_wth_valid(target, required_columns = c("TMAX", "TMIN", "RAIN", "SRAD")))
    expect_equal(strsplit(trimws(readLines(target)[5]), "\\s+")[[1]][6], "-99")
    expect_identical(x$TMAX[1], "10")
  }
})

test_that("soil raster matching separates properties and depth intervals", {
  root <- tempfile(); dir.create(root); on.exit(unlink(root, recursive = TRUE))
  file.create(file.path(root, c("ksat_0_5.tif", "sand_60_100.tif", "sat_0_50.tif")))
  expect_true(is.na(soil_find_raster(root, "sat", "0_5")))
  expect_true(is.na(soil_find_raster(root, "sand", "0_10")))
  path <- file.path(root, "sat_0-5cm.tif"); file.create(path)
  expect_identical(soil_find_raster(root, "sat", "0_5"), path)
  file.create(file.path(root, "sat_0_5.tif"))
  expect_error(soil_find_raster(root, "sat", "0_5"), "Ambiguous")
})

test_that("soil raster extraction preserves nodata, coverage and metadata scale", {
  root <- tempfile(); dir.create(root); on.exit(unlink(root, recursive = TRUE))
  r <- terra::rast(nrows = 1, ncols = 2, xmin = -91, xmax = -89, ymin = 39, ymax = 41, crs = "EPSG:4326")
  terra::values(r) <- c(10, NA)
  path <- file.path(root, "soil.tif")
  terra::writeRaster(r, path, datatype = "INT2S", scale = .1, offset = .5)
  pts <- terra::vect(cbind(c(-90.5, -89.5, -85), 40), crs = "EPSG:4326")
  # terra writes supplied physical values using scale/offset, then decodes them.
  expect_equal(soil_sample_raster(path, pts), c(10, NA_real_, NA_real_))
})

test_that("OpenLandMap and HiHydroSoil exclude incomplete profiles from mapping", {
  root <- tempfile(); dir.create(root); on.exit(unlink(root, recursive = TRUE))
  pts <- sf::st_as_sf(data.frame(ID = c("BAD", "GOOD"), LAT = 40, LONG = -90), coords = c("LONG", "LAT"), crs = 4326, remove = FALSE)
  for (provider in c("openlandmap", "hihydrosoil")) {
    local({
      k <- 0L
      if (provider == "openlandmap") {
        local_mocked_bindings(.olm_resolve_assets = function(...) list(), .olm_nearest = function(...) "asset",
          .olm_sample = function(...) {
            value <- c(20, 40, 40, 140, 4)[k %% 5 + 1L]; k <<- k + 1L
            c(if (k == 6L) NA_real_ else value, value)
          }, .package = "cropmodeldata")
      } else {
        local_mocked_bindings(soil_find_raster = function(root, tokens, depth) tokens[1],
          soil_sample_raster = function(path, ...) {
            k <<- k + 1L
            value <- c(pf42 = .1, pf25 = .25, thetas = .45, ksat = 24, organic = 1.724,
                       texture = 1, sand = 40, clay = 20, silt = 40)[[path]]
            c(if (k == 10L) NA_real_ else value, value)
          }, .package = "cropmodeldata")
      }
      mapping <- file.path(root, paste0(provider, ".csv")); dest <- file.path(root, provider)
      if (provider == "openlandmap") {
        expect_warning(process_soils_openlandmap(pts, mapping, dest), "incomplete profile")
      } else {
        expect_warning(process_soils_hihydrosoil(pts, root, mapping, dest), "incomplete profile")
      }
      expect_identical(read.csv(mapping)$ID, "GOOD")
      expect_false(file.exists(file.path(dest, "BAD.SOL")))
      expect_null(soil_file_issue(file.path(dest, "GOOD.SOL")))
    })
  }
})

.edge_soil_frame <- function() data.frame(ID = "P", latitude = 40, longitude = -90,
  depth_bottom = c(15, 30), depth_center = c(7.5, 22.5), sand = 40, clay = 20, silt = 40,
  bdod = 1.4, soc_pct = 2, cfvo = 0, SLLL = .15, SDUL = .30, SSAT = .5)

test_that("common soil writer validates character fields and depths before replacing", {
  root <- tempfile(); dir.create(root); on.exit(unlink(root, recursive = TRUE))
  x <- .edge_soil_frame(); x[] <- lapply(x, as.character)
  format_dssat_sol_file(x, root)
  target <- file.path(root, "P.SOL")
  expect_null(soil_file_issue(target))
  before <- readLines(target)
  for (depths in list(c(15, 15), c(0, 30), c(15.5, 30), c(15, Inf))) {
    bad <- .edge_soil_frame(); bad$depth_bottom <- depths
    expect_error(format_dssat_sol_file(bad, root), "depth")
    expect_identical(readLines(target), before)
  }
  # Individually valid fractions may become equal when rounded to DSSAT columns.
  bad <- .edge_soil_frame(); bad$SDUL <- .1501
  expect_error(format_dssat_sol_file(bad, root), "hydraulic")
  expect_identical(readLines(target), before)
})

test_that("NASA missing normalization accepts character-valued provider fields", {
  root <- tempfile(); dir.create(root); on.exit(unlink(root, recursive = TRUE))
  x <- data.frame(DATE = c("2020001", "2020002"), TMAX = c("10", "11"), TDEW = c("-999", "Inf"))
  got <- .normalize_weather_missing_values(x, "P", "P.WTH", root, "NASA_POWER")
  expect_equal(got$TMAX, c(10, 11)); expect_equal(got$TDEW, c(-99, -99))
})

test_that("provider sentinels stay missing through unit conversions", {
  for (item in list(c("temp", "K"), c("rain", "m"), c("srad", "W/m2"), c("rh", "fraction"), c("wind", "km/h")))
    expect_true(all(is.na(weather_convert_units(c(-99, -999, -9999, Inf), item[2], item[1], wind_height_m = 2))))
})

test_that("NetCDF extraction preserves point/day association", {
  root <- tempfile(); dir.create(root); on.exit(unlink(root, recursive = TRUE))
  r <- terra::rast(nrows = 2, ncols = 2, nlyrs = 2, xmin = -90.5, xmax = -88.5, ymin = 39.5, ymax = 41.5, crs = "EPSG:4326")
  terra::values(r) <- cbind(c(20, 20, 10, 10), c(21, 21, 11, 11))
  terra::time(r) <- as.Date(c("2020-01-01", "2020-01-02"))
  path <- file.path(root, "tmax.nc")
  terra::writeCDF(r, path, varname = "tmax", unit = "degC")
  pts <- terra::vect(cbind(-90, c(40, 41)), crs = "EPSG:4326")
  got <- weather_extract_netcdf_series(path, c("A", "B"), pts, 2020, 2020, "temp")
  expect_equal(got$A, c("2020001" = 10, "2020002" = 11))
  expect_equal(got$B, c("2020001" = 20, "2020002" = 21))
  xavier <- .xavier_extract(path, "TMAX", c("A", "B"), pts, 2020, 2020)
  expect_equal(xavier, got)
})

test_that("CMFD requires eight finite three-hourly observations for each daily reduction", {
  root <- tempfile(); dir.create(root); on.exit(unlink(root, recursive = TRUE))
  pts <- terra::vect(cbind(-90, c(40, 41)), crs = "EPSG:4326")
  for (token in c("temp", "prec", "srad")) {
    value <- c(temp = 293.15, prec = 1, srad = 100)[[token]]
    column <- c(temp = "TMAX", prec = "RAIN", srad = "SRAD")[[token]]
    expected <- c(temp = 20, prec = 24, srad = 8.64)[[token]]
    r <- terra::rast(nrows = 2, ncols = 2, nlyrs = 15, xmin = -90.5, xmax = -88.5, ymin = 39.5, ymax = 41.5, crs = "EPSG:4326")
    vals <- matrix(value, nrow = 4, ncol = 15); vals[1, 1] <- -999
    terra::values(r) <- vals
    terra::time(r) <- seq(as.POSIXct("2020-01-01", tz = "UTC"), by = "3 hours", length.out = 15)
    path <- file.path(root, paste0(token, ".nc"))
    terra::writeCDF(r, path, varname = token)
    got <- .cmfd_extract_daily(path, token, c("A", "B"), pts)
    expect_equal(got$A[[column]][1], expected, tolerance = 1e-5)
    expect_true(is.na(got$A[[column]][2]))
    expect_true(all(is.na(got$B[[column]])))
    expect_error(.cmfd_extract_daily(c(path, path), token, c("A", "B"), pts), "Duplicate")
  }
})

test_that("SLGA supports the same bd and soc filename aliases and explicit units as Python", {
  root <- tempfile(); dir.create(root); on.exit(unlink(root, recursive = TRUE))
  for (prop in c("sand", "clay", "silt", "bd", "soc")) {
    r <- terra::rast(nrows = 1, ncols = 1, xmin = -91, xmax = -89, ymin = 39, ymax = 41, crs = "EPSG:4326")
    terra::values(r) <- c(sand = 40, clay = 20, silt = 40, bd = 130, soc = 12)[[prop]]
    terra::writeRaster(r, file.path(root, paste0(prop, "_one.tif")))
  }
  pts <- sf::st_as_sf(data.frame(ID = "P", LAT = 40, LONG = -90), coords = c("LONG", "LAT"), crs = 4326, remove = FALSE)
  dest <- file.path(root, "sol")
  process_soils_slga(pts, root, file.path(root, "map.csv"), dest,
    depth_specs = data.frame(token = "one", bottom = 30, center = 15),
    soc_units = "g/kg", bulk_density_units = "cg/cm3")
  expect_null(soil_file_issue(file.path(dest, "P.SOL")))
})
