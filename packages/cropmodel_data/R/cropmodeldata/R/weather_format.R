# DSSAT PARSE_HEADERS skips the separator before each daily numeric field.
# Preserve that blank and fit the numeric token into the remaining five columns.
.format_wth_value <- function(x, decimals = 1L) {
  values <- suppressWarnings(as.numeric(x))
  precision <- rep_len(as.integer(decimals), length(values))
  vapply(seq_along(values), function(i) {
    value <- values[i]
    if (!is.finite(value) || value == -99) return("   -99")
    for (digits in seq.int(precision[i], 0L)) {
      token <- sprintf(paste0("%.", digits, "f"), value)
      if (nchar(token) <= 5L) return(sprintf("%6s", token))
    }
    stop(sprintf("DSSAT daily value cannot fit a five-character token: %s", value), call. = FALSE)
  }, character(1), USE.NAMES = FALSE)
}

.weather_wind_run <- function(x) {
  # Provider m/s -> DSSAT km/day; do not multiply missing sentinels.
  x <- suppressWarnings(as.numeric(x))
  good <- is.finite(x) & x >= 0
  x[good] <- x[good] * 86.4
  x[!good] <- -99
  x
}

# --- Station header line -----------------------------------------------------
# DSSAT does not split the station line on whitespace. PARSE_HEADERS
# (Utilities/READS.for) gives each field the columns from two past the end of
# the previous header label to the end of its own label, and IPWTH reads each
# slice with a list-directed READ, so a value must end where its label ends.
# With this header the fields are INSI 1-6, LAT 8-15, LONG 17-25, ELEV 27-31,
# TAV 33-37, AMP 39-43, REFHT 45-49 and WNDHT 51-55. LONG sits one column
# further right than in the classic header so -100.1234 fits. Mirrors
# format_wth_station() in cropmodel_data/weather_format.py.
.WTH_STATION_HEADER <- "@ INSI      LAT      LONG  ELEV   TAV   AMP REFHT WNDHT"

.wth_station_token <- function(value, width, decimals, name) {
  missing <- sprintf(paste0("%", width, "s"), "-99")
  if (is.null(value) || length(value) == 0L) return(missing)
  number <- suppressWarnings(as.numeric(value[[1]]))
  if (!is.finite(number) || number == -99) return(missing)
  token <- sprintf(paste0("%", width, ".", decimals, "f"), number)
  if (nchar(token) > width) {
    stop(sprintf("DSSAT station %s cannot fit %d columns: %s", name, width, value), call. = FALSE)
  }
  token
}

.format_wth_station <- function(insi, lat, lon, elev = NULL, tav = NULL, amp = NULL,
                                refht = NULL, wndht = NULL) {
  insi <- as.character(insi)
  if (length(insi) != 1L || nchar(insi) < 1L || nchar(insi) > 4L || grepl(" ", insi, fixed = TRUE)) {
    stop(sprintf("DSSAT INSI must be 1-4 characters without spaces: %s", insi), call. = FALSE)
  }
  fields <- c(
    .wth_station_token(lat, 8L, 4L, "LAT"),
    .wth_station_token(lon, 9L, 4L, "LONG"),
    .wth_station_token(elev, 5L, 0L, "ELEV"),
    .wth_station_token(tav, 5L, 1L, "TAV"),
    .wth_station_token(amp, 5L, 1L, "AMP"),
    .wth_station_token(refht, 5L, 1L, "REFHT"),
    .wth_station_token(wndht, 5L, 1L, "WNDHT")
  )
  paste0(.WTH_STATION_HEADER, "\n", sprintf("  %-4s ", insi), paste(fields, collapse = " "))
}

# R port of DSSAT PARSE_HEADERS: header names with 1-based start/end columns.
.dssat_parse_headers <- function(line) {
  line <- sub("\\s+$", "", line)
  len <- nchar(line)
  if (len <= 1L) return(data.frame(name = character(), c1 = integer(), c2 = integer()))
  chars <- strsplit(line, "", fixed = TRUE)[[1]]
  starts <- 1L; ends <- integer(); spaces <- TRUE
  for (i in 2:len) {
    ch <- chars[i]
    if (ch == "!") { len <- i - 1L; break }
    if (ch == " ") {
      if (spaces) next
      ends <- c(ends, i - 1L); starts <- c(starts, i + 1L); spaces <- TRUE
    } else {
      spaces <- FALSE
    }
  }
  ends <- c(ends, len)
  names <- trimws(substring(line, starts, ends))
  names[1] <- trimws(substring(line, 2L, ends[1]))
  names <- toupper(sub("[. ]+$", "", names))
  data.frame(name = names, c1 = starts, c2 = ends, stringsAsFactors = FALSE)
}

# Read a .WTH station line the way DSSAT's IPWTH does: INSI as text, other
# fields as the number DSSAT reads from its column slice, NA when blank or
# unreadable. Mirrors dssat_station_fields() in weather_format.py.
.dssat_station_fields <- function(header_line, data_line) {
  cols <- .dssat_parse_headers(header_line)
  out <- list()
  for (k in seq_len(nrow(cols))) {
    text <- substring(data_line, cols$c1[k], cols$c2[k])
    name <- cols$name[k]
    if (!nzchar(trimws(text))) { out[[name]] <- NA; next }
    if (name == "INSI") { out[[name]] <- trimws(text); next }
    token <- strsplit(trimws(gsub(",", " ", text, fixed = TRUE)), "\\s+")[[1]][1]
    out[[name]] <- suppressWarnings(as.numeric(token))
  }
  out
}
