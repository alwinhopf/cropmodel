\name{resolve_input_cache_name}
\alias{resolve_input_cache_name}
\alias{point_set_key}
\title{Tie soil and weather caches to their points}
\description{Point files are named by ID only, and IDs restart in every study area. Each point set that uses a cache name is recorded in a folder ending in .points. A set with a point elsewhere gets a name with its own key, so one area never reuses another area's inputs.}
\usage{
resolve_input_cache_name(root, base_name, kind, ids, lats, lons,
  cache_identity = "", refreshable = TRUE)
point_set_key(ids, lats, lons)
}
\arguments{
\item{root}{Folder that holds the soil or weather caches.}
\item{base_name}{Cache name without a location, such as project, spacing and source.}
\item{kind}{Either "weather" or "soil".}
\item{ids, lats, lons}{Point IDs with geographic coordinates in degrees.}
\item{cache_identity}{Nonempty when the caller names caches itself. The name is then unchanged and files for other coordinates only cause a warning.}
\item{refreshable}{Whether missing files will be downloaded. If not, nothing is recorded and a cache for another location is an error.}
}
\value{The cache name to use, or the key of the point set. A set that is not recorded can use a cache while all requested files in it state the requested coordinates to about 0.0005 degrees and no requested point is recorded further away. An older cache has no record; its points without a file cannot be compared, and a message gives their number.}
