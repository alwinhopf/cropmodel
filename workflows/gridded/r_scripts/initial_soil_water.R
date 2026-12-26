# Set the initial soil water of a FileX from the soil profile actually used.
# Twin of python_scripts/initial_soil_water.py; see its docstring. Keep in step.

.isw_column <- function(line, header, name) {
  end <- regexpr(name, header, fixed = TRUE)[[1]] + nchar(name) - 1L
  as.numeric(substr(line, end - 5L, end))
}

# Bottom depth, SLLL and SDUL for each layer of the first profile.
read_water_limits <- function(sol_path) {
  lines <- readLines(sol_path, warn = FALSE)
  start <- which(startsWith(lines, "@") & grepl("SLB", lines, fixed = TRUE) & grepl("SLLL", lines, fixed = TRUE))
  if (!length(start)) stop("No soil water limits in ", sol_path)
  header <- lines[start[1]]
  layers <- NULL
  for (line in lines[-seq_len(start[1])]) {
    if (!nzchar(trimws(line)) || substr(line, 1, 1) %in% c("@", "*")) break
    if (startsWith(line, "!")) next
    layers <- rbind(layers, vapply(c("SLB", "SLLL", "SDUL"), function(n) .isw_column(line, header, n), numeric(1)))
  }
  if (is.null(layers) || anyNA(layers) || any(layers[, 2] < 0 | layers[, 2] >= layers[, 3]))
    stop("Invalid SLLL/SDUL in ", sol_path)
  layers
}

# Depth-weighted SLLL and SDUL; the deepest layer extends downwards.
limits_between <- function(layers, top, bottom) {
  upper <- c(0, layers[-nrow(layers), 1]); lower <- c(layers[-nrow(layers), 1], Inf)
  thickness <- pmax(0, pmin(bottom, lower) - pmax(top, upper))
  colSums(layers[, 2:3, drop = FALSE] * thickness) / sum(thickness)
}

.isw_rows <- function(lines) {
  header <- NULL; level <- NA_integer_; top <- 0; rows <- list()
  for (i in seq_along(lines)) {
    line <- lines[i]
    if (substr(line, 1, 1) %in% c("@", "*")) {
      header <- if (startsWith(line, "@C") && grepl("ICBL", line, fixed = TRUE) && grepl("SH2O", line, fixed = TRUE)) line
      level <- NA_integer_
    } else if (!is.null(header) && grepl("^ *[0-9]+ *$", substr(line, 1, 2))) {
      number <- as.integer(substr(line, 1, 2))
      if (is.na(level) || number != level) { level <- number; top <- 0 }
      bottom <- .isw_column(line, header, "ICBL")
      if (bottom > top) {
        rows[[length(rows) + 1L]] <- list(index = i, level = level, header = header, top = top, bottom = bottom)
        top <- bottom
      }
    }
  }
  rows
}

# Rewrite every SH2O value. `fraction` is one number, or one per level.
set_initial_soil_water <- function(lines, sol_path, fraction) {
  fraction <- as.numeric(unlist(fraction))
  if (!length(fraction) || anyNA(fraction) || any(fraction < 0 | fraction > 1))
    stop("initial_soil_water_fraction must lie between 0 and 1")
  layers <- read_water_limits(sol_path)
  for (row in .isw_rows(lines)) {
    if (length(fraction) > 1 && row$level > length(fraction))
      stop("No initial_soil_water_fraction for level ", row$level)
    limits <- limits_between(layers, row$top, row$bottom)
    water <- limits[[1]] + fraction[if (length(fraction) > 1) row$level else 1L] * (limits[[2]] - limits[[1]])
    end <- regexpr("SH2O", row$header, fixed = TRUE)[[1]] + 3L
    line <- lines[row$index]
    lines[row$index] <- paste0(substr(line, 1, end - 6L), sprintf("%6.3f", water), substring(line, end + 1L))
  }
  lines
}

# Available-water fraction of each initial-condition level on its own soil.
initial_water_fractions <- function(lines, sol_path) {
  layers <- read_water_limits(sol_path)
  rows <- do.call(rbind, lapply(.isw_rows(lines), function(row) {
    water <- .isw_column(lines[row$index], row$header, "SH2O")
    if (is.na(water) || water < 0) return(NULL)
    limits <- limits_between(layers, row$top, row$bottom); depth <- row$bottom - row$top
    data.frame(level = row$level, held = depth * (water - limits[[1]]), room = depth * (limits[[2]] - limits[[1]]))
  }))
  levels <- sort(unique(rows$level))
  if (!length(levels) || !identical(as.integer(levels), seq_along(levels)))
    stop("Initial-condition levels must be numbered 1, 2, ... and hold SH2O values")
  vapply(levels, function(k) {
    r <- rows[rows$level == k, ]; min(1, max(0, sum(r$held) / sum(r$room)))
  }, numeric(1))
}
