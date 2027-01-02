# File: soil_sda_batch.R
# R twin of python/cropmodel_data/soil_sda_batch.py
#
# Batched USDA Soil Data Access (SDA) lookups for the SSURGO-family providers.
#
# Prefetch only. A batch that fails, looks malformed or may have been cut off at
# SDA's row limit is left out of the result, and the provider then runs its own
# per-point query, which owns the retries and the failure reasons. An empty answer
# is kept apart from a missing one: a key that SDA answered with no rows IS in the
# result, with no rows; a point outside coverage has character(0), not NULL.

.sda_points_per_block <- 1000L  # points prefetched before their .SOL files are written
.sda_points_per_query <- 100L
.sda_keys_per_query <- 500L     # about 13 horizon rows per map unit, far below the limit
.sda_max_connections <- 4L
.sda_row_limit <- 100000L       # SDA returns at most this many rows per query

# SELECT of the map unit keys at a point. SDA's intersection function searches the
# SSURGO polygons only. The national STATSGO2 map is a table of its own, which also
# holds the state-clipped copies.
.sda_point_mukey_sql <- function(wkt, ssurgo = TRUE, statsgo = FALSE) {
  paste(c(
    if (ssurgo) sprintf("SELECT mukey FROM SDA_Get_Mukey_from_intersection_with_WktWgs84('%s')", wkt),
    if (statsgo) sprintf(paste0("SELECT mukey FROM gsmmupolygon WHERE mupolygongeo.STIntersects(",
      "geometry::STGeomFromText('%s', 4326)) = 1 AND clipareasymbol = 'US'"), wkt)
  ), collapse = " UNION ")
}

.sda_bedrock_sql <- "SELECT mukey, brockdepmin FROM muaggatt WHERE mukey IN %s"
.sda_horizon_sql <- paste(
  "SELECT component.mukey, component.cokey, component.comppct_r,",
  "chorizon.hzdept_r, chorizon.hzdepb_r, chorizon.claytotal_r,",
  "chorizon.sandtotal_r, chorizon.om_r, chorizon.dbthirdbar_r,",
  "chorizon.wfifteenbar_r, chorizon.wthirdbar_r, chorizon.wtenthbar_r, chorizon.wsatiated_r",
  "FROM component INNER JOIN chorizon ON component.cokey = chorizon.cokey",
  "WHERE component.mukey IN %s")
.sda_mapunit_name_sql <- "SELECT mukey, muname FROM mapunit WHERE mukey IN %s"

.sda_sql_in <- function(keys) {
  paste0("(", paste0("'", gsub("'", "''", as.character(keys)), "'", collapse = ","), ")")
}

.sda_blocks <- function(x, size) unname(split(x, (seq_along(x) - 1L) %/% size))

# One data.frame per query, or NULL where the batch cannot be trusted. `cl` is the
# provider's own worker setting: a cluster, a fork count or NULL (sequential).
.sda_run <- function(queries, query, columns, cl = NULL) {
  one <- function(sql) {
    result <- query(sql)
    if (!isTRUE(result$ok)) return(NULL)
    frame <- result$data
    if (is.null(frame) || !is.data.frame(frame) || nrow(frame) == 0) {
      return(as.data.frame(stats::setNames(rep(list(character(0)), length(columns)), columns)))
    }
    if (!all(columns %in% names(frame)) || nrow(frame) >= .sda_row_limit) return(NULL)
    as.data.frame(frame)
  }
  n <- min(.sda_max_connections, length(queries))
  frames <- if (inherits(cl, "cluster") && n > 1L) {
    parallel::parLapply(cl[seq_len(min(n, length(cl)))], queries, one)
  } else if (is.numeric(cl) && min(n, cl) > 1L) {
    parallel::mclapply(queries, one, mc.cores = min(n, cl))
  } else {
    lapply(queries, one)
  }
  lapply(frames, function(frame) if (is.data.frame(frame)) frame)
}

# List with the SSURGO mukeys of each point: NULL where the batch failed.
.sda_point_mukeys <- function(lat, lon, query, cl = NULL) {
  found <- vector("list", length(lat))
  batches <- .sda_blocks(seq_along(lat), .sda_points_per_query)
  queries <- lapply(batches, function(i) paste(sprintf(
    "SELECT %d AS pid, mukey FROM SDA_Get_Mukey_from_intersection_with_WktWgs84('POINT(%.15g %.15g)')",
    i, as.numeric(lon[i]), as.numeric(lat[i])), collapse = " UNION ALL "))
  frames <- .sda_run(queries, query, c("pid", "mukey"), cl)
  for (b in seq_along(batches)) {
    frame <- frames[[b]]
    if (is.null(frame)) next
    pid <- as.integer(frame$pid)
    for (i in batches[[b]]) {
      keys <- as.character(frame$mukey[pid == i])
      found[[i]] <- unique(keys[!is.na(keys)])
    }
  }
  found
}

# Named list with the rows of `sql` (a template with one %s IN list) for each key.
# Keys whose batch failed are absent.
.sda_rows_by_key <- function(keys, sql, key_column, query, cl = NULL) {
  keys <- sort(unique(as.character(keys)))
  batches <- .sda_blocks(keys, .sda_keys_per_query)
  frames <- .sda_run(lapply(batches, function(k) sprintf(sql, .sda_sql_in(k))), query, key_column, cl)
  found <- list()
  for (b in seq_along(batches)) {
    frame <- frames[[b]]
    if (is.null(frame)) next
    rows <- split(seq_len(nrow(frame)), as.character(frame[[key_column]]))
    found[batches[[b]]] <- lapply(batches[[b]], function(key) {
      out <- frame[rows[[key]], , drop = FALSE]
      rownames(out) <- NULL
      out
    })
  }
  found
}

# Prefetched rows for `keys`, or NULL unless every key was answered.
.sda_rows_for <- function(table, keys) {
  keys <- as.character(keys)
  if (length(keys) == 0 || !all(keys %in% names(table))) return(NULL)
  if (length(keys) == 1L) table[[keys]] else do.call(rbind, unname(table[keys]))
}

# Bedrock depth, horizons and (where there are no horizons) names by mukey.
.sda_mapunit_tables <- function(mukeys, query, cl = NULL) {
  horizons <- .sda_rows_by_key(mukeys, .sda_horizon_sql, "mukey", query, cl)
  bare <- names(horizons)[vapply(horizons, nrow, integer(1)) == 0L]
  list(bedrock = .sda_rows_by_key(mukeys, .sda_bedrock_sql, "mukey", query, cl),
       horizons = horizons,
       names = .sda_rows_by_key(bare, .sda_mapunit_name_sql, "mukey", query, cl))
}

# The part of the block prefetch that one point needs. It travels with the point as
# attr(row, "prefetched"), so that socket workers receive it too.
.sda_point_answers <- function(mukeys, tables) {
  c(list(mukeys = mukeys), lapply(tables, .sda_rows_for, keys = mukeys))
}

# list(ok, data, error) for the map units of one point: prefetched or queried.
.sda_mapunit_rows <- function(rows, sql, sql_in) {
  if (!is.null(rows)) return(list(ok = TRUE, data = rows, error = NA_character_))
  robust_SDA_query(sprintf(sql, sql_in))
}

# Names for failure reports, where the point lookup did not return them.
.sda_mapunit_label <- function(rows, sql_in) {
  result <- .sda_mapunit_rows(rows, .sda_mapunit_name_sql, sql_in)
  names <- if (isTRUE(result$ok)) as.character(as.data.frame(result$data)$muname) else character(0)
  names <- unique(names[!is.na(names) & nzchar(names)])
  if (length(names)) paste(names, collapse = "; ") else NA_character_
}
