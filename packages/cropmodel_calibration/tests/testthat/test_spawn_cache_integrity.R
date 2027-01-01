test_that("spawn provenance changes for every simulation input", {
  root <- tempfile(); dir.create(root)
  paths <- list(root = root, soil = file.path(root, "Soil"),
                weather = file.path(root, "Weather"), genotype = file.path(root, "Genotype"))
  for (p in paths[-1]) dir.create(p)
  crop <- list(code = "MZ", genotype_stem = "MZCER048", model = "MZCER048")
  files <- c(file.path(root, "E1.MZX"), file.path(root, "fake.exe"),
             file.path(root, "DSSATPRO.V48"), file.path(root, "E1.MZA"),
             file.path(paths$genotype, paste0(crop$genotype_stem, c(".CUL", ".ECO", ".SPE"))),
             file.path(paths$soil, "CUSTOM.SOL"), file.path(paths$weather, "SECOND.WTH"))
  for (p in files) writeLines("original", p)
  cfg <- list()
  provenance <- function() .spawn_provenance(cfg, crop, list(), files[1],
                                            paths$genotype, paths, files[2], 1L, list())
  baseline <- provenance()
  for (p in files) {
    writeLines("modified", p)
    expect_false(identical(baseline, provenance()), info = p)
    writeLines("original", p)
  }
  cfg[["_planting_dates"]] <- list(E1 = "2001-04-01")
  expect_false(identical(baseline, provenance()))
  cfg <- list()
  crop$model <- "OTHER"
  expect_false(identical(baseline, provenance()))
})

test_that("spawn provenance tracks settings of the Rust version", {
  # The same is checked in tests/test_spawn_provenance_integrity.py.
  names <- c("DSSAT_RELEASE", "DSSAT_METHANE", "DSSAT_FMOPT", "DSSAT_ROOT", "DSSAT_HOME")
  old <- Sys.getenv(names, unset = NA, names = TRUE)
  on.exit({
    Sys.unsetenv(names)
    if (any(!is.na(old))) do.call(Sys.setenv, as.list(old[!is.na(old)]))
  }, add = TRUE)
  Sys.unsetenv(names)
  root <- tempfile(); dir.create(root)
  paths <- list(root = root, genotype = file.path(root, "Genotype"))
  dir.create(paths$genotype)
  filex <- file.path(root, "E1.MZX"); writeLines("*EXP.DETAILS", filex)
  provenance <- function() .spawn_provenance(list(), list(code = "MZ", genotype_stem = "MZCER048"), list(), filex,
                                            paths$genotype, paths, filex, 1L, list())
  before <- provenance()
  # Every run gets its folder from the config, so this variable has no effect.
  Sys.setenv(DSSAT_ROOT = "/other")
  expect_identical(provenance(), before)
  Sys.setenv(DSSAT_RELEASE = "4.8.6.4")
  expect_false(identical(provenance(), before))
})

test_that("the native run gives the Rust version its installation folder", {
  run <- tempfile("run"); dir.create(run)
  old <- Sys.getenv("DSSAT_ROOT", unset = NA)
  on.exit({
    if (is.na(old)) Sys.unsetenv("DSSAT_ROOT") else Sys.setenv(DSSAT_ROOT = old)
    unlink(run, recursive = TRUE)
  }, add = TRUE)
  run <- normalizePath(run, winslash = "/")
  windows <- .Platform$OS.type == "windows"
  exe <- file.path(run, if (windows) "fake_dssat.bat" else "fake_dssat")
  writeLines(if (windows) c("@echo off", "echo %DSSAT_ROOT%> root.txt") else
    c("#!/bin/sh", "echo \"$DSSAT_ROOT\" > root.txt"), exe)
  Sys.chmod(exe, "0755")
  dir.create(file.path(run, "install", "Genotype"), recursive = TRUE)
  Sys.setenv(DSSAT_ROOT = "other")
  expect_equal(.run_native_dssat(run, exe, "CRGRO048", 10, file.path(run, "install")), "")
  expect_equal(trimws(readLines(file.path(run, "root.txt"))), file.path(run, "install"))
  expect_equal(Sys.getenv("DSSAT_ROOT"), "other")
})

test_that("spawn cache requires successful complete output and matching manifest", {
  root <- tempfile(); dir.create(root)
  paths <- list(root = root, soil = file.path(root, "Soil"),
                weather = file.path(root, "Weather"), genotype = file.path(root, "Genotype"))
  for (p in paths[-1]) dir.create(p)
  filex <- file.path(root, "E1.MZX")
  writeLines(c("*TREATMENTS", "@N R O C TNAME", " 1 1 1 0 first", "*CULTIVARS"), filex)
  exe <- file.path(root, "fake.exe"); writeLines("fake", exe)
  cfg <- list(source = list(hemp_dir = root), calibrator = list(cache_spawns = TRUE))
  crop <- list(code = "MZ", genotype_stem = "MZCER048", filex_ext = "MZX", model = "MZCER048")
  env <- new.env(parent = environment(spawn_and_run))
  env$resolve_dssat_paths <- function(cfg) paths
  env$.execution_backend <- function(cfg) "native"
  calls <- 0L; fail <- FALSE; complete <- TRUE
  env$.run_native_dssat <- function(run_dir, ...) {
    calls <<- calls + 1L
    if (fail) return("injected failure")
    writeLines("new output", file.path(run_dir, "PlantGro.OUT"))
    ""
  }
  env$.collect_core_outputs <- function(...) list(
    plantgro = if (complete) data.frame(treatment = 1L, LAID = 2) else data.frame(),
    evaluate = data.frame())
  spawn <- spawn_and_run; environment(spawn) <- env
  run <- function() spawn(list(x = 1), "E1", cfg, crop,
                           list(list(name = "x", group = "unused")),
                           file.path(root, "runs"), exe = exe)
  first <- run()
  expect_equal(first$status, "success")
  expect_equal(run()$status, "cached")
  expect_equal(calls, 1L)
  writeLines("weather change", file.path(paths$weather, "NEW.WTH"))
  second <- run()
  expect_equal(second$status, "success")
  expect_false(identical(first$run_dir, second$run_dir))
  expect_equal(calls, 2L)
  complete <- FALSE
  expect_equal(run()$status, "error")
  expect_false(file.exists(file.path(second$run_dir, "spawn_manifest.rds")))
  complete <- TRUE
  expect_equal(run()$status, "success")
  cfg$calibrator$cache_spawns <- FALSE; fail <- TRUE
  expect_equal(run()$status, "error")
  expect_false(file.exists(file.path(second$run_dir, "spawn_manifest.rds")))
  expect_false(file.exists(file.path(second$run_dir, "PlantGro.OUT")))
  cfg$calibrator$cache_spawns <- TRUE; fail <- FALSE
  expect_equal(run()$status, "success")
})

test_that("cache completeness fails closed", {
  expect_false(.spawn_outputs_complete(data.frame(), 1L))
  expect_false(.spawn_outputs_complete(data.frame(LAID = 1), 1L))
  expect_false(.spawn_outputs_complete(data.frame(treatment = 1L), c(1L, 2L)))
  expect_false(.spawn_outputs_complete(data.frame(treatment = c(1L, 2L)), 1L))
  expect_true(.spawn_outputs_complete(data.frame(treatment = c(2L, 1L)), c(1L, 2L)))
})
