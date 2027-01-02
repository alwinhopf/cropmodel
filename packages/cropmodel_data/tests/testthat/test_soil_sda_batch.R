# Batched Soil Data Access lookups must equal the per-point path and never hide a
# failure. Python twin: tests/test_soil_sda_batch.py
library(testthat)

# Longitude -> map unit: 101 deep, 102 bedrock at 95 cm, 103 water, 104 dominant
# component without horizons, 105 no sand data. Longitude -60 is offshore.
sda_units <- c("-90" = "101", "-91" = "102", "-92" = "103", "-93" = "104", "-94" = "105")
sda_bedrock <- c("101" = NA, "102" = "95", "103" = NA, "104" = "60", "105" = NA)
sda_components <- data.frame(mukey = c("101", "101", "102", "104", "104", "105"),
                             cokey = c("11", "12", "21", "41", "42", "51"), comppct_r = c(80, 20, 90, 70, 30, 90))
sda_horizons <- data.frame(cokey = c("11", "11", "12", "21", "21", "42", "51"), hzdept_r = c(0, 30, 0, 0, 40, 0, 0),
                           hzdepb_r = c(30, 200, 200, 40, 95, 60, 200), claytotal_r = c(22, 28, 15, 18, 30, 12, 20),
                           sandtotal_r = c(30, 25, 50, 40, 20, 60, NA), om_r = 1.5, dbthirdbar_r = 1.4,
                           wfifteenbar_r = 14, wthirdbar_r = 29, wtenthbar_r = 33, wsatiated_r = 45)
sda_unit_at <- function(lon) unname(sda_units[as.character(round(as.numeric(lon)))])

sda_answer <- function(sql) {
  keys <- gsub("'", "", regmatches(sql, gregexpr("'[0-9]+'", sql))[[1]])
  if (grepl("AS pid", sql)) {
    pid <- regmatches(sql, gregexpr("[0-9]+(?= AS pid)", sql, perl = TRUE))[[1]]
    lon <- regmatches(sql, gregexpr("(?<=POINT\\()\\S+", sql, perl = TRUE))[[1]]
    hit <- data.frame(pid = as.integer(pid), mukey = sda_unit_at(lon))
    hit <- hit[!is.na(hit$mukey), ]
    return(if (nrow(hit)) hit)
  }
  if (grepl("muaggatt", sql)) return(data.frame(mukey = keys, brockdepmin = unname(sda_bedrock[keys])))
  if (grepl("muname", sql)) return(data.frame(mukey = keys, muname = ifelse(keys == "103", "Water", "Loam")))
  components <- sda_components[sda_components$mukey %in% keys, ]
  if (grepl("component.compname", sql)) {
    if (!nrow(components)) return(NULL)
    return(data.frame(compname = paste0("C", components$cokey), components[, c("cokey", "mukey", "comppct_r")],
                      hydgrp = "B", slope_r = 2, drainage = "Well drained", albedodry_r = 0.2))
  }
  if (grepl("chfrags", sql)) {
    hz <- sda_horizons[sda_horizons$cokey %in% keys, ]
    if (!nrow(hz)) return(NULL)
    return(cbind(hz, dbovendry_r = 1.45, dbtenthbar_r = NA_real_, dbfifteenbar_r = NA_real_, partdensity = 2.65,
                 ksat_r = 9, silttotal_r = 100 - hz$claytotal_r - hz$sandtotal_r, hzname = "H", fragvol_r = NA_real_))
  }
  if (grepl("chorizon", sql)) {
    hz <- merge(components, sda_horizons, by = "cokey")
    return(if (nrow(hz)) hz)
  }
  if (grepl("legend", sql)) return(data.frame(mukey = keys)) # source filter of the per-point Alderman fallback
  stop("unexpected query: ", sql)
}

sda_grid <- function(lons) {
  sf::st_as_sf(data.frame(ID = paste0("P", seq_along(lons) - 1L), LAT = 40, LONG = lons),
               coords = c("LONG", "LAT"), remove = FALSE, crs = 4326)
}

# Run a provider on the fake SDA: list(profiles, reasons, queries). `wrap` may
# decorate the provider, for example with the spatial fallback.
sda_run <- function(provider, points, folder, fail = function(sql) FALSE, cores = 1L, wrap = identity) {
  queries <- character(0)
  answer <- function(sql) {
    queries <<- c(queries, sql)
    if (fail(sql)) stop("HTTP 503 (test)")
    sda_answer(sql)
  }
  as_list <- function(expr) tryCatch(list(ok = TRUE, data = expr, error = NA_character_),
                                     error = function(e) list(ok = FALSE, data = NULL, error = conditionMessage(e)))
  spatial <- function(point_sf, what, ...) {
    queries <<- c(queries, "spatial")
    unit <- sda_unit_at(sf::st_coordinates(point_sf)[1, 1])
    if (!is.na(unit)) data.frame(mukey = unit, muname = if (unit == "103") "Water" else "Loam")
  }
  local_mocked_bindings(
    robust_SDA_query = function(query, ...) as_list(answer(query)),
    robust_SDA_spatialQuery = function(point_sf, what, ...) as_list(spatial(point_sf, what)),
    robust_SDA_query_alderman = function(query, ...) answer(query),
    robust_SDA_spatialQuery_alderman = spatial,
    .gnatsgo_mukeys = function(lats, lons, ...) lapply(lons, function(lon)
      list(ok = TRUE, mukey = sda_unit_at(lon), error = NA_character_)),
    .package = "cropmodeldata")
  dir.create(folder, recursive = TRUE, showWarnings = FALSE)
  provider_function <- wrap(get(paste0("process_soils_", provider), asNamespace("cropmodeldata")))
  # A run without any profile may stop; the failure log below says why.
  invisible(capture.output(suppressMessages(suppressWarnings(try(provider_function(
    points, file.path(folder, "map.csv"), file.path(folder, "sol"), cores, "ID", "LAT", "LONG",
    function(x) paste0("(", paste0("'", unique(x), "'", collapse = ","), ")")), silent = TRUE)))))
  files <- list.files(file.path(folder, "sol"), "\\.SOL$", full.names = TRUE)
  log <- file.path(folder, "map_download_failures.csv")
  reasons <- if (file.exists(log)) utils::read.csv(log) else data.frame(ID = character(0), reason = character(0))
  list(profiles = stats::setNames(lapply(files, readLines), tools::file_path_sans_ext(basename(files))),
       reasons = reasons$reason[order(reasons$ID)], queries = queries)
}

# The plain per-point path: a run with a single point is never batched.
sda_one_by_one <- function(provider, points, folder) {
  runs <- lapply(seq_len(nrow(points)), function(i) sda_run(provider, points[i, ], file.path(folder, paste0("single", i))))
  pick <- function(field) do.call(c, lapply(runs, `[[`, field))
  list(profiles = pick("profiles"), reasons = pick("reasons"), queries = pick("queries"))
}

sda_folder <- function() {
  folder <- tempfile("sda")
  dir.create(folder)
  folder
}

for (provider in c("ssurgo", "gnatsgo", "ssurgo_alderman")) {
  test_that(paste(provider, "batches equal single-point runs, also when batches fail"), {
    folder <- sda_folder()
    points <- sda_grid(c(-90, -91, -92, -93, -60, -90, -91))
    expected <- sda_one_by_one(provider, points, folder)
    expect_false(any(grepl("AS pid", expected$queries)))
    expect_setequal(names(expected$profiles), c("P0", "P1", "P3", "P5", "P6"))

    batched <- sda_run(provider, points, file.path(folder, "batched"))
    expect_identical(batched[c("profiles", "reasons")], expected[c("profiles", "reasons")])
    expect_lte(length(batched$queries), 5L) # a handful per block, not per point

    fallback <- sda_run(provider, points, file.path(folder, "fallback"),
                        fail = function(sql) grepl("UNION ALL|'[0-9]+','", sql))
    expect_identical(fallback[c("profiles", "reasons")], expected[c("profiles", "reasons")])
  })
}

for (provider in c("ssurgo", "gnatsgo")) {
  test_that(paste(provider, "bedrock query failure is retryable, not a 200 cm profile"), {
    for (lons in list(-91, c(-91, -91, -90))) {
      folder <- sda_folder()
      failed <- sda_run(provider, sda_grid(lons), folder, fail = function(sql) grepl("muaggatt", sql))
      expect_length(failed$profiles, 0L)
      expect_length(failed$reasons, length(lons))
      expect_true(all(startsWith(failed$reasons, "network: SDA bedrock query failed")))
      again <- sda_run(provider, sda_grid(lons), folder)
      last_layer <- tail(Filter(nzchar, trimws(again$profiles$P0)), 1)
      expect_identical(strsplit(last_layer, " +")[[1]][1], "95")
    }
  })
}

sda_outcome <- function(folder, point = "P0") provider_outcomes(file.path(folder, "sol"))[[point]]$status

for (provider in c("ssurgo", "gnatsgo")) {
  test_that(paste(provider, "logs a point with missing sand and carries on"), {
    for (cores in 1:2) { # two cores fork on Linux, where one error also lost the other points of its worker
      folder <- sda_folder()
      result <- sda_run(provider, sda_grid(c(-90, -94, -91, -90, -91)), folder, cores = cores)
      expect_setequal(names(result$profiles), c("P0", "P2", "P3", "P4"))
      expect_length(result$reasons, 1L)
      expect_match(result$reasons, "^invalid_data: worker failed \\(.*sand_pct")
      expect_setequal(unique(utils::read.csv(file.path(folder, "map.csv"))$ID), c("P0", "P2", "P3", "P4"))
      expect_identical(sda_outcome(folder, "P1"), "no_data")
    }
  })

  test_that(paste(provider, "logs an unexpected error as retryable"), {
    writer <- if (provider == "ssurgo") "format_dssat_soil_single" else "format_dssat_soil_gnatsgo"
    write <- get(writer, asNamespace("cropmodeldata"))
    full_disk <- function(profile_data, output_dir) {
      if (profile_data$ID[1] == "P1") stop("disk full")
      write(profile_data, output_dir)
    }
    do.call(local_mocked_bindings, c(stats::setNames(list(full_disk), writer), .package = "cropmodeldata"))
    folder <- sda_folder()
    result <- sda_run(provider, sda_grid(c(-90, -90, -91)), folder)
    expect_setequal(names(result$profiles), c("P0", "P2"))
    expect_identical(result$reasons, "worker_error: worker failed (disk full)")
    expect_identical(sda_outcome(folder, "P1"), "retryable")
  })

  test_that(paste(provider, "point is not moved by the spatial fallback during an outage"), {
    fallback <- function(processor) spatial_fallback_provider(
      processor, list(enabled = TRUE, mode = "nearest_valid", max_distance_m = 100, search_step_m = 50))
    for (query in c("muaggatt", "chorizon")) {
      attempts <- 0L
      outage <- function(sql) {
        attempts <<- attempts + grepl(query, sql)
        grepl(query, sql) && attempts <= 1L # the mocked query function does not retry
      }
      folder <- sda_folder()
      result <- sda_run(provider, sda_grid(-91), folder, fail = outage, wrap = fallback)
      expect_length(result$profiles, 0L)
      expect_identical(sda_outcome(folder), "retryable")
    }
  })
}

test_that("Alderman fallback writes no profile when the bedrock query fails", {
  failed <- sda_run("ssurgo_alderman", sda_grid(c(-93, -90)), sda_folder(), fail = function(sql) grepl("muaggatt", sql))
  expect_identical(names(failed$profiles), "P1")
})

test_that("a batch that failed or may be truncated is not used; an empty one is", {
  frame <- data.frame(mukey = c("1", "2"))
  rows <- function(keys, query) cropmodeldata:::.sda_rows_by_key(keys, "%s", "mukey", query)
  answer <- function(data) function(sql) list(ok = TRUE, data = data, error = NA_character_)
  expect_setequal(names(rows(c("1", "2"), answer(frame))), c("1", "2"))
  expect_length(rows("7", function(sql) list(ok = FALSE, data = NULL, error = "test")), 0L)
  empty <- rows("6", answer(NULL))
  expect_identical(nrow(cropmodeldata:::.sda_rows_for(empty, "6")), 0L)
  expect_null(cropmodeldata:::.sda_rows_for(empty, c("6", "7")))
  local_mocked_bindings(.sda_row_limit = 2L, .package = "cropmodeldata")
  expect_length(rows(c("1", "2"), answer(frame)), 0L)
})

test_that("batches run on socket workers, as on Windows", {
  cl <- parallel::makePSOCKcluster(2L)
  on.exit(parallel::stopCluster(cl))
  parallel::clusterCall(cl, .libPaths, .libPaths())
  query <- function(sql) list(ok = TRUE, data = data.frame(mukey = sub(".*'([0-9]+)'.*", "\\1", sql)), error = NA_character_)
  local_mocked_bindings(.sda_keys_per_query = 1L, .package = "cropmodeldata")
  found <- cropmodeldata:::.sda_rows_by_key(c("1", "2", "3"), "%s", "mukey", query, cl)
  expect_identical(vapply(found, function(x) x$mukey, character(1)), c("1" = "1", "2" = "2", "3" = "3"))
})

test_that("Alderman mapping has one row per point across chunks and resumes", {
  local_mocked_bindings(.sda_points_per_block = 2L, .package = "cropmodeldata")
  folder <- sda_folder()
  mapping <- function() as.data.frame(readr::read_csv(file.path(folder, "map.csv"), show_col_types = FALSE,
                                                      col_types = readr::cols(.default = readr::col_character())))
  points <- sda_grid(c(-90, -91, -60, -93, -90, -91, -90))
  sda_run("ssurgo_alderman", points[1:3, ], folder)
  expect_identical(mapping()$ID, c("P0", "P1", "P2"))
  sda_run("ssurgo_alderman", points, folder) # the new points span several chunks
  good <- mapping()
  expect_identical(good$ID, paste0("P", 0:6))
  expect_identical(good$SOIL_ID, good$ID)
  expect_identical(good$mukey, c("101", "102", NA, "104", "101", "102", "101"))
  # Earlier Python versions wrote the whole grid once per chunk, filled only for that chunk.
  blank <- good
  blank[c("mukey", "cokey", "compname", "comppct_r")] <- NA
  readr::write_csv(rbind(blank[1:3, ], good[4:7, ], good[1:3, ], blank[4:7, ]), file.path(folder, "map.csv"))
  sda_run("ssurgo_alderman", points[-3, ], folder) # nothing left to do
  good <- good[-3, ]
  rownames(good) <- NULL
  expect_equal(mapping(), good)
  expect_length(list.files(folder, "^\\.soil-map-", all.files = TRUE), 0L)
})
