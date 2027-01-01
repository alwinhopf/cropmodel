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

# Environment variables for one test, without a further package.
with_environment <- function(values, code) {
  old <- Sys.getenv(names(values), unset = NA, names = TRUE)
  on.exit({
    if (any(!is.na(old))) do.call(Sys.setenv, as.list(old[!is.na(old)]))
    Sys.unsetenv(names(old)[is.na(old)])
  })
  set <- values[!is.na(values)]
  if (length(set)) do.call(Sys.setenv, as.list(set))
  Sys.unsetenv(names(values)[is.na(values)])
  force(code)
}

test_that("the Rust version is found after the Fortran version and has no path limits", {
  # The same is checked in tests/test_discovery.py.
  home <- normalizePath(tempfile("rust"), winslash = "/", mustWork = FALSE)
  dir.create(home)
  home <- normalizePath(home, winslash = "/")
  on.exit(unlink(home, recursive = TRUE), add = TRUE)
  fake <- function(name, content = "#!/bin/sh") {
    path <- file.path(home, paste0(name, if (.Platform$OS.type == "windows") ".exe" else ""))
    writeLines(content, path)
    Sys.chmod(path, "0755")
    path
  }
  with_environment(c(DSSAT_EXE = NA, DSSAT_HOME = NA, DSSAT_DIR = home), {
    rust <- fake("dssat-csm")
    expect_equal(find_dssat(), rust)
    fortran <- fake("dscsm048")
    expect_equal(find_dssat(), fortran)
    expect_equal(find_dssat(rust), rust)
  })
  renamed <- fake("dscsm049", "usage: dssat-csm [MODEL] RUNMODE")
  profile <- if (.Platform$OS.type == "windows") "DSSATPRO.V48" else "DSSATPRO.L48"
  writeLines("STD // /data/my models/StandardData", file.path(home, profile))
  expect_false(is_dssat_rust(fortran))
  expect_match(dssat_path_issue(fortran), "first space")
  expect_true(is_dssat_rust(renamed))
  expect_null(dssat_path_issue(renamed))
  expect_false(is_dssat_rust(file.path(home, "missing")))
  expect_false(is_dssat_rust(home))
})

test_that("DSSAT environment and settings match Python", {
  home <- tempfile("root")
  dir.create(home)
  home <- normalizePath(home, winslash = "/")
  on.exit(unlink(home, recursive = TRUE), add = TRUE)
  with_environment(c(DSSAT_RELEASE = NA, DSSAT_METHANE = NA, DSSAT_FMOPT = NA, DSSAT_ROOT = NA, DSSAT_HOME = NA), {
    for (root in list(NULL, "", NA, home)) expect_length(dssat_environment(root), 0L)
    expect_length(dssat_settings(), 0L)
    dir.create(file.path(home, "Genotype"))
    expect_equal(dssat_environment(home), c(DSSAT_ROOT = home))
    Sys.setenv(DSSAT_RELEASE = "4.8.6.4", DSSAT_ROOT = "/other")
    expect_equal(dssat_settings(), c(DSSAT_RELEASE = "4.8.6.4", DSSAT_ROOT = "/other"))
    # The folder that is given to the run wins, so the other one has no effect.
    expect_equal(dssat_settings(home), c(DSSAT_RELEASE = "4.8.6.4"))
  })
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
