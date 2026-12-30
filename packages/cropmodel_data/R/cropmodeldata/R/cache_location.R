# Tie converted soil/weather cache folders to the points they were made for.
#
# Point files are named by ID only, and IDs restart at 00000001 in every study
# area. Without a location check, a second area run under the same project name
# silently reuses the first area's inputs. Each point set that uses a cache name is
# recorded in `<name>.points`; a set with a point elsewhere gets a name with its
# key. The record also covers points without a file, such as excluded ones.
# Native twin: python/cropmodel_data/cache_location.py.

# .SOL files store three decimals and .WTH files four, so a file written for the
# requested point can differ from it by rounding only.
.CACHE_COORDINATE_TOLERANCE <- 0.00051

.cache_points <- function(ids, lats, lons) {
  ids <- as.character(ids); lats <- as.numeric(lats); lons <- as.numeric(lons)
  if (!length(ids) || length(ids) != length(lats) || length(ids) != length(lons))
    stop("Cache location needs one ID, latitude and longitude per point", call. = FALSE)
  if (anyNA(ids) || anyDuplicated(ids)) stop("Cache location needs unique point IDs", call. = FALSE)
  if (!all(is.finite(lats) & is.finite(lons) & abs(lats) <= 90 & abs(lons) <= 180))
    stop("Invalid geographic coordinates", call. = FALSE)
  data.frame(id = ids, lat = lats, lon = lons, stringsAsFactors = FALSE)
}

# The text that is hashed and recorded: IDs with coordinates in 1e-6 degrees.
.point_text <- function(points) {
  points <- points[order(enc2utf8(points$id), method = "radix"), , drop = FALSE]
  # Adding zero turns -0 into 0, as Python's integers do.
  rows <- sprintf("%s\t%.0f\t%.0f\n", enc2utf8(points$id),
                  round(points$lat * 1e6) + 0, round(points$lon * 1e6) + 0)
  paste0(c("point-set-v1\n", rows), collapse = "")
}

#' Short key of a point set
#'
#' IDs with coordinates to 1e-6 degrees, independent of point order.
#' @export
point_set_key <- function(ids, lats, lons) {
  text <- .point_text(.cache_points(ids, lats, lons))
  paste0("g", substr(digest::digest(text, algo = "sha256", serialize = FALSE), 1, 15))
}

# Latitude/longitude in a .WTH or .SOL header, or NULL when not stated.
.embedded_coordinates <- function(path, kind) {
  label <- if (kind == "weather") "INSI" else "@SITE"
  pair <- "(-?[0-9]+\\.[0-9]+)\\s*(-?[0-9]+\\.[0-9]+)"
  pattern <- if (kind == "weather") paste0("^\\s*\\S+\\s+", pair) else pair
  lines <- tryCatch(readLines(path, n = 40L, warn = FALSE), error = function(e) character())
  at <- which(startsWith(lines, "@") & grepl(label, lines, fixed = TRUE, useBytes = TRUE))
  if (!length(at) || at[1] >= length(lines)) return(NULL)
  found <- regmatches(lines[at[1] + 1L], regexec(pattern, lines[at[1] + 1L], perl = TRUE))[[1]]
  if (length(found) == 3L) as.numeric(found[2:3]) else NULL
}

# empty, match, unknown or mismatch, with the first offending file.
.cache_state <- function(folder, points, kind) {
  paths <- file.path(folder, paste0(points$id, if (kind == "weather") ".WTH" else ".SOL"))
  present <- which(file.exists(paths))
  state <- if (length(present)) "match" else "empty"; detail <- ""
  for (i in present) {
    found <- .embedded_coordinates(paths[i], kind)
    wanted <- c(points$lat[i], points$lon[i])
    if (is.null(found)) {
      state <- "unknown"; detail <- paste(paths[i], "states no coordinates")
    } else if (any(abs(found - wanted) > .CACHE_COORDINATE_TOLERANCE)) {
      return(list(state = "mismatch", detail = sprintf(
        "%s is for %.4f, %.4f but point %s is at %.4f, %.4f",
        paths[i], found[1], found[2], points$id[i], wanted[1], wanted[2])))
    }
  }
  list(state = state, detail = detail)
}

# The first requested point that another set recorded at another location, or "".
.recorded_elsewhere <- function(claim, key, points) {
  for (name in setdiff(list.files(claim, "^g.*[.]tsv$"), paste0(key, ".tsv"))) {
    recorded <- utils::read.delim(
      file.path(claim, name), header = FALSE, skip = 1L, quote = "", comment.char = "",
      na.strings = character(), colClasses = c("character", "numeric", "numeric"), encoding = "UTF-8")
    at <- match(points$id, recorded[[1]])
    lat <- recorded[[2]][at] / 1e6; lon <- recorded[[3]][at] / 1e6
    moved <- which(abs(lat - points$lat) > .CACHE_COORDINATE_TOLERANCE |
                     abs(lon - points$lon) > .CACHE_COORDINATE_TOLERANCE)
    if (length(moved)) {
      i <- moved[1]
      return(sprintf("point %s was at %.4f, %.4f in this cache but is at %.4f, %.4f",
                     points$id[i], lat[i], lon[i], points$lat[i], points$lon[i]))
    }
  }
  ""
}

# Record a set as a user of the cache, or return why it cannot be one. `first`
# accepts the set only when no other set uses the cache.
.join_cache <- function(claim, key, points, first = FALSE) {
  dir.create(claim, recursive = TRUE, showWarnings = FALSE)
  # Simultaneous runs, in either language, check and record one after the other.
  guard <- filelock::lock(file.path(claim, "lock"), timeout = 240000)
  if (is.null(guard)) stop("Cache record lock timed out: ", claim, call. = FALSE)
  on.exit(filelock::unlock(guard), add = TRUE)
  if (first && length(setdiff(list.files(claim, "^g.*[.]tsv$"), paste0(key, ".tsv"))))
    return("it is in use for other points")
  elsewhere <- .recorded_elsewhere(claim, key, points)
  path <- file.path(claim, paste0(key, ".tsv"))
  if (!nzchar(elsewhere) && !file.exists(path)) {
    # Runs without downloads read records unlocked, so they must appear complete.
    part <- file.path(claim, paste0(key, ".part"))
    writeBin(charToRaw(.point_text(points)), part)
    if (!file.rename(part, path)) stop("Cannot record the points of ", claim, call. = FALSE)
  }
  elsewhere
}

# Reserve an unused cache name; FALSE when anything already uses it.
.claim_name <- function(root, base_name, kind, key, points) {
  weather <- kind == "weather"
  folder <- file.path(root, paste0(base_name, if (weather) "" else "_individual_SOL"))
  inside <- grepl(if (weather) "\\.WTH$|unresolvable" else "\\.SOL$|unresolvable",
                  list.files(folder, all.files = TRUE), ignore.case = TRUE)
  used <- any(inside) || any(file.exists(file.path(root, paste0(base_name, c(".CSV", "_unresolvable.json")))))
  claim <- paste0(folder, ".points")
  # A simultaneous run of the same set records it before writing any file.
  if (used && !file.exists(file.path(claim, paste0(key, ".tsv")))) return(FALSE)
  !nzchar(.join_cache(claim, key, points, first = TRUE))
}

#' Soil or weather cache name that belongs to a set of points
#'
#' `base_name` is returned when this point set is recorded as a user of it, when
#' it is unused, or when every requested file in the folder states the requested
#' coordinates. In no case may another set have recorded a requested point
#' elsewhere. Otherwise the name ends in [point_set_key()]. A nonempty
#' `cache_identity` means that the caller names caches; the name is then unchanged
#' and other coordinates only warn. `refreshable = FALSE` means that missing files
#' will not be downloaded: nothing is recorded, and a folder that belongs to
#' another location is an error.
#' @export
resolve_input_cache_name <- function(root, base_name, kind, ids, lats, lons,
                                     cache_identity = "", refreshable = TRUE) {
  if (!identical(kind, "weather") && !identical(kind, "soil"))
    stop("kind must be 'weather' or 'soil'", call. = FALSE)
  points <- .cache_points(ids, lats, lons)
  ending <- if (kind == "weather") "" else "_individual_SOL"
  folder <- function(name) file.path(root, paste0(name, ending))
  found <- .cache_state(folder(base_name), points, kind)
  explicit <- length(cache_identity) && !is.na(cache_identity[1]) &&
    nzchar(trimws(as.character(cache_identity[1])))
  if (explicit) {
    if (found$state == "mismatch")
      warning("The ", kind, " cache may belong to another location: ", found$detail,
              ". It is used because cache_identity is set.", call. = FALSE, immediate. = TRUE)
    return(base_name)
  }
  key <- point_set_key(ids, lats, lons)
  keyed <- paste0(base_name, "_", key)
  claim <- paste0(folder(base_name), ".points")
  if (found$state == "match" || file.exists(file.path(claim, paste0(key, ".tsv")))) {
    older <- !dir.exists(claim)
    elsewhere <- (if (isTRUE(refreshable)) .join_cache else .recorded_elsewhere)(claim, key, points)
    if (!nzchar(elsewhere)) {
      absent <- sum(!file.exists(file.path(folder(base_name), paste0(
        points$id, if (kind == "weather") ".WTH" else ".SOL"))))
      if (older && isTRUE(refreshable) && absent)
        message("The older ", kind, " cache ", base_name, " has no file for ", absent, " of ", nrow(points),
                " points and does not record where they were. If the grid has changed since, ",
                "set a new cache_identity.")
      return(base_name)
    }
    found <- list(state = "mismatch", detail = elsewhere)
  }
  keyed_exists <- .cache_state(folder(keyed), points, kind)$state != "empty"
  if (found$state == "empty" && !keyed_exists &&
      (!isTRUE(refreshable) || .claim_name(root, base_name, kind, key, points))) return(base_name)
  if (isTRUE(refreshable) || keyed_exists) {
    message("Not using the ", kind, " cache name ", base_name, ": ",
            if (nzchar(found$detail)) found$detail else "it is in use for other points",
            ". Using ", keyed, ".")
    return(keyed)
  }
  if (found$state == "mismatch")
    stop("The ", kind, " cache belongs to another location: ", found$detail, ". Enable the ", kind,
         " step to build inputs for these points. To use these files on purpose, set cache_identity ",
         "and add _<cache_identity> to the cache name ", base_name, ".", call. = FALSE)
  warning("The location of the ", kind, " cache could not be checked: ", found$detail, ".",
          call. = FALSE, immediate. = TRUE)
  base_name
}
