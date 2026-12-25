test_that("discovery helpers return expected paths or NULL", {
  expect_null(find_rscript("non_existent_binary_xyz_12345"))
  expect_null(find_dssat("non_existent_binary_xyz_12345"))
  expect_null(find_mpi_runner("non_existent_binary_xyz_12345"))

  # find_rscript should find the running Rscript
  rscript <- find_rscript()
  if (nzchar(Sys.which("Rscript"))) {
    expect_false(is.null(rscript))
    expect_true(file.exists(rscript))
  }

  # Environment variable overrides
  temp_file <- tempfile("fake_dssat")
  writeLines("#!/bin/sh\nexit 0", temp_file)
  Sys.chmod(temp_file, "0755")
  on.exit(unlink(temp_file), add = TRUE)

  withr_available <- requireNamespace("withr", quietly = TRUE)
  if (withr_available) {
    withr::with_envvar(c(DSSAT_EXE = temp_file), {
      found <- find_dssat()
      expect_equal(normalizePath(found, winslash = "/", mustWork = FALSE),
                   normalizePath(temp_file, winslash = "/", mustWork = FALSE))
    })
  }
})

test_that("DSSAT path limits match Python", {
  # The same limits are checked in tests/test_discovery.py.
  home <- tempfile("d"); run <- file.path(home, "run")
  dir.create(run, recursive = TRUE)
  on.exit(unlink(home, recursive = TRUE), add = TRUE)
  profile <- if (.Platform$OS.type == "windows") "DSSATPRO.V48" else "DSSATPRO.L48"
  exe <- file.path(home, "dscsm048")
  expect_null(dssat_path_issue(exe))
  issue <- function(length) {
    folder <- paste0("/", strrep("x", length - 1L))
    writeLines(c("*** DSSAT PROFILE ***", paste0("DDB // ", folder, folder), paste("CRD //", folder)), file.path(run, profile))
    dssat_path_issue(exe, run)
  }
  expect_null(issue(64))
  expect_match(issue(65), "need at most 64 characters and this folder has 65", fixed = TRUE)
  expect_match(issue(73), "need at most 64 characters and this folder has 73", fixed = TRUE)
  expect_match(issue(74), "keeps 73 characters of a folder and this one has 74", fixed = TRUE)
  model <- function(length) paste0("MMZ // /", strrep("x", length - 1L), " dscsm048 MZCER048")
  writeLines(model(55), file.path(run, profile))
  expect_null(dssat_path_issue(exe, run))
  writeLines(model(56), file.path(run, profile))
  expect_match(dssat_path_issue(exe, run), "1 crop(s) such as MZ", fixed = TRUE)
  writeLines("STD // /data/my models/DSSAT48/StandardData", file.path(run, profile))
  expect_match(dssat_path_issue(exe, run), "first space")
  writeLines(paste0("WED C: \\", strrep("x", 64), "\\"), file.path(run, profile))
  expect_match(dssat_path_issue(exe, run), "at C:\\x", fixed = TRUE)
  # DSSAT opens a profile in the run folder by name, so its length does not count.
  long <- file.path(home, strrep("h", 90)); dir.create(long)
  writeLines("STD // /short", file.path(long, profile))
  expect_match(dssat_path_issue(file.path(long, "dscsm048")), "keeps 89")
  expect_null(dssat_path_issue(file.path(long, "dscsm048"), long))
})
