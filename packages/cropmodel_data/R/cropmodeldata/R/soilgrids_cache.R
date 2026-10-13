#' Download a resumable SoilGrids raster cache
#'
#' The acquisition helper uses the existing Python bridge so R and Python share
#' one manifest, locking and validation implementation. Native terra extraction
#' remains independent of Python after acquisition.
#' @param cache_dir Destination outside the source checkout.
#' @param bbox WGS84 west,south,east,north bounds; NULL selects the world.
#' @param properties Property names; NULL selects all six DSSAT properties.
#' @param depths Depth labels; NULL selects all six standard depths.
#' @param source_root ISRIC WebDAV data root, pinned per cache directory.
#' @param attempts HTTP attempts per file.
#' @param retry_delay Initial backoff in seconds.
#' @param max_tiles Maximum new tile attempts, NULL for unlimited.
#' @param dry_run Fetch indexes and inventory only.
#' @param max_failures Stop after this many consecutive failed tiles.
#' @return List of selected, downloaded, reused, deferred and failed counts/items.
#' @export
download_soilgrids_cache <- function(cache_dir, bbox = NULL, properties = NULL,
                                    depths = NULL,
                                    source_root = "https://files.isric.org/soilgrids/latest/data/",
                                    attempts = 3L, retry_delay = 5,
                                    max_tiles = NULL, dry_run = FALSE, max_failures = 5L) {
  .data_request("download_soilgrids_cache", list(
    cache_dir = cache_dir, bbox = bbox, properties = properties, depths = depths,
    source_root = source_root, attempts = attempts, retry_delay = retry_delay,
    max_tiles = max_tiles, dry_run = dry_run, max_failures = max_failures))
}

#' Prepare a shared SoilGrids cache before gridded extraction
#' @export
prepare_soilgrids_cache <- function(gridfile, cache_dir, download = FALSE,
                                   scope = "region", bbox = NULL, buffer_degrees = 0.02) {
  if (!nzchar(cache_dir)) return(invisible(NULL))
  if (!scope %in% c("region", "world")) stop("soilgrids_cache_scope must be region or world")
  if (length(buffer_degrees) != 1L || !is.finite(buffer_degrees) || buffer_degrees < 0)
    stop("soilgrids_cache_buffer_degrees must be finite and nonnegative")
  if (!isTRUE(download)) return(invisible(NULL))
  bounds <- if (scope == "world") NULL else if (length(bbox)) as.numeric(unlist(bbox)) else {
    b <- as.numeric(sf::st_bbox(sf::st_transform(gridfile, 4326)))
    pad <- max(buffer_degrees, 1e-6)
    c(max(-180,b[1]-pad),max(-90,b[2]-pad),min(180,b[3]+pad),min(90,b[4]+pad))
  }
  message(sprintf("[SoilGrids cache] preparing %s: %s; bbox=%s", scope, cache_dir,
                  if (is.null(bounds)) "world" else paste(bounds, collapse=",")))
  result <- download_soilgrids_cache(cache_dir, bbox = bounds)
  if (length(result$failed) || result$deferred > 0 || isTRUE(result$aborted))
    stop("SoilGrids cache acquisition incomplete; rerun to resume. See ", file.path(cache_dir,"last_run.json"))
  message(sprintf("[SoilGrids cache] ready: %d downloaded, %d reused", result$downloaded, result$reused))
  invisible(result)
}
