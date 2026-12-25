# General DSSAT .WTH weather repair utilities.
#
# Short gaps and invalid temperature pairs are fixed after weather retrieval,
# not inside individual providers, so optional behavior applies to every weather
# source.

.weather_repair_default_vars <- c("SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND")

# Header written by every provider here; other DSSAT column layouts are also read.
.weather_repair_provider_header <- "@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND"
.weather_repair_aliases <- c(DEWP = "TDEW", RHUM = "RH2M")
# Physical acceptance limits; keep equal to WEATHER in Python's input_quality.py.
.weather_repair_bounds <- list(
  SRAD = c(0, 60), TMAX = c(-90, 60), TMIN = c(-90, 60), RAIN = c(0, 1000),
  TDEW = c(-100, 60), RH2M = c(0, 100), WIND = c(0, 8640))

# Name and column span of each label; DSSAT values end where their label ends.
.weather_repair_columns <- function(line) {
  line <- sub("!.*$", "", line)
  hits <- gregexpr("[^[:space:]@]+", line)
  if (hits[[1]][1] < 0) return(data.frame(name = character(), start = integer(), end = integer()))
  name <- toupper(regmatches(line, hits)[[1]])
  known <- name %in% names(.weather_repair_aliases)
  name[known] <- .weather_repair_aliases[name[known]]
  end <- as.integer(hits[[1]] + attr(hits[[1]], "match.length") - 1L)
  data.frame(name = name, start = c(1L, utils::head(end, -1L) + 1L), end = end)
}

# Find the daily table: DATE first, then at least one forcing variable, in any order.
.weather_repair_find_header <- function(lines) {
  for (i in grep("^\\s*@", lines)) {
    name <- .weather_repair_columns(lines[i])$name
    if (length(name) && name[1] == "DATE" && any(c("SRAD", "TMAX", "TMIN", "RAIN") %in% name)) return(i)
  }
  NA_integer_
}

.weather_repair_provider_layout <- function(header) {
  words <- function(x) strsplit(trimws(toupper(x)), "\\s+")[[1]]
  identical(words(header), words(.weather_repair_provider_header))
}

.weather_repair_date_label <- function(date_value) {
  d <- .weather_repair_date_from_code(date_value)
  if (!is.na(d)) return(as.character(d))
  as.character(date_value)
}

.weather_repair_date_from_code <- function(date_value) {
  txt <- as.character(date_value)
  year <- suppressWarnings(as.integer(substr(txt, 1, nchar(txt) - 3)))
  doy <- suppressWarnings(as.integer(substr(txt, nchar(txt) - 2, nchar(txt))))
  if (is.na(year) || is.na(doy)) return(as.Date(NA))
  if (year < 100L) year <- if (year >= 80L) 1900L + year else 2000L + year
  out <- as.Date(doy - 1L, origin = sprintf("%04d-01-01", year))
  if (is.na(out) || as.integer(format(out, "%Y")) != year) return(as.Date(NA))
  out
}

.weather_repair_code_from_date <- function(date_value, digits = 7L) {
  if (!inherits(date_value, "Date")) date_value <- as.Date(date_value, origin = "1970-01-01")
  code <- sprintf("%04d%03d",
                  as.integer(format(date_value, "%Y")),
                  as.integer(format(date_value, "%j")))
  if (digits == 5L) substring(code, 3L) else code
}

.weather_repair_runs <- function(mask) {
  idx <- which(mask)
  if (!length(idx)) return(data.frame(start = integer(), end = integer(), length = integer()))
  breaks <- c(0, which(diff(idx) > 1), length(idx))
  data.frame(
    start = idx[breaks[-length(breaks)] + 1],
    end = idx[breaks[-1]],
    stringsAsFactors = FALSE
  ) |>
    transform(length = end - start + 1L)
}

.weather_repair_log_lines <- function(path, lines) {
  if (is.null(path) || !nzchar(path) || !length(lines)) return(invisible())
  dir.create(dirname(path), recursive = TRUE, showWarnings = FALSE)
  con <- file(path, open = "a", encoding = "UTF-8")
  on.exit(close(con), add = TRUE)
  writeLines(lines, con = con, sep = "\n", useBytes = TRUE)
}

.weather_repair_parse_daily_rows <- function(data_lines) {
  if (!length(data_lines)) {
    dat <- data.frame(DATE = character(), stringsAsFactors = FALSE)
    for (name in .weather_repair_default_vars) dat[[name]] <- numeric()
    return(dat)
  }
  missing <- c("NA", "NaN", "Inf", "-Inf")
  valid <- function(fields) {
    length(fields) == 8L && grepl("^[0-9]{5}([0-9]{2})?$", fields[1]) &&
      all(fields[-1] %in% missing | !is.na(suppressWarnings(as.numeric(fields[-1]))))
  }
  # Vectorize column slicing; only legacy/malformed rows use the slow fallback.
  fields <- cbind(trimws(substr(data_lines, 1L, 7L)),
                  matrix(vapply(seq.int(8L, 44L, 6L), function(i)
                    trimws(substr(data_lines, i, i + 5L)), character(length(data_lines))),
                    nrow = length(data_lines), ncol = 7L))
  numeric_fields <- matrix(suppressWarnings(as.numeric(fields[, -1L])), nrow = length(data_lines))
  good <- nchar(sub("[[:space:]]+$", "", data_lines)) == 49L &
    grepl("^[0-9]{5}([0-9]{2})?$", fields[, 1L]) &
    rowSums(is.na(numeric_fields) & !matrix(fields[, -1L] %in% missing, nrow = length(data_lines))) == 0L
  for (i in which(!good)) {
    legacy <- strsplit(trimws(data_lines[i]), "\\s+")[[1]]
    if (!valid(legacy)) stop(sprintf("Malformed DSSAT daily weather row: %s", data_lines[i]), call. = FALSE)
    fields[i, ] <- legacy
  }
  dat <- as.data.frame(fields, stringsAsFactors = FALSE)
  names(dat) <- c("DATE", .weather_repair_default_vars)
  dat[.weather_repair_default_vars] <- lapply(dat[.weather_repair_default_vars], function(x) {
    x <- suppressWarnings(as.numeric(x))
    x[!is.finite(x) | abs(x + 99) < 1e-6] <- NA_real_
    x
  })
  dat
}

# Value spans and texts of one row of a non-provider layout. Whitespace fields
# are used when there is one per column. Otherwise (blank or touching values)
# the header's columns are used, as DSSAT does.
.weather_repair_row_cells <- function(line, columns) {
  hits <- gregexpr("[^[:space:]]+", line)[[1]]
  end <- as.integer(hits + attr(hits, "match.length") - 1L)
  start <- c(1L, utils::head(end, -1L) + 1L)
  if (length(end) != nrow(columns)) {
    start <- columns$start
    end <- columns$end
  }
  cells <- trimws(substring(line, start, end))
  value <- cells[-1L]
  numeric <- !nzchar(value) | value %in% c("NA", "NaN", "Inf", "-Inf") |
    !is.na(suppressWarnings(as.numeric(value)))
  if (!grepl("^[0-9]{5}([0-9]{2})?$", cells[1]) || !all(numeric)) {
    stop(sprintf("Malformed DSSAT daily weather row: %s", line), call. = FALSE)
  }
  list(start = start, end = end, cells = cells)
}

.weather_repair_number <- function(x) {
  x <- suppressWarnings(as.numeric(x))
  x[!is.finite(x) | abs(x + 99) < 1e-6] <- NA_real_
  x
}

# Read the forcing variables a non-provider header names; absent ones are missing.
.weather_repair_parse_layout_rows <- function(data_lines, header) {
  columns <- .weather_repair_columns(header)
  raw <- do.call(rbind, lapply(data_lines, function(line) .weather_repair_row_cells(line, columns)$cells))
  dat <- data.frame(DATE = raw[, 1L], stringsAsFactors = FALSE)
  for (var in .weather_repair_default_vars) {
    index <- match(var, columns$name)
    dat[[var]] <- if (is.na(index)) NA_real_ else .weather_repair_number(raw[, index])
  }
  dat
}

.weather_repair_parse_wth <- function(wth_file, log_file = NULL, issue = "WEATHER_QA") {
  if (!file.exists(wth_file)) stop(sprintf("Weather file not found: %s", wth_file), call. = FALSE)
  lines <- readLines(wth_file, warn = FALSE)
  header_idx <- .weather_repair_find_header(lines)
  id <- tools::file_path_sans_ext(basename(wth_file))
  if (is.na(header_idx) || header_idx >= length(lines)) {
    .weather_repair_log_lines(log_file, sprintf(
      "%s file=%s id=%s issue=%s status=skipped reason=no_DSSAT_weather_header",
      format(Sys.time(), "%Y-%m-%d %H:%M:%S"), basename(wth_file), id, issue
    ))
    return(list(lines = lines, header_idx = header_idx, id = id,
                dat = data.frame(), status = "skipped_no_header"))
  }
  data_lines <- lines[(header_idx + 1L):length(lines)]
  data_lines <- data_lines[grepl("^\\s*[0-9]", data_lines)]
  if (!length(data_lines)) {
    .weather_repair_log_lines(log_file, sprintf(
      "%s file=%s id=%s issue=%s status=skipped reason=no_weather_rows",
      format(Sys.time(), "%Y-%m-%d %H:%M:%S"), basename(wth_file), id, issue
    ))
    return(list(lines = lines, header_idx = header_idx, id = id,
                dat = data.frame(), status = "skipped_no_rows"))
  }
  header <- lines[header_idx]
  words <- function(x) strsplit(trimws(x), "\\s+")
  later <- grep("^\\s*@", lines[-seq_len(header_idx)], value = TRUE)
  if (!all(vapply(words(later), identical, logical(1), words(header)[[1]]))) {
    stop(sprintf("%s has more than one daily table; split it before repair", wth_file), call. = FALSE)
  }
  dat <- if (.weather_repair_provider_layout(header)) .weather_repair_parse_daily_rows(data_lines) else
    .weather_repair_parse_layout_rows(data_lines, header)
  txt <- dat$DATE
  year <- as.integer(substr(txt, 1L, nchar(txt) - 3L))
  year[year < 100L] <- ifelse(year[year < 100L] >= 80L, 1900L, 2000L) + year[year < 100L]
  doy <- as.integer(substr(txt, nchar(txt) - 2L, nchar(txt)))
  dates <- as.Date(sprintf("%04d-01-01", year)) + doy - 1L
  dates[as.integer(format(dates, "%Y")) != year] <- as.Date(NA)
  dat$..DATE_OBJ <- dates
  list(lines = lines, header_idx = header_idx, id = id, dat = dat, status = "ok")
}

# Requested variables this file has a column for (all forcing variables by default).
.weather_repair_selected <- function(variables, header) {
  variables <- intersect(toupper(as.character(variables)), .weather_repair_default_vars)
  if (!length(variables)) variables <- .weather_repair_default_vars
  intersect(variables, .weather_repair_columns(header)$name)
}

# TRUE where a value is present and physically possible, so it may act as a donor.
.weather_repair_usable <- function(var, values) {
  bounds <- .weather_repair_bounds[[var]]
  is.finite(values) & values >= bounds[1] & values <= bounds[2] & !(var == "SRAD" & values == 0)
}

.weather_repair_limits <- function(max_gap_days, window_days) {
  limits <- c(max_gap_days = as.integer(max_gap_days), window_days = as.integer(window_days))
  for (name in names(limits)) {
    if (is.na(limits[[name]]) || limits[[name]] < 1L) stop(sprintf("%s must be >= 1", name), call. = FALSE)
  }
  limits
}

# FALSE when a fill would put TMIN or TDEW above that day's TMAX.
.weather_repair_temperatures_agree <- function(dat, rows, var, fill) {
  if (var == "TMAX") return(all(is.na(dat$TMIN[rows]) | dat$TMIN[rows] <= fill))
  if (var %in% c("TMIN", "TDEW")) return(all(is.na(dat$TMAX[rows]) | fill <= dat$TMAX[rows]))
  TRUE
}

# Row numbers in calendar order, or NULL when a date is invalid or repeated.
.weather_repair_date_order <- function(dates) {
  if (anyNA(dates) || anyDuplicated(dates)) NULL else order(dates)
}

# One element per run of flagged days: row numbers, first/last date, calendar days.
.weather_repair_calendar_runs <- function(mask, dates, order) {
  runs <- .weather_repair_runs(mask[order])
  lapply(seq_len(nrow(runs)), function(i) {
    rows <- order[runs$start[i]:runs$end[i]]
    first <- dates[rows[1]]
    last <- dates[rows[length(rows)]]
    list(rows = rows, first = first, last = last, span = as.integer(last - first) + 1L)
  })
}

# Rows of the days right before and after a gap, or NULL when one is absent.
# Neighbours are calendar days. The nearest row of a file with missing dates can
# be weeks away and must not stand in for them.
.weather_repair_donors <- function(dates, first, last, window_days) {
  days <- c(first - window_days:1, last + seq_len(window_days))
  rows <- match(days, dates)
  if (anyNA(rows)) NULL else rows
}

.weather_repair_donor_note <- function(dates, donors, window_days) {
  sprintf("method=mean_%d_days_before_after neighbor_dates=%s..%s;%s..%s", window_days,
          dates[donors[1]], dates[donors[window_days]],
          dates[donors[window_days + 1L]], dates[donors[length(donors)]])
}

# Rewrite only the changed cells of a file that is not in the provider layout.
.weather_repair_edited_lines <- function(lines, header_idx, dat) {
  columns <- .weather_repair_columns(lines[header_idx])
  body <- lines[-seq_len(header_idx)]
  is_row <- grepl("^\\s*[0-9]", body)
  notes <- body[!is_row & nzchar(trimws(body)) & !grepl("^\\s*@", body)]
  source <- lapply(body[is_row], function(line) c(list(line = line), .weather_repair_row_cells(line, columns)))
  names(source) <- vapply(source, function(x) x$cells[1], character(1))
  width <- columns$end - columns$start + 1L
  used <- setdiff(match(.weather_repair_default_vars, columns$name), NA_integer_)
  rows <- vapply(seq_len(nrow(dat)), function(i) {
    code <- as.character(dat$DATE[i])
    item <- source[[code]]
    if (is.null(item)) {  # inserted day: other columns stay missing
      cells <- c(code, rep("-99", nrow(columns) - 1L))
      item <- list(line = paste(sprintf("%*s", width, cells), collapse = ""),
                   start = columns$start, end = columns$end, cells = cells)
    }
    line <- sprintf("%-*s", max(item$end), item$line)
    for (index in used) {
      value <- dat[[columns$name[index]]][i]
      old <- .weather_repair_number(item$cells[index])
      if (abs(ifelse(is.na(old), -99, old) - value) < 1e-9) next
      size <- item$end[index] - item$start[index] + 1L
      token <- trimws(.format_wth_value(value))
      if (nchar(token) >= size) {
        stop(sprintf("%s value %s does not fit its column in %s", columns$name[index], token, code), call. = FALSE)
      }
      substr(line, item$start[index], item$end[index]) <- sprintf("%*s", size, token)
    }
    sub("[[:space:]]+$", "", line)
  }, character(1))
  c(lines[seq_len(header_idx)], notes, rows)
}

.weather_repair_write_wth <- function(wth_file, lines, header_idx, dat) {
  write_dat <- dat
  write_dat$..DATE_OBJ <- NULL
  write_dat[.weather_repair_default_vars] <- lapply(write_dat[.weather_repair_default_vars], function(x) {
    x[is.na(x) | !is.finite(x)] <- -99
    x
  })
  if (!.weather_repair_provider_layout(lines[header_idx])) {
    writeLines(.weather_repair_edited_lines(lines, header_idx, write_dat), wth_file, useBytes = TRUE)
    return(invisible())
  }
  # Retain the provider safeguard against rounding near-freezing pairs to zero.
  near_zero <- abs(write_dat$TMAX) < 0.05 & abs(write_dat$TMIN) < 0.05
  formatted <- sprintf("%7s%s%s%s%s%s%s%s",
                       write_dat$DATE, .format_wth_value(write_dat$SRAD),
                       .format_wth_value(write_dat$TMAX, ifelse(near_zero, 2L, 1L)),
                       .format_wth_value(write_dat$TMIN, ifelse(near_zero, 2L, 1L)),
                       .format_wth_value(write_dat$RAIN), .format_wth_value(write_dat$TDEW), .format_wth_value(write_dat$RH2M), .format_wth_value(write_dat$WIND))
  formatted <- gsub("-99.0", "  -99", formatted, fixed = TRUE)
  writeLines(c(lines[seq_len(header_idx)], formatted), wth_file, useBytes = TRUE)
}

#' Repair short missing-value gaps in one DSSAT weather file
#'
#' Missing values (`-99`) are filled with the mean of the `window_days` calendar
#' days before and after the gap, for the same variable. Zero and negative SRAD
#' count as missing and use one day on each side; exclude SRAD from `variables`
#' to disable that. A gap stays unrepaired, and is counted and logged, when it is
#' longer than `max_gap_days` calendar days, when a neighbouring day is absent,
#' missing or outside the physical range, or when the fill would put TMIN or TDEW
#' above TMAX.
#'
#' @param wth_file Path to one `.WTH` file.
#' @param max_gap_days Maximum gap length to repair, in calendar days.
#' @param window_days Number of valid days before and after the gap to use.
#' @param variables DSSAT weather variables to inspect.
#' @param log_file Optional log file receiving correction notes.
#' @param dry_run If TRUE, report repairs without writing the `.WTH`.
#' @return A data.frame summary with one row per inspected file/variable.
repair_weather_file_missing_values <- function(wth_file,
                                               max_gap_days = 3L,
                                               window_days = 2L,
                                               variables = .weather_repair_default_vars,
                                               log_file = NULL,
                                               dry_run = FALSE) {
  stopifnot(length(wth_file) == 1L)
  limits <- .weather_repair_limits(max_gap_days, window_days)
  parsed <- .weather_repair_parse_wth(wth_file, log_file, issue = "MISSING_VALUES")
  id <- parsed$id
  if (parsed$status != "ok") {
    return(data.frame(file = wth_file, id = id, variable = NA_character_,
                      repaired_count = 0L, unrepaired_count = 0L, repaired_runs = 0L,
                      status = parsed$status, stringsAsFactors = FALSE))
  }
  dat <- parsed$dat
  dates <- dat$..DATE_OBJ
  day_order <- .weather_repair_date_order(dates)
  log_lines <- character()
  note <- function(var, status, detail) {
    log_lines[length(log_lines) + 1L] <<- sprintf(
      "%s file=%s id=%s variable=%s status=%s %s",
      format(Sys.time(), "%Y-%m-%d %H:%M:%S"), basename(wth_file), id, var, status, detail)
  }

  summary_rows <- lapply(.weather_repair_selected(variables, parsed$lines[parsed$header_idx]), function(var) {
    before <- dat[[var]]
    window <- if (var == "SRAD") 1L else limits[["window_days"]]
    missing <- !is.finite(before)
    if (var == "SRAD") missing <- missing | before <= 0
    repaired_count <- unrepaired_count <- repaired_runs <- 0L
    if (any(missing) && is.null(day_order)) {
      unrepaired_count <- sum(missing)
      note(var, "unrepaired", sprintf("count=%d reason=invalid_or_duplicate_dates", unrepaired_count))
    } else if (any(missing)) {
      usable <- !missing & .weather_repair_usable(var, before)
      for (run in .weather_repair_calendar_runs(missing, dates, day_order)) {
        length_days <- length(run$rows)
        where <- sprintf("dates=%s..%s gap_days=%d", run$first, run$last, length_days)
        donors <- .weather_repair_donors(dates, run$first, run$last, window)
        fill <- if (!is.null(donors) && all(usable[donors])) mean(before[donors]) else NA_real_
        reason <- if (run$span > limits[["max_gap_days"]]) {
          sprintf("gap_exceeds_max_%d_days", limits[["max_gap_days"]])
        } else if (is.na(fill)) {
          sprintf("insufficient_%d_day_neighbors", window)
        } else if (!.weather_repair_temperatures_agree(dat, run$rows, var, fill)) {
          sprintf("fill_conflicts_with_temperature fill_value=%.4f", fill)
        }
        if (!is.null(reason)) {
          unrepaired_count <- unrepaired_count + length_days
          note(var, "unrepaired", sprintf("%s reason=%s", where, reason))
        } else {
          dat[[var]][run$rows] <<- fill
          repaired_count <- repaired_count + length_days
          repaired_runs <- repaired_runs + 1L
          note(var, "repaired", sprintf("%s fill_value=%.4f %s", where, fill,
                                        .weather_repair_donor_note(dates, donors, window)))
        }
      }
    }
    data.frame(
      file = wth_file, id = id, variable = var,
      repaired_count = repaired_count, unrepaired_count = unrepaired_count,
      repaired_runs = repaired_runs,
      status = if (repaired_count > 0L) "repaired" else if (unrepaired_count > 0L) "unrepaired_missing" else "unchanged",
      stringsAsFactors = FALSE
    )
  })
  summary <- do.call(rbind, summary_rows)

  .weather_repair_log_lines(log_file, log_lines)
  if (!dry_run && sum(summary$repaired_count) > 0L) {
    .weather_repair_write_wth(wth_file, parsed$lines, parsed$header_idx, dat)
  }
  summary
}

#' Repair short missing-value gaps in DSSAT weather files
#'
#' Applies `repair_weather_file_missing_values()` to all `.WTH` files in a
#' weather directory, optionally restricted to point IDs.
#'
#' @param weather_dir Directory containing DSSAT `.WTH` files.
#' @param ids Optional point IDs to restrict processing.
#' @inheritParams repair_weather_file_missing_values
#' @return A data.frame summary with repair counts per file/variable.
repair_weather_missing_values <- function(weather_dir,
                                          ids = NULL,
                                          max_gap_days = 3L,
                                          window_days = 2L,
                                          variables = .weather_repair_default_vars,
                                          log_file = file.path(weather_dir, "weather_repair.log"),
                                          dry_run = FALSE) {
  if (!dir.exists(weather_dir)) stop(sprintf("Weather directory not found: %s", weather_dir), call. = FALSE)
  files <- list.files(weather_dir, pattern = "\\.WTH$", full.names = TRUE)
  if (!is.null(ids) && length(ids)) {
    wanted <- sprintf("%s.WTH", as.character(ids))
    files <- files[basename(files) %in% wanted]
  }
  if (!length(files)) {
    msg <- sprintf("%s weather_dir=%s status=skipped reason=no_weather_files",
                   format(Sys.time(), "%Y-%m-%d %H:%M:%S"), weather_dir)
    .weather_repair_log_lines(log_file, msg)
    return(data.frame(file = character(), id = character(), variable = character(),
                      repaired_count = integer(), unrepaired_count = integer(),
                      repaired_runs = integer(), status = character(),
                      stringsAsFactors = FALSE))
  }

  header <- sprintf(
    "%s weather_dir=%s status=started files=%d max_gap_days=%d window_days=%d variables=%s dry_run=%s",
    format(Sys.time(), "%Y-%m-%d %H:%M:%S"), weather_dir, length(files),
    as.integer(max_gap_days), as.integer(window_days), paste(variables, collapse = ","), dry_run)
  .weather_repair_log_lines(log_file, c("", header))

  out <- lapply(files, repair_weather_file_missing_values,
                max_gap_days = max_gap_days,
                window_days = window_days,
                variables = variables,
                log_file = log_file,
                dry_run = dry_run)
  summary <- do.call(rbind, out)
  footer <- sprintf(
    "%s weather_dir=%s status=finished repaired_values=%d unrepaired_values=%d log_file=%s",
    format(Sys.time(), "%Y-%m-%d %H:%M:%S"), weather_dir,
    sum(summary$repaired_count, na.rm = TRUE),
    sum(summary$unrepaired_count, na.rm = TRUE),
    log_file)
  .weather_repair_log_lines(log_file, footer)
  summary
}

#' Repair short Tmax/Tmin inversion runs in one DSSAT weather file
#'
#' Runs of days with `TMIN > TMAX` longer than `max_gap_days` calendar days are
#' never changed: they point to a systematic error, such as exchanged columns.
#' `method = "swap"` exchanges the two values of a day when they differ by at
#' most `max_inversion_c`. `method = "neighbor"` replaces both with the means of
#' the `window_days` calendar days before and after the run, which must all be
#' present, physically possible and not inverted.
#'
#' @inheritParams repair_weather_file_missing_values
#' @param method `"neighbor"` or `"swap"`.
#' @param max_inversion_c Largest TMIN - TMAX difference that `"swap"` accepts.
#' @return A data.frame summary with one row for the inspected file.
repair_weather_file_temperature_inversions <- function(wth_file,
                                                       max_gap_days = 3L,
                                                       window_days = 2L,
                                                       log_file = NULL,
                                                       dry_run = FALSE,
                                                       method = c("neighbor", "swap"),
                                                       max_inversion_c = 2.0) {
  stopifnot(length(wth_file) == 1L)
  method <- match.arg(method)
  limits <- .weather_repair_limits(max_gap_days, window_days)
  window <- limits[["window_days"]]
  max_inversion_c <- as.numeric(max_inversion_c) # /* VERIFY: study-specific inversion threshold */
  if (is.na(max_inversion_c) || max_inversion_c <= 0) stop("max_inversion_c must be positive", call. = FALSE)

  parsed <- .weather_repair_parse_wth(wth_file, log_file, issue = "TMIN_GT_TMAX")
  id <- parsed$id
  if (parsed$status != "ok") {
    return(data.frame(file = wth_file, id = id, issue = "TMIN_GT_TMAX",
                      repaired_count = 0L, unrepaired_count = 0L,
                      repaired_runs = 0L, status = parsed$status,
                      stringsAsFactors = FALSE))
  }
  dat <- parsed$dat
  dates <- dat$..DATE_OBJ
  day_order <- .weather_repair_date_order(dates)
  tmax <- dat$TMAX
  tmin <- dat$TMIN
  inversion <- is.finite(tmax) & is.finite(tmin) & tmin > tmax
  repaired_count <- unrepaired_count <- repaired_runs <- 0L
  log_lines <- character()
  note <- function(status, first, last, days, detail) {
    if (status == "repaired") repaired_count <<- repaired_count + days else
      unrepaired_count <<- unrepaired_count + days
    log_lines[length(log_lines) + 1L] <<- sprintf(
      "%s file=%s id=%s issue=TMIN_GT_TMAX status=%s dates=%s..%s gap_days=%d %s",
      format(Sys.time(), "%Y-%m-%d %H:%M:%S"), basename(wth_file), id, status, first, last, days, detail)
  }

  if (any(inversion) && is.null(day_order)) {
    unrepaired_count <- sum(inversion)
    log_lines <- sprintf("%s file=%s id=%s issue=TMIN_GT_TMAX status=unrepaired count=%d reason=invalid_or_duplicate_dates",
                         format(Sys.time(), "%Y-%m-%d %H:%M:%S"), basename(wth_file), id, unrepaired_count)
  } else if (any(inversion)) {
    usable <- !inversion & .weather_repair_usable("TMAX", tmax) & .weather_repair_usable("TMIN", tmin)
    for (run in .weather_repair_calendar_runs(inversion, dates, day_order)) {
      days <- length(run$rows)
      if (run$span > limits[["max_gap_days"]]) {
        note("unrepaired", run$first, run$last, days,
             sprintf("reason=gap_exceeds_max_%d_days", limits[["max_gap_days"]]))
      } else if (method == "swap") {
        swapped <- FALSE
        for (row in run$rows) {
          gap <- tmin[row] - tmax[row]
          raw <- sprintf("raw_TMAX=%.4f raw_TMIN=%.4f", tmax[row], tmin[row])
          if (gap <= max_inversion_c) {
            dat$TMAX[row] <- tmin[row]
            dat$TMIN[row] <- tmax[row]
            swapped <- TRUE
            note("repaired", dates[row], dates[row], 1L, sprintf(
              "%s fill_TMAX=%.4f fill_TMIN=%.4f magnitude=%.4f method=swap max_inversion_c=%.2f",
              raw, tmin[row], tmax[row], gap, max_inversion_c))
          } else {
            note("unrepaired", dates[row], dates[row], 1L, sprintf(
              "%s magnitude=%.4f reason=inversion_exceeds_max_%.2f_C", raw, gap, max_inversion_c))
          }
        }
        if (swapped) repaired_runs <- repaired_runs + 1L
      } else {
        donors <- .weather_repair_donors(dates, run$first, run$last, window)
        if (is.null(donors) || !all(usable[donors])) {
          note("unrepaired", run$first, run$last, days,
               sprintf("reason=insufficient_%d_day_valid_temperature_neighbors", window))
        } else {
          dat$TMAX[run$rows] <- mean(tmax[donors])
          dat$TMIN[run$rows] <- mean(tmin[donors])
          repaired_runs <- repaired_runs + 1L
          note("repaired", run$first, run$last, days, sprintf(
            "fill_TMAX=%.4f fill_TMIN=%.4f %s", mean(tmax[donors]), mean(tmin[donors]),
            .weather_repair_donor_note(dates, donors, window)))
        }
      }
    }
  }

  .weather_repair_log_lines(log_file, log_lines)
  if (!dry_run && repaired_count > 0L) {
    .weather_repair_write_wth(wth_file, parsed$lines, parsed$header_idx, dat)
  }
  data.frame(
    file = wth_file, id = id, issue = "TMIN_GT_TMAX",
    repaired_count = repaired_count, unrepaired_count = unrepaired_count,
    repaired_runs = repaired_runs,
    status = if (repaired_count > 0L) "repaired" else if (unrepaired_count > 0L) "unrepaired_temperature_inversion" else "unchanged",
    stringsAsFactors = FALSE
  )
}

#' Repair short Tmax/Tmin inversion runs in DSSAT weather files
#'
#' Applies `repair_weather_file_temperature_inversions()` to all `.WTH` files in
#' a weather directory, optionally restricted to point IDs.
#'
#' @param weather_dir Directory containing DSSAT `.WTH` files.
#' @param ids Optional point IDs to restrict processing.
#' @inheritParams repair_weather_file_temperature_inversions
#' @return A data.frame summary with repair counts per file.
repair_weather_temperature_inversions <- function(weather_dir,
                                                  ids = NULL,
                                                  max_gap_days = 3L,
                                                  window_days = 2L,
                                                  log_file = file.path(weather_dir, "weather_repair.log"),
                                                  dry_run = FALSE,
                                                  method = c("neighbor", "swap"),
                                                  max_inversion_c = 2.0) {
  if (!dir.exists(weather_dir)) stop(sprintf("Weather directory not found: %s", weather_dir), call. = FALSE)
  method <- match.arg(method)
  files <- list.files(weather_dir, pattern = "\\.WTH$", full.names = TRUE)
  if (!is.null(ids) && length(ids)) {
    wanted <- sprintf("%s.WTH", as.character(ids))
    files <- files[basename(files) %in% wanted]
  }
  if (!length(files)) {
    msg <- sprintf("%s weather_dir=%s issue=TMIN_GT_TMAX status=skipped reason=no_weather_files",
                   format(Sys.time(), "%Y-%m-%d %H:%M:%S"), weather_dir)
    .weather_repair_log_lines(log_file, msg)
    return(data.frame(file = character(), id = character(), issue = character(),
                      repaired_count = integer(), unrepaired_count = integer(),
                      repaired_runs = integer(), status = character(),
                      stringsAsFactors = FALSE))
  }

  header <- sprintf(
    "%s weather_dir=%s issue=TMIN_GT_TMAX status=started files=%d method=%s max_inversion_c=%.2f max_gap_days=%d window_days=%d dry_run=%s",
    format(Sys.time(), "%Y-%m-%d %H:%M:%S"), weather_dir, length(files),
    method, as.numeric(max_inversion_c), as.integer(max_gap_days), as.integer(window_days), dry_run)
  .weather_repair_log_lines(log_file, c("", header))

  out <- lapply(files, repair_weather_file_temperature_inversions,
                max_gap_days = max_gap_days,
                window_days = window_days,
                log_file = log_file,
                dry_run = dry_run,
                method = method,
                max_inversion_c = max_inversion_c)
  summary <- do.call(rbind, out)
  footer <- sprintf(
    "%s weather_dir=%s issue=TMIN_GT_TMAX status=finished repaired_values=%d unrepaired_values=%d log_file=%s",
    format(Sys.time(), "%Y-%m-%d %H:%M:%S"), weather_dir,
    sum(summary$repaired_count, na.rm = TRUE),
    sum(summary$unrepaired_count, na.rm = TRUE),
    log_file)
  .weather_repair_log_lines(log_file, footer)
  summary
}

#' Repair short missing DATE-row gaps in one DSSAT weather file
#'
#' Missing calendar rows are repaired only when the contiguous missing-date run
#' is no longer than `max_gap_days` and the full `window_days` before and after
#' the run has physically possible values. Inserted rows receive the mean of
#' neighboring values for each requested weather variable.
#'
#' @inheritParams repair_weather_file_missing_values
#' @return A data.frame summary with one row for the inspected file.
repair_weather_file_date_gaps <- function(wth_file,
                                          max_gap_days = 3L,
                                          window_days = 2L,
                                          variables = .weather_repair_default_vars,
                                          log_file = NULL,
                                          dry_run = FALSE) {
  stopifnot(length(wth_file) == 1L)
  limits <- .weather_repair_limits(max_gap_days, window_days)
  max_gap_days <- limits[["max_gap_days"]]
  window_days <- limits[["window_days"]]

  parsed <- .weather_repair_parse_wth(wth_file, log_file, issue = "DATE_GAP")
  id <- parsed$id
  if (parsed$status != "ok") {
    return(data.frame(file = wth_file, id = id, issue = "DATE_GAP",
                      repaired_count = 0L, unrepaired_count = 0L,
                      repaired_runs = 0L, status = parsed$status,
                      stringsAsFactors = FALSE))
  }
  dat <- parsed$dat
  if (any(is.na(dat$..DATE_OBJ))) {
    bad <- sum(is.na(dat$..DATE_OBJ))
    .weather_repair_log_lines(log_file, sprintf(
      "%s file=%s id=%s issue=DATE_GAP status=unrepaired reason=unparseable_date_codes count=%d",
      format(Sys.time(), "%Y-%m-%d %H:%M:%S"), basename(wth_file), id, bad
    ))
    return(data.frame(file = wth_file, id = id, issue = "DATE_GAP",
                      repaired_count = 0L, unrepaired_count = bad,
                      repaired_runs = 0L, status = "unrepaired_unparseable_dates",
                      stringsAsFactors = FALSE))
  }
  dup <- duplicated(dat$..DATE_OBJ) | duplicated(dat$..DATE_OBJ, fromLast = TRUE)
  if (any(dup)) {
    bad <- sum(dup)
    .weather_repair_log_lines(log_file, sprintf(
      "%s file=%s id=%s issue=DATE_GAP status=unrepaired reason=duplicate_dates count=%d",
      format(Sys.time(), "%Y-%m-%d %H:%M:%S"), basename(wth_file), id, bad
    ))
    return(data.frame(file = wth_file, id = id, issue = "DATE_GAP",
                      repaired_count = 0L, unrepaired_count = bad,
                      repaired_runs = 0L, status = "unrepaired_duplicate_dates",
                      stringsAsFactors = FALSE))
  }

  variables <- .weather_repair_selected(variables, parsed$lines[parsed$header_idx])
  code_digits <- nchar(dat$DATE[1])
  original_dates <- dat$..DATE_OBJ
  dat <- dat[order(dat$..DATE_OBJ), , drop = FALSE]
  row.names(dat) <- NULL
  sorted_rows <- !identical(as.numeric(original_dates), as.numeric(dat$..DATE_OBJ))

  expected <- seq(min(dat$..DATE_OBJ), max(dat$..DATE_OBJ), by = "day")
  missing <- expected[!(expected %in% dat$..DATE_OBJ)]
  runs <- .weather_repair_runs(rep(FALSE, length(expected)))
  if (length(missing)) {
    miss_mask <- expected %in% missing
    runs <- .weather_repair_runs(miss_mask)
    runs$start_date <- expected[runs$start]
    runs$end_date <- expected[runs$end]
  }

  log_lines <- character()
  repaired_count <- 0L
  unrepaired_count <- 0L
  repaired_runs <- 0L
  new_rows <- list()

  if (nrow(runs)) {
    date_key <- as.character(dat$..DATE_OBJ)
    for (rr in seq_len(nrow(runs))) {
      s_date <- runs$start_date[rr]; e_date <- runs$end_date[rr]; len <- runs$length[rr]
      if (len <= max_gap_days) {
        neighbor_dates <- c(seq(s_date - window_days, s_date - 1, by = "day"),
                            seq(e_date + 1, e_date + window_days, by = "day"))
        idx <- match(as.character(neighbor_dates), date_key)
        usable <- !any(is.na(idx))
        if (usable) {
          usable <- all(vapply(variables, function(v) all(.weather_repair_usable(v, dat[[v]][idx])), logical(1)))
          if (all(c("TMAX", "TMIN") %in% variables)) usable <- usable && all(dat$TMIN[idx] <= dat$TMAX[idx])
        }
        if (usable) {
          fill_values <- vapply(variables, function(v) mean(dat[[v]][idx]), numeric(1))
          for (d in seq(s_date, e_date, by = "day")) {
            d <- as.Date(d, origin = "1970-01-01")
            row <- as.list(stats::setNames(rep(NA_real_, length(.weather_repair_default_vars)), .weather_repair_default_vars))
            row$DATE <- .weather_repair_code_from_date(d, code_digits)
            row$..DATE_OBJ <- d
            for (v in names(fill_values)) row[[v]] <- fill_values[[v]]
            new_rows[[length(new_rows) + 1L]] <- as.data.frame(row, stringsAsFactors = FALSE)
          }
          repaired_count <- repaired_count + len
          repaired_runs <- repaired_runs + 1L
          fill_txt <- paste(sprintf("%s=%.4f", names(fill_values), fill_values), collapse = ",")
          log_lines <- c(log_lines, sprintf(
            "%s file=%s id=%s issue=DATE_GAP status=repaired dates=%s..%s gap_days=%d fill_values=%s method=mean_%d_days_before_after neighbor_dates=%s..%s;%s..%s",
            format(Sys.time(), "%Y-%m-%d %H:%M:%S"), basename(wth_file), id,
            s_date, e_date, len, fill_txt, window_days,
            neighbor_dates[1], neighbor_dates[window_days],
            neighbor_dates[window_days + 1L], neighbor_dates[length(neighbor_dates)]
          ))
        } else {
          unrepaired_count <- unrepaired_count + len
          log_lines <- c(log_lines, sprintf(
            "%s file=%s id=%s issue=DATE_GAP status=unrepaired dates=%s..%s gap_days=%d reason=insufficient_%d_day_neighbors",
            format(Sys.time(), "%Y-%m-%d %H:%M:%S"), basename(wth_file), id,
            s_date, e_date, len, window_days
          ))
        }
      } else {
        unrepaired_count <- unrepaired_count + len
        log_lines <- c(log_lines, sprintf(
          "%s file=%s id=%s issue=DATE_GAP status=unrepaired dates=%s..%s gap_days=%d reason=gap_exceeds_max_%d_days",
          format(Sys.time(), "%Y-%m-%d %H:%M:%S"), basename(wth_file), id,
          s_date, e_date, len, max_gap_days
        ))
      }
    }
  }

  .weather_repair_log_lines(log_file, log_lines)
  if (!dry_run && (length(new_rows) || sorted_rows)) {
    if (length(new_rows)) dat <- rbind(dat, do.call(rbind, new_rows))
    dat <- dat[order(dat$..DATE_OBJ), , drop = FALSE]
    row.names(dat) <- NULL
    .weather_repair_write_wth(wth_file, parsed$lines, parsed$header_idx, dat)
  }

  data.frame(
    file = wth_file, id = id, issue = "DATE_GAP",
    repaired_count = repaired_count, unrepaired_count = unrepaired_count,
    repaired_runs = repaired_runs,
    status = if (repaired_count > 0L) "repaired" else if (sorted_rows) "sorted" else if (unrepaired_count > 0L) "unrepaired_date_gap" else "unchanged",
    stringsAsFactors = FALSE
  )
}

#' Repair short missing DATE-row gaps in DSSAT weather files
#'
#' Applies `repair_weather_file_date_gaps()` to all `.WTH` files in a weather
#' directory, optionally restricted to point IDs.
#'
#' @param weather_dir Directory containing DSSAT `.WTH` files.
#' @param ids Optional point IDs to restrict processing.
#' @inheritParams repair_weather_file_date_gaps
#' @return A data.frame summary with repair counts per file.
repair_weather_date_gaps <- function(weather_dir,
                                     ids = NULL,
                                     max_gap_days = 3L,
                                     window_days = 2L,
                                     variables = .weather_repair_default_vars,
                                     log_file = file.path(weather_dir, "weather_repair.log"),
                                     dry_run = FALSE) {
  if (!dir.exists(weather_dir)) stop(sprintf("Weather directory not found: %s", weather_dir), call. = FALSE)
  files <- list.files(weather_dir, pattern = "\\.WTH$", full.names = TRUE)
  if (!is.null(ids) && length(ids)) {
    wanted <- sprintf("%s.WTH", as.character(ids))
    files <- files[basename(files) %in% wanted]
  }
  if (!length(files)) {
    msg <- sprintf("%s weather_dir=%s issue=DATE_GAP status=skipped reason=no_weather_files",
                   format(Sys.time(), "%Y-%m-%d %H:%M:%S"), weather_dir)
    .weather_repair_log_lines(log_file, msg)
    return(data.frame(file = character(), id = character(), issue = character(),
                      repaired_count = integer(), unrepaired_count = integer(),
                      repaired_runs = integer(), status = character(),
                      stringsAsFactors = FALSE))
  }
  .weather_repair_log_lines(log_file, c("", sprintf(
    "%s weather_dir=%s issue=DATE_GAP status=started files=%d max_gap_days=%d window_days=%d variables=%s dry_run=%s",
    format(Sys.time(), "%Y-%m-%d %H:%M:%S"), weather_dir, length(files),
    as.integer(max_gap_days), as.integer(window_days), paste(variables, collapse = ","), dry_run
  )))
  out <- lapply(files, repair_weather_file_date_gaps,
                max_gap_days = max_gap_days,
                window_days = window_days,
                variables = variables,
                log_file = log_file,
                dry_run = dry_run)
  summary <- do.call(rbind, out)
  .weather_repair_log_lines(log_file, sprintf(
    "%s weather_dir=%s issue=DATE_GAP status=finished repaired_values=%d unrepaired_values=%d log_file=%s",
    format(Sys.time(), "%Y-%m-%d %H:%M:%S"), weather_dir,
    sum(summary$repaired_count, na.rm = TRUE),
    sum(summary$unrepaired_count, na.rm = TRUE),
    log_file
  ))
  summary
}

.weather_quality_issue <- function(file, id, issue, severity, count,
                                   first_date = "", last_date = "", details = "") {
  if (is.na(count) || count <= 0L) return(NULL)
  data.frame(file = file, id = id, issue = issue, severity = severity,
             count = as.integer(count), first_date = as.character(first_date),
             last_date = as.character(last_date), details = details,
             stringsAsFactors = FALSE)
}

.weather_flatline_issues <- function(dat, var, min_days, file, id) {
  x <- dat[[var]]
  out <- list()
  i <- 1L
  while (i <= length(x)) {
    if (is.na(x[i]) || !is.finite(x[i])) {
      i <- i + 1L
      next
    }
    j <- i
    while (j + 1L <= length(x) && is.finite(x[j + 1L]) && !is.na(x[j + 1L]) && x[j + 1L] == x[i]) {
      j <- j + 1L
    }
    len <- j - i + 1L
    if (len >= min_days) {
      out[[length(out) + 1L]] <- data.frame(
        start = i, end = j, length = len, value = x[i],
        first_date = dat$..DATE_OBJ[i], last_date = dat$..DATE_OBJ[j]
      )
    }
    i <- j + 1L
  }
  if (!length(out)) return(NULL)
  runs <- do.call(rbind, out)
  .weather_quality_issue(
    file, id, paste0(var, "_flatline"), "info", sum(runs$length),
    runs$first_date[1], runs$last_date[nrow(runs)],
    sprintf("min_days=%d; examples=%s", min_days,
            paste(sprintf("%.2fx%dd", runs$value, runs$length), collapse = ","))
  )
}

#' Audit one DSSAT weather file for suspicious values
#'
#' This is flag-only QA: it does not modify the `.WTH` file.
#'
#' @param wth_file Path to one `.WTH` file.
#' @param flatline_days Minimum identical-value run length to flag.
#' @param log_file Optional log file receiving audit notes.
#' @return A data.frame of findings.
audit_weather_file_quality <- function(wth_file,
                                       flatline_days = 10L,
                                       log_file = NULL) {
  parsed <- .weather_repair_parse_wth(wth_file, log_file, issue = "WEATHER_QA")
  id <- parsed$id
  file <- wth_file
  findings <- list()
  add <- function(x) if (!is.null(x)) findings[[length(findings) + 1L]] <<- x
  if (parsed$status != "ok") {
    add(.weather_quality_issue(file, id, parsed$status, "error", 1L, details = parsed$status))
    return(do.call(rbind, findings))
  }
  dat <- parsed$dat
  bad_dates <- is.na(dat$..DATE_OBJ)
  add(.weather_quality_issue(file, id, "unparseable_date_codes", "error", sum(bad_dates)))
  if (any(bad_dates)) return(do.call(rbind, findings))

  dup <- duplicated(dat$..DATE_OBJ) | duplicated(dat$..DATE_OBJ, fromLast = TRUE)
  add(.weather_quality_issue(file, id, "duplicate_dates", "error", sum(dup)))
  add(.weather_quality_issue(file, id, "out_of_order_dates", "warning",
                             as.integer(any(diff(dat$..DATE_OBJ) < 0))))
  expected <- seq(min(dat$..DATE_OBJ), max(dat$..DATE_OBJ), by = "day")
  missing <- expected[!(expected %in% dat$..DATE_OBJ)]
  add(.weather_quality_issue(file, id, "missing_date_rows", "error", length(missing),
                             if (length(missing)) missing[1] else "",
                             if (length(missing)) missing[length(missing)] else ""))

  for (var in .weather_repair_default_vars) {
    idx <- which(is.na(dat[[var]]) | !is.finite(dat[[var]]))
    add(.weather_quality_issue(file, id, paste0(var, "_missing_values"), "warning", length(idx),
                               if (length(idx)) dat$..DATE_OBJ[idx[1]] else "",
                               if (length(idx)) dat$..DATE_OBJ[idx[length(idx)]] else ""))
  }

  checks <- list(
    list("tmin_gt_tmax", "error", is.finite(dat$TMAX) & is.finite(dat$TMIN) & dat$TMIN > dat$TMAX, ""),
    list("tmax_out_of_range", "warning", is.finite(dat$TMAX) & (dat$TMAX < -60 | dat$TMAX > 60), "bounds=-60..60C"),
    list("tmin_out_of_range", "warning", is.finite(dat$TMIN) & (dat$TMIN < -70 | dat$TMIN > 50), "bounds=-70..50C"),
    list("diurnal_range_extreme", "warning", is.finite(dat$TMAX) & is.finite(dat$TMIN) & (dat$TMAX - dat$TMIN > 45), "TMAX-TMIN>45C"),
    list("rain_negative", "error", is.finite(dat$RAIN) & dat$RAIN < 0, ""),
    list("rain_extreme", "warning", is.finite(dat$RAIN) & dat$RAIN > 500, "RAIN>500mm"),
    list("srad_zero", "error", is.finite(dat$SRAD) & dat$SRAD == 0, "daily total of 0 is a data gap outside polar night"),
    list("srad_out_of_range", "warning", is.finite(dat$SRAD) & (dat$SRAD < 0 | dat$SRAD > 40), "bounds=0..40MJ/m2/day"),
    list("rh2m_out_of_range", "warning", is.finite(dat$RH2M) & (dat$RH2M < 0 | dat$RH2M > 100), "bounds=0..100%"),
    list("wind_out_of_range", "warning", is.finite(dat$WIND) & (dat$WIND < 0 | dat$WIND > 6480), "bounds=0..6480km/day (75m/s)"),
    list("tdew_gt_tmax", "warning", is.finite(dat$TDEW) & is.finite(dat$TMAX) & dat$TDEW > dat$TMAX, "")
  )
  for (chk in checks) {
    idx <- which(chk[[3]])
    add(.weather_quality_issue(file, id, chk[[1]], chk[[2]], length(idx),
                               if (length(idx)) dat$..DATE_OBJ[idx[1]] else "",
                               if (length(idx)) dat$..DATE_OBJ[idx[length(idx)]] else "",
                               chk[[4]]))
  }
  for (var in .weather_repair_default_vars) {
    add(.weather_flatline_issues(dat, var, as.integer(flatline_days), file, id))
  }

  if (!length(findings)) {
    return(data.frame(file = character(), id = character(), issue = character(),
                      severity = character(), count = integer(),
                      first_date = character(), last_date = character(),
                      details = character(), stringsAsFactors = FALSE))
  }
  do.call(rbind, findings)
}

#' Audit DSSAT weather files for suspicious values
#'
#' Writes a flag-only CSV summary and appends a brief note to the repair log.
#'
#' @param weather_dir Directory containing DSSAT `.WTH` files.
#' @param ids Optional point IDs to restrict processing.
#' @param audit_csv Output CSV path for findings.
#' @inheritParams audit_weather_file_quality
#' @return A data.frame of findings.
audit_weather_quality <- function(weather_dir,
                                  ids = NULL,
                                  audit_csv = file.path(weather_dir, "weather_quality_audit.csv"),
                                  flatline_days = 10L,
                                  log_file = file.path(weather_dir, "weather_repair.log")) {
  if (!dir.exists(weather_dir)) stop(sprintf("Weather directory not found: %s", weather_dir), call. = FALSE)
  files <- list.files(weather_dir, pattern = "\\.WTH$", full.names = TRUE)
  if (!is.null(ids) && length(ids)) {
    wanted <- sprintf("%s.WTH", as.character(ids))
    files <- files[basename(files) %in% wanted]
  }
  out <- lapply(files, audit_weather_file_quality,
                flatline_days = flatline_days,
                log_file = log_file)
  summary <- if (length(out)) do.call(rbind, out) else data.frame()
  if (is.null(summary) || !nrow(summary)) {
    summary <- data.frame(file = character(), id = character(), issue = character(),
                          severity = character(), count = integer(),
                          first_date = character(), last_date = character(),
                          details = character(), stringsAsFactors = FALSE)
  }
  dir.create(dirname(audit_csv), recursive = TRUE, showWarnings = FALSE)
  utils::write.csv(summary, audit_csv, row.names = FALSE)
  .weather_repair_log_lines(log_file, sprintf(
    "%s weather_dir=%s issue=WEATHER_QA status=finished files=%d findings=%d audit_csv=%s",
    format(Sys.time(), "%Y-%m-%d %H:%M:%S"), weather_dir, length(files), nrow(summary), audit_csv
  ))
  summary
}
