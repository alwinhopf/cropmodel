# Centralized executable discovery helpers for DSSAT workflows.

.is_executable_file <- function(path) {
  if (is.null(path) || !nzchar(path)) return(FALSE)
  if (!file.exists(path) || dir.exists(path)) return(FALSE)
  if (.Platform$OS.type == "windows") return(TRUE)
  file.access(path, 1L) == 0L
}

.resolve_candidate <- function(candidate) {
  if (is.null(candidate) || !length(candidate)) return(NULL)
  cand <- trimws(as.character(candidate)[1])
  if (!nzchar(cand)) return(NULL)

  # Check if candidate has directory components or exists directly
  has_dir <- grepl("[/\\\\]", cand)
  expanded <- path.expand(cand)

  if (has_dir || file.exists(expanded)) {
    if (.is_executable_file(expanded)) {
      return(normalizePath(expanded, winslash = "/", mustWork = FALSE))
    }
    if (.Platform$OS.type == "windows") {
      for (ext in c(".exe", ".cmd", ".bat")) {
        with_ext <- paste0(expanded, ext)
        if (.is_executable_file(with_ext)) {
          return(normalizePath(with_ext, winslash = "/", mustWork = FALSE))
        }
      }
    }
  }

  # Check via Sys.which
  found <- Sys.which(cand)
  if (nzchar(found) && .is_executable_file(found)) {
    return(normalizePath(found, winslash = "/", mustWork = FALSE))
  }

  if (.Platform$OS.type == "windows" && !grepl("\\.(exe|cmd|bat)$", cand, ignore.case = TRUE)) {
    for (ext in c(".exe", ".cmd", ".bat")) {
      found <- Sys.which(paste0(cand, ext))
      if (nzchar(found) && .is_executable_file(found)) {
        return(normalizePath(found, winslash = "/", mustWork = FALSE))
      }
    }
  }

  NULL
}

#' Find Rscript executable
#'
#' @param explicit Optional explicit path to check first.
#' @return Absolute path to Rscript if found, NULL otherwise.
#' @export
find_rscript <- function(explicit = NULL) {
  if (!is.null(explicit) && nzchar(trimws(as.character(explicit)[1]))) {
    return(.resolve_candidate(explicit))
  }

  env_val <- Sys.getenv("RSCRIPT", unset = "")
  if (nzchar(env_val)) {
    resolved <- .resolve_candidate(env_val)
    if (!is.null(resolved)) return(resolved)
  }

  r_home_bin <- file.path(R.home("bin"), if (.Platform$OS.type == "windows") "Rscript.exe" else "Rscript")
  if (.is_executable_file(r_home_bin)) {
    return(normalizePath(r_home_bin, winslash = "/", mustWork = FALSE))
  }

  for (cand in c("Rscript", "Rscript.exe")) {
    resolved <- .resolve_candidate(cand)
    if (!is.null(resolved)) return(resolved)
  }

  candidates <- if (Sys.info()["sysname"] == "Darwin") {
    c("/usr/local/bin/Rscript", "/opt/homebrew/bin/Rscript",
      "/Library/Frameworks/R.framework/Resources/bin/Rscript")
  } else if (.Platform$OS.type == "windows") {
    c("C:/Program Files/R/R-4.3.0/bin/Rscript.exe",
      "C:/Program Files/R/R-4.3.1/bin/Rscript.exe",
      "C:/Program Files/R/R-4.3.2/bin/Rscript.exe",
      "C:/Program Files/R/R-4.3.3/bin/Rscript.exe")
  } else {
    c("/usr/bin/Rscript", "/usr/local/bin/Rscript")
  }

  for (loc in candidates) {
    if (.is_executable_file(loc)) {
      return(normalizePath(loc, winslash = "/", mustWork = FALSE))
    }
  }

  NULL
}

#' Find DSSAT CSM executable
#'
#' Finds the Fortran version (e.g. `dscsm048`) and its Rust version (`dssat-csm`).
#' Where a folder or the PATH holds both, the Fortran version is used; name the
#' other one with `explicit` or the environment variable `DSSAT_EXE`.
#'
#' @param explicit Optional explicit path to check first.
#' @return Absolute path to DSSAT executable if found, NULL otherwise.
#' @export
find_dssat <- function(explicit = NULL) {
  if (!is.null(explicit) && nzchar(trimws(as.character(explicit)[1]))) {
    return(.resolve_candidate(explicit))
  }

  env_val <- Sys.getenv("DSSAT_EXE", unset = "")
  if (nzchar(env_val)) {
    resolved <- .resolve_candidate(env_val)
    if (!is.null(resolved)) return(resolved)
  }

  binary_names <- c("dscsm048", "dscsm048.exe", "dscsm047", "dscsm047.exe",
                    "dscsm046", "dscsm046.exe", "dscsm045", "dscsm045.exe",
                    "dscsm", "dscsm.exe", "dssat-csm", "dssat-csm.exe")

  for (env_key in c("DSSAT_HOME", "DSSAT_DIR")) {
    env_dir <- Sys.getenv(env_key, unset = "")
    if (nzchar(env_dir) && dir.exists(env_dir)) {
      for (name in binary_names) {
        cand <- file.path(env_dir, name)
        if (.is_executable_file(cand)) {
          return(normalizePath(cand, winslash = "/", mustWork = FALSE))
        }
      }
    }
  }

  for (name in binary_names) {
    resolved <- .resolve_candidate(name)
    if (!is.null(resolved)) return(resolved)
  }

  search_dirs <- if (.Platform$OS.type == "windows") {
    c("C:/DSSAT48", "C:/DSSAT47", "C:/DSSAT46", "C:/dssat48")
  } else {
    c("/opt/dssat48", "/usr/local/dssat48", path.expand("~/DSSAT48"), path.expand("~/dssat48"))
  }

  for (sdir in search_dirs) {
    if (dir.exists(sdir)) {
      for (name in binary_names) {
        cand <- file.path(sdir, name)
        if (.is_executable_file(cand)) {
          return(normalizePath(cand, winslash = "/", mustWork = FALSE))
        }
      }
    }
  }

  NULL
}

#' Find MPI runner executable
#'
#' @param explicit Optional explicit path to check first.
#' @return Absolute path to MPI runner if found, NULL otherwise.
#' @export
find_mpi_runner <- function(explicit = NULL) {
  if (!is.null(explicit) && nzchar(trimws(as.character(explicit)[1]))) {
    return(.resolve_candidate(explicit))
  }

  for (env_key in c("MPIEXEC", "MPIRUN")) {
    env_val <- Sys.getenv(env_key, unset = "")
    if (nzchar(env_val)) {
      resolved <- .resolve_candidate(env_val)
      if (!is.null(resolved)) return(resolved)
    }
  }

  for (cand in c("mpiexec", "mpiexec.exe", "mpirun", "mpirun.exe", "srun")) {
    resolved <- .resolve_candidate(cand)
    if (!is.null(resolved)) return(resolved)
  }

  NULL
}

#' Find Python executable
#'
#' @param explicit Optional explicit path to check first.
#' @return Absolute path to Python executable if found, NULL otherwise.
#' @export
find_python <- function(explicit = NULL) {
  if (!is.null(explicit) && nzchar(trimws(as.character(explicit)[1]))) {
    return(.resolve_candidate(explicit))
  }

  for (env_key in c("CROPMODEL_PYTHON", "PYTHON", "RETICULATE_PYTHON")) {
    env_val <- Sys.getenv(env_key, unset = "")
    if (nzchar(env_val)) {
      resolved <- .resolve_candidate(env_val)
      if (!is.null(resolved)) return(resolved)
    }
  }

  for (cand in c("python3", "python3.exe", "python", "python.exe")) {
    resolved <- .resolve_candidate(cand)
    if (!is.null(resolved)) return(resolved)
  }

  NULL
}

#' Tell whether a DSSAT executable is the Rust version
#'
#' Looks for the usage text of `dssat-csm` in the file, whatever its name; the
#' program is not run.
#'
#' @param exe Path to the DSSAT executable.
#' @return TRUE or FALSE.
#' @export
is_dssat_rust <- function(exe) {
  exe <- as.character(exe)[1]
  if (is.na(exe) || !file.exists(exe) || dir.exists(exe)) return(FALSE)
  bytes <- tryCatch(readBin(exe, "raw", file.size(exe)), error = function(e) raw())
  length(grepRaw("usage: dssat-csm [MODEL]", bytes, fixed = TRUE)) > 0L
}

#' Environment variables that make a DSSAT run use an installation folder
#'
#' The Fortran version finds its folders in the DSSATPRO file and ignores these.
#' The Rust version needs no DSSATPRO file: it uses `DSSAT_ROOT`. Empty when `root`
#' is no DSSAT folder (one with `Genotype`), so the program's own search applies.
#'
#' @param root DSSAT installation folder, or NULL.
#' @return Named character vector.
#' @export
dssat_environment <- function(root) {
  none <- stats::setNames(character(), character())
  if (is.null(root) || !length(root) || is.na(root[1]) || !nzchar(trimws(as.character(root)[1]))) return(none)
  folder <- normalizePath(path.expand(as.character(root)[1]), winslash = "/", mustWork = FALSE)
  if (dir.exists(file.path(folder, "Genotype"))) c(DSSAT_ROOT = folder) else none
}

#' Environment variables in use that change results of the Rust version
#'
#' For provenance: `DSSAT_RELEASE`, `DSSAT_METHANE` and `DSSAT_FMOPT`, and the
#' folders `DSSAT_ROOT` and `DSSAT_HOME` unless the run gets its folder from
#' `root`. Unset ones are left out.
#'
#' @param root DSSAT installation folder that the run gets, or NULL.
#' @return Named character vector.
#' @export
dssat_settings <- function(root = NULL) {
  names <- c("DSSAT_RELEASE", "DSSAT_METHANE", "DSSAT_FMOPT")
  if (!length(dssat_environment(root))) names <- c(names, "DSSAT_ROOT", "DSSAT_HOME")
  values <- Sys.getenv(names, names = TRUE)
  values[nzchar(values)]
}

#' Explain why DSSAT cannot hold an installation path
#'
#' DSSAT reads 80 columns per line of its DSSATPRO file. Longer folders are cut
#' off, and so are the crop models named at the end of a line. It also reads 13
#' characters behind each folder of an 80-character variable, which stops builds
#' that check array bounds (DSSAT's own CMake build does) with an unrelated
#' Fortran error. An installation folder of up to 51 characters avoids all of
#' this. The file in `run_dir` counts first, then the one beside `exe`. The Rust
#' version has none of these limits, so there is never an issue with it.
#'
#' @param exe Path to the DSSAT executable.
#' @param run_dir Optional run folder.
#' @return A message, or NULL when no problem is found.
#' @export
dssat_path_issue <- function(exe, run_dir = NULL) {
  if (is_dssat_rust(exe)) return(NULL)
  home <- dirname(normalizePath(as.character(exe)[1], winslash = "/", mustWork = FALSE))
  name <- if (.Platform$OS.type == "windows") "DSSATPRO.V48" else "DSSATPRO.L48"
  local <- !is.null(run_dir) && file.exists(file.path(run_dir, name))
  profile <- file.path(if (local) run_dir else home, name)
  if (!file.exists(profile)) return(NULL)
  advice <- "Install DSSAT in a shorter path."
  if (!local && nchar(home) > 89L)
    return(sprintf("DSSAT cannot open %s in %s: it keeps 89 of these %d characters. %s", name, home, nchar(home), advice))
  # Genotype, pest, standard data, soil and weather folders.
  pattern <- "^(CRD|PSD|STD|SLD|WED)(\\s+)(//|[A-Za-z]:)?(\\s*)(\\S.*?)\\s*$"
  lines <- readLines(profile, warn = FALSE, encoding = "UTF-8")
  for (entry in regmatches(lines, regexec(pattern, lines, perl = TRUE))) {
    if (!length(entry)) next
    drive <- entry[4]
    folder <- sub("[/\\\\]+$", "", entry[6])
    start <- sum(nchar(entry[2:5]))
    where <- sprintf("%s%s (%s in %s)", if (drive == "//") "" else drive, folder, entry[2], profile)
    if (grepl("\\s", folder))
      return(sprintf("DSSAT cannot use %s: it stops reading a folder at the first space. Use a path without spaces.", where))
    if (start + nchar(folder) > 80L)
      return(sprintf("DSSAT cannot use %s: it keeps %d characters of a folder and this one has %d. %s",
                     where, 80L - start, nchar(folder), advice))
    if (nchar(drive) + nchar(folder) > 66L)
      return(sprintf(paste("DSSAT may stop with an array error at %s: builds that check array bounds",
                           "need at most %d characters and this folder has %d. %s"),
                     where, 66L - nchar(drive), nchar(folder), advice))
  }
  cut <- substr(lines[grepl("^M\\w\\w\\s", lines) & nchar(trimws(lines, "right")) > 80L], 2L, 3L)
  if (length(cut))
    return(sprintf(paste("DSSAT may not find the default model for %d crop(s) such as %s in %s:",
                         "it reads 80 columns of a line and the model name ends beyond that. %s"),
                   length(cut), cut[1], profile, advice))
  NULL
}
