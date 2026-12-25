# Fixed-column preflight plus required hydraulic limits. Optional fields may use -99.
soil_file_issue <- function(path) {
  if (!file.exists(path)) return("SOIL.SOL is missing")
  lines <- tryCatch(readLines(path, warn = FALSE, encoding = "UTF-8"), error = function(e) character())
  if (!length(lines)) return("SOIL.SOL is empty or unreadable")
  errors <- grep("^\\*SOIL ERROR|^Source missing|^No Soil ID", lines, value = TRUE)
  if (length(errors)) return(paste(trimws(errors), collapse = " | "))
  headers <- grep("^@\\s+SLB\\b", lines)
  if (!length(headers)) return("SOIL.SOL has no @ SLB layer table")
  file_is_polaris <- any(grepl("POLARIS", lines[seq_len(headers[1])], ignore.case = TRUE))
  for (h in headers) {
    matches <- gregexpr("\\S+", lines[h])[[1]]
    ends <- (matches + attr(matches, "match.length") - 1L)[-1]
    fields <- regmatches(lines[h], list(matches))[[1]][-1]
    starts <- c(1L, head(ends, -1L) + 2L)
    depths <- numeric()
    for (idx in seq_len(length(lines) - h) + h) {
      row <- lines[idx]
      if (grepl("^[@*]", row)) break
      if (!nzchar(trimws(row)) || grepl("^\\s*!", row)) next
      token <- strsplit(trimws(row), "\\s+")[[1]][1]
      depth <- suppressWarnings(as.numeric(substr(row, 1, ends[1])))
      token_depth <- suppressWarnings(as.numeric(token))
      values <- suppressWarnings(as.numeric(substring(row, starts, ends)))
      separators <- substring(row, head(ends, -1L) + 1L, head(ends, -1L) + 1L)
      bad_fields <- which(fields != "SLMH" & !is.finite(values))
      if (is.finite(depth) && depth > 0 && length(bad_fields)) {
        bad <- bad_fields[1]
        return(sprintf("SOIL.SOL has invalid fixed-width layer fields: %s at %g cm is '%s'; regenerate the derived SOL",
                       fields[bad], depth, trimws(substring(row, starts[bad], ends[bad]))))
      }
      if (!is.finite(depth) || !is.finite(token_depth) || depth != token_depth ||
          depth <= 0 || depth != floor(depth) || any(!is.finite(values[fields != "SLMH"])) ||
          any(nzchar(separators) & !grepl("^\\s$", separators))) {
        return("SOIL.SOL has invalid fixed-width layer fields; regenerate the derived SOL with the corrected writer")
      }
      hydraulic <- values[match(c("SLLL", "SDUL", "SSAT"), fields)]
      if (any(!is.finite(hydraulic)) || hydraulic[1] <= 0 ||
          hydraulic[1] >= hydraulic[2] || hydraulic[2] >= hydraulic[3] || hydraulic[3] > 1)
        return("SOIL.SOL has invalid or missing hydraulic limits (require 0 < SLLL < SDUL < SSAT <= 1)")
      depths <- c(depths, depth)
    }
    if (!length(depths)) return("SOIL.SOL has no parseable SLB layer depths")
    last_star <- h - 1L
    while (last_star > 1L && !startsWith(lines[last_star], "*")) last_star <- last_star - 1L
    is_polaris <- file_is_polaris || any(grepl("POLARIS", lines[last_star:h], ignore.case = TRUE))
    if (is_polaris && !identical(as.numeric(depths), c(5,15,30,60,100,200)))
      return("Incomplete POLARIS profile: expected unique depth bottoms 5,15,30,60,100,200 cm")
    if (length(depths) > 19) return(sprintf("SOIL.SOL has %d layers; DSSAT accepts at most 19", length(depths)))
    if (any(diff(depths) <= 0)) return(paste0("SOIL.SOL layer depths are not strictly increasing: ", paste(depths, collapse = ",")))
  }
  NULL
}

# Describe a saturation above the pore space of the layer's own density, or NULL.
# DSSAT runs such a profile, so soil_file_issue() accepts it.
.soil_pore_space_tolerance <- 0.05  # VERIFY: same value as Python's PORE_SPACE_TOLERANCE
soil_file_warning <- function(path) {
  if (!file.exists(path)) return(NULL)  # soil_file_issue() reports missing and unreadable files
  lines <- tryCatch(readLines(path, warn = FALSE, encoding = "UTF-8"), error = function(e) character())
  worst <- list(excess = .soil_pore_space_tolerance)
  for (h in grep("^@\\s+SLB\\b", lines)) {
    matches <- gregexpr("\\S+", lines[h])[[1]]
    ends <- (matches + attr(matches, "match.length") - 1L)[-1]
    fields <- regmatches(lines[h], list(matches))[[1]][-1]
    starts <- c(1L, head(ends, -1L) + 2L)
    if (!all(c("SSAT", "SBDM") %in% fields)) next
    rows <- lines[-seq_len(h)]
    end <- grep("^[@*]", rows)
    if (length(end)) rows <- head(rows, end[1] - 1L)
    rows <- rows[nzchar(trimws(rows)) & !grepl("^\\s*!", rows)]
    for (row in rows) {
      cell <- function(name) {
        at <- match(name, fields)
        suppressWarnings(as.numeric(substr(row, starts[at], ends[at])))
      }
      pores <- soil_pore_space(cell("SBDM"))
      excess <- cell("SSAT") - pores
      if (!is.na(excess) && excess > worst$excess)
        worst <- list(excess = excess, text = sprintf(
          "saturation %.3f exceeds the %.3f pore space of bulk density %.2f at %g cm",
          cell("SSAT"), pores, cell("SBDM"), cell("SLB")))
    }
  }
  worst$text
}

# Recover known row shifts, overflowing sentinels and optional NA tokens to a NEW file.
repair_soil_file_format <- function(input_path, output_path) {
  if (file.exists(output_path)) stop("output_path must not exist")
  lines <- readLines(input_path, warn = FALSE)
  check_rows <- function(rows) {
    tmp <- tempfile(fileext = ".SOL")
    on.exit(unlink(tmp))
    writeLines(rows, tmp)
    soil_file_issue(tmp)
  }
  active <- FALSE
  for (i in seq_along(lines)) {
    row <- lines[i]
    if (grepl("^[@*]", row)) {
      active <- grepl("^@\\s+SLB\\b", row)
      header <- row
      next
    }
    if (!active || !nzchar(trimws(row)) || grepl("^\\s*!", row)) next
    if (is.null(check_rows(c(header, row)))) next
    candidate <- gsub("(?<= )-99\\.00(?= |$)", "  -99", row, perl = TRUE)
    matches <- gregexpr("\\S+", header)[[1]]
    ends <- (matches + attr(matches, "match.length") - 1L)[-1]
    fields <- regmatches(header, list(matches))[[1]][-1]
    starts <- c(1L, head(ends, -1L) + 2L)
    for (field in which(fields %in% c("SLSI", "SLCF"))) {
      token <- tolower(trimws(substring(candidate, starts[field], ends[field])))
      if (token %in% c("na", "nan", "inf", "+inf", "-inf"))
        substring(candidate, starts[field], ends[field]) <- sprintf("%*s", ends[field] - starts[field] + 1L, "-99")
    }
    candidates <- candidate
    if (startsWith(candidate, " ")) candidates <- c(candidates, substring(candidate, 2))
    valid <- candidates[vapply(candidates, function(x) is.null(check_rows(c(header, x))), logical(1))]
    if (length(valid) != 1L) stop("Unrecognized or ambiguous soil layout; use original mapping")
    lines[i] <- valid
  }
  issue <- check_rows(lines)
  if (!is.null(issue)) stop(issue)
  con <- file(output_path, open = "wx")
  on.exit(close(con), add = TRUE)
  writeLines(lines, con)
  output_path
}

# Reformat a saved mapping into a NEW directory: no API calls, no recalculation
# of hydraulic properties, and no overwriting existing caches (even empty dirs).
rebuild_soil_files_from_mapping <- function(mapping_csv, output_dir, soil_source) {
  source <- toupper(soil_source)
  if (!source %in% c("SSURGO", "GNATSGO")) stop("soil_source must be SSURGO or GNATSGO")
  if (file.exists(output_dir)) stop("output_dir must be a new directory; existing caches are never overwritten")
  data <- utils::read.csv(mapping_csv, colClasses = c(ID = "character"), stringsAsFactors = FALSE)
  required <- c("ID", "latitude", "longitude", "SLLL", "SDUL", "SSAT", "bulk_density", "om_pct", "clay_pct", "silt_pct")
  if (!nrow(data) || !all(required %in% names(data))) stop("soil mapping is empty or lacks required profile columns")
  if (anyNA(data$ID) || any(!grepl("^[A-Za-z0-9_-]{1,10}$", data$ID))) stop("soil mapping contains invalid IDs")
  if (!any(c("depth_range", "depth_bottom") %in% names(data))) stop("soil mapping lacks layer depths")
  if (!"depth_range" %in% names(data)) data$depth_range <- paste0("0-", data$depth_bottom, "cm")
  dir.create(output_dir, recursive = TRUE)
  writer <- if (source == "SSURGO") format_dssat_soil_single else format_dssat_soil_gnatsgo
  ids <- unique(data$ID)
  paths <- file.path(output_dir, paste0(ids, ".SOL"))
  for (i in seq_along(ids)) {
    writer(data[data$ID == ids[i], , drop = FALSE], output_dir)
    issue <- soil_file_issue(paths[i])
    if (!is.null(issue)) stop(sprintf("%s: %s", ids[i], issue))
  }
  data.frame(ID = ids, path = paths, stringsAsFactors = FALSE)
}

.soil_publish_layers <- function(frame, path) {
  if (file.exists(path)) {
    old <- readr::read_csv(path, col_types=readr::cols(ID=readr::col_character()), show_col_types=FALSE)
    old <- old[!as.character(old$ID) %in% as.character(frame$ID),,drop=FALSE]
    frame$ID <- as.character(frame$ID)
    frame <- dplyr::bind_rows(old, frame)
  }
  stage <- tempfile(".soil-map-", tmpdir=dirname(path))
  on.exit(unlink(stage), add=TRUE)
  readr::write_csv(frame, stage)
  if (!file.rename(stage,path)) stop("Could not atomically publish soil layers")
}
