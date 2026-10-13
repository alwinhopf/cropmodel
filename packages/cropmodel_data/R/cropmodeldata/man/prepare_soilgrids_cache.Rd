\name{prepare_soilgrids_cache}
\alias{prepare_soilgrids_cache}
\title{Prepare the SoilGrids Cache for a Gridded Soil Stage}
\usage{
prepare_soilgrids_cache(gridfile, cache_dir, download = FALSE,
  scope = "region", bbox = NULL, buffer_degrees = 0.02)
}
\arguments{
\item{gridfile}{sf grid points, transformed to WGS84 for automatic bounds.}
\item{cache_dir}{Shared raster cache directory; blank disables preparation.}
\item{download}{Whether to acquire missing tiles before local extraction.}
\item{scope}{Either region or world.}
\item{bbox}{Optional WGS84 west,south,east,north override for region scope.}
\item{buffer_degrees}{Padding around automatically derived grid bounds.}
}
\description{Prepares a shared cache once per gridded soil stage, failing
explicitly on incomplete acquisition. Completed tiles remain reusable.}
\value{Invisibly, the download summary or NULL when acquisition is disabled.}
