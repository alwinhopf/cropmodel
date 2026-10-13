\name{download_soilgrids_cache}
\alias{download_soilgrids_cache}
\title{Download a Resumable SoilGrids Raster Cache}
\usage{
download_soilgrids_cache(cache_dir, bbox = NULL, properties = NULL,
  depths = NULL,
  source_root = "https://files.isric.org/soilgrids/latest/data/",
  attempts = 3L, retry_delay = 5, max_tiles = NULL, dry_run = FALSE,
  max_failures = 5L)
}
\arguments{
\item{cache_dir}{Destination directory outside source repositories.}
\item{bbox}{WGS84 west, south, east, north; NULL selects the world.}
\item{properties}{Property names; NULL selects the six DSSAT properties.}
\item{depths}{Depth labels; NULL selects all six standard depths.}
\item{source_root}{HTTP(S) VRT root, pinned per cache.}
\item{attempts}{Maximum HTTP attempts per file.}
\item{retry_delay}{Initial exponential backoff in seconds.}
\item{max_tiles}{Maximum new tile attempts; NULL means unlimited.}
\item{dry_run}{Fetch indexes and inventory tiles without downloading rasters.}
\item{max_failures}{Stop after this many consecutive failed tiles.}
}
\description{Downloads and validates native mean tiles, reusing completed files.
Uses the package's Python bridge for shared locking, manifests and validation.
Set \code{options(cropmodel.python="/path/to/python")} if needed. Local soil
extraction remains native R through terra.}
\value{A list containing selected, downloaded, reused and deferred counts and
a failed list. Inspect failures and deferred tiles before relying on coverage.}
