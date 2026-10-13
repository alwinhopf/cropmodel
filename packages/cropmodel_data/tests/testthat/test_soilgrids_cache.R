test_that("R cache downloader exposes the shared acquisition contract", {
  captured <- NULL
  local_mocked_bindings(.data_request = function(name, args) {
    captured <<- list(name = name, args = args)
    list(selected = 1, downloaded = 0, reused = 1)
  }, .package = "cropmodeldata")
  result <- download_soilgrids_cache("cache", bbox = c(-91,31,-89,33),
    properties = "clay", depths = "0-5cm", dry_run = TRUE)
  expect_equal(result$reused, 1)
  expect_equal(captured$name, "download_soilgrids_cache")
  expect_equal(captured$args$bbox, c(-91,31,-89,33))
  expect_true(captured$args$dry_run)
})

test_that("grid cache preparation uses actual bounds and preserves failures", {
  calls <- list()
  local_mocked_bindings(download_soilgrids_cache = function(cache_dir, bbox) {
    calls[[length(calls)+1L]] <<- list(cache_dir=cache_dir,bbox=bbox)
    list(downloaded=0,reused=36,failed=list(),deferred=0)
  }, .package="cropmodeldata")
  points <- sf::st_as_sf(data.frame(ID="A",lon=-90,lat=32),coords=c("lon","lat"),crs=4326)
  prepare_soilgrids_cache(points,"cache",download=TRUE)
  expect_equal(calls[[1]]$bbox,c(-90.02,31.98,-89.98,32.02))
  prepare_soilgrids_cache(points,"cache",download=TRUE,scope="world")
  expect_null(calls[[2]]$bbox)
  prepare_soilgrids_cache(points,"cache",download=TRUE,bbox=c(-91,31,-89,33))
  expect_equal(calls[[3]]$bbox,c(-91,31,-89,33))
  prepare_soilgrids_cache(points,"cache",download=FALSE)
  prepare_soilgrids_cache(points,"",download=TRUE)
  expect_length(calls,3)
  local_mocked_bindings(download_soilgrids_cache=function(...) list(failed=list("503"),deferred=0),
                        .package="cropmodeldata")
  expect_error(prepare_soilgrids_cache(points,"cache",download=TRUE),"incomplete")
})

test_that("native R SoilGrids reads local rasters and fails on missing layers", {
  root <- tempfile(); dir.create(root)
  on.exit(unlink(root, recursive = TRUE), add = TRUE)
  depths <- c("0-5cm", "5-15cm", "15-30cm", "30-60cm", "60-100cm", "100-200cm")
  r <- terra::rast(nrows = 2, ncols = 2, xmin = -91, xmax = -89,
                   ymin = 31, ymax = 33, crs = "EPSG:4326")
  terra::values(r) <- 100
  for (prop in c("clay", "sand", "silt", "soc", "bdod", "cfvo")) {
    dir.create(file.path(root, prop))
    tile <- file.path(root, prop, "tile.tif")
    terra::writeRaster(r, tile, datatype = "INT2S", NAflag = -32768)
    for (depth in depths) {
      terra::vrt(tile, filename = file.path(root, prop, paste0(prop, "_", depth, "_mean.vrt")))
    }
  }
  points <- sf::st_as_sf(data.frame(ID = "A", lon = -90, lat = 32),
                         coords = c("lon", "lat"), crs = 4326)
  result <- fetch_soilgrids_vrt(points, "ID", cache_dir = root)
  expect_equal(nrow(result), 36)
  expect_true(all(result$value == 100))
  # Even optional local layers must fail explicitly instead of silently falling
  # back to the network or publishing incomplete offline profiles.
  unlink(file.path(root, "cfvo", "cfvo_0-5cm_mean.vrt"))
  expect_error(fetch_soilgrids_vrt(points, "ID", cache_dir = root), "Offline SoilGrids layer missing")
  expect_error(process_soils_soilgrids_online(points, file.path(root,"map.csv"),
    file.path(root,"sol"), "ID", use_rest_api=TRUE, cache_dir=root), "cannot be combined")
})
