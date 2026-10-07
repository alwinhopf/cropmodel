make_apsim_parameter <- function() list(
  group = "model_parameter", name = "rate", active = TRUE,
  min = 1, max = 3, start = 1, apsim_path = "[Mock].Rate"
)

test_that("unknown platforms fail without falling back to DSSAT", {
  expect_error(get_model_adapter("unsupported"), "Unsupported model platform")
})

test_that("the extension uses the shared core entry point", {
  expect_identical(cropmodelcalibration::calibrate, cropmodelcalibration::calibrate)
  expect_identical(cropmodelcalibration::calibrate_fixed_design,
                   cropmodelcalibration::calibrate_fixed_design)
})

make_apsim_observations <- function() data.frame(
  exp_id = c("E1", "E1"), treatment = c(1L, 1L),
  variable = c("LAI", "Yield"), kind = c("timeseries", "scalar"),
  date = as.Date(c("2000-01-02", NA)), value = c(4, 20),
  sigma = c(0.2, 1), weight = c(1, 1), stringsAsFactors = FALSE
)

make_fake_models <- function(path) {
  writeLines(c(
    "#!/usr/bin/env Rscript",
    "args <- commandArgs(trailingOnly = TRUE)",
    "command_path <- args[match('--apply', args) + 1L]",
    "text <- readLines(command_path, warn = FALSE)",
    "candidate <- sub('^save ', '', grep('^save ', text, value = TRUE)[1])",
    "writeLines('{\"fake\": true}', candidate)",
    "rate <- as.numeric(sub('^\\\\[Mock\\\\]\\\\.Rate=', '', grep('^\\\\[Mock\\\\]\\\\.Rate=', text, value = TRUE)[1]))",
    "write.csv(data.frame(Date = c('2000-01-01', '2000-01-02'), LAI = c(rate, 2 * rate)), paste0(tools::file_path_sans_ext(candidate), '.Daily.csv'), row.names = FALSE, quote = FALSE)",
    "write.csv(data.frame(Yield = 10 * rate), paste0(tools::file_path_sans_ext(candidate), '.Final.csv'), row.names = FALSE, quote = FALSE)"
  ), path, useBytes = TRUE)
  Sys.chmod(path, mode = "0755")
  path
}

make_apsim_cfg <- function(root) {
  model <- file.path(root, "base.apsimx")
  writeLines('{"Name":"fake"}', model)
  executable <- make_fake_models(file.path(root, "Models"))
  # R ships Rscript.exe on Windows; resolve the actual interpreter before launch.
  rscript <- normalizePath(Sys.which("Rscript"), mustWork = TRUE)
  list(
    `_config_path` = file.path(root, "config.yaml"),
    model = list(platform = "apsim_ng"),
    apsim = list(
      executable = rscript,
      command = list(rscript, "--vanilla", executable),
      experiments = list(E1 = list(file = model, units = list(1L))),
      reports = list(
        timeseries = list(table = "Daily", date_column = "Date"),
        scalar = list(table = "Final")
      )
    ),
    calibrator = list(name = "apsim-test", workdir = file.path(root, "work"),
                      results_dir = file.path(root, "results"),
                      figures_dir = file.path(root, "figures"), num_cores = 1L,
                      cache_spawns = TRUE, cache_evaluations = FALSE,
                      keep_run_dirs = TRUE, seed = 42L),
    execution = list(backend = "native"),
    source = list(table = make_apsim_observations()), experiments = list("E1"),
    engine = list(timeseries_outputs = list(LAI = "LAI"),
                  scalar_outputs = list(grain_yield = "Yield")),
    parameters = list(model_parameter = list(rate = make_apsim_parameter())),
    objective = list(weighting = "sigma", weights = list(), error_model = list(),
                     likelihood = list(type = "gaussian"),
                     missing_simulation_policy = "reject"),
    method = list(preset = "C", sample = list(engine = "grid", n = 2L),
                  bayesian = list(engine = "glue", behavioural_quantile = 0.5),
                  validation = list(scheme = "none")),
    gating = list(cultivar = "free", ecotype = "gated", species = "blocked")
  )
}

test_that("APSIM command rendering matches Python contract", {
  root <- tempdir()
  text <- render_apsim_commands(file.path(root, "base.apsimx"),
                                file.path(root, "candidate.apsimx"),
                                list(rate = 2.25), list(make_apsim_parameter()), "E1")
  expect_equal(strsplit(text, "\n", fixed = TRUE)[[1]], c(
    paste("load", .apsim_command_path(file.path(root, "base.apsimx"))),
    "[Mock].Rate=2.25",
    paste("save", .apsim_command_path(file.path(root, "candidate.apsimx"))), "run"
  ))
})

test_that("APSIM fixed overrides precede calibrated values", {
  root <- tempdir()
  text <- render_apsim_commands(
    file.path(root, "base.apsimx"), file.path(root, "candidate.apsimx"),
    list(rate = 2.25), list(make_apsim_parameter()), "E1",
    list("[Weather].FileName" = "/data/Dalby.met", "[Mock].Enabled" = TRUE)
  )
  lines <- strsplit(text, "\n", fixed = TRUE)[[1]]
  expect_equal(lines[2:4], c("[Weather].FileName=/data/Dalby.met",
                             "[Mock].Enabled=true", "[Mock].Rate=2.25"))
})

test_that("APSIM command paths are safe for R macOS temp directories", {
  skip_on_os("windows")
  text <- render_apsim_commands("/var/tmp//base.apsimx", "/var/tmp//candidate.apsimx",
                                list(rate = 2), list(make_apsim_parameter()), "E1")
  expect_equal(strsplit(text, "\n", fixed = TRUE)[[1]][c(1, 3)],
               c("load /var/tmp/base.apsimx", "save /var/tmp/candidate.apsimx"))
})

test_that("APSIM reports normalize variables and unit conversions", {
  root <- tempfile("apsim-report-"); dir.create(root)
  write.csv(data.frame(Date = "2000-01-01", LAI = 2),
            file.path(root, "candidate.Daily.csv"), row.names = FALSE)
  write.csv(data.frame(Yield = 2), file.path(root, "candidate.Final.csv"), row.names = FALSE)
  cfg <- list(
    engine = list(timeseries_outputs = list(LAI = "LAI"),
                  scalar_outputs = list(grain_yield = "Yield")),
    apsim = list(reports = list(
      timeseries = list(table = "Daily", date_column = "Date"),
      scalar = list(table = "Final", scale = list(Yield = 10),
                    units = list(Yield = "kg/ha"))
    ))
  )
  parsed <- parse_apsim_reports(root, "candidate", cfg, "E1", 1L)
  expect_equal(parsed$simulated$variable, c("LAI", "Yield"))
  expect_equal(parsed$simulated$value, c(2, 20))
  expect_equal(parsed$simulated$unit[2], "kg/ha")
})

test_that("neutral objective scores APSIM output", {
  cfg <- list(model = list(platform = "apsim_ng"),
              engine = list(timeseries_outputs = list(LAI = "LAI"),
                            scalar_outputs = list(grain_yield = "Yield")),
              objective = list(weighting = "sigma", weights = list(), error_model = list()))
  simulated <- data.frame(
    exp_id = c("E1", "E1"), treatment = c(1L, 1L), variable = c("LAI", "Yield"),
    kind = c("timeseries", "scalar"), date = as.Date(c("2000-01-02", NA)),
    value = c(4, 20), unit = c("", "kg/ha"), stringsAsFactors = FALSE
  )
  result <- spawn_result("success", ".", list(), simulated = simulated)
  residuals <- build_residuals(list(E1 = result), make_apsim_observations(), cfg)
  expect_equal(residuals$resid, c(0, 0))
  expect_equal(score(list(E1 = result), make_apsim_observations(), cfg)$score, 0)
})

test_that("APSIM spawn executes a real subprocess and reuses cache", {
  root <- tempfile("apsim-spawn-"); dir.create(root)
  cfg <- make_apsim_cfg(root)
  args <- list(exp_id = "E1", cfg = cfg, crop = list(platform = "apsim_ng"),
               param_specs = list(make_apsim_parameter()),
               run_root = cfg$calibrator$workdir, treatments = 1L,
               exe = cfg$apsim$executable)
  first <- do.call(spawn_and_run_apsim, c(list(theta = list(rate = 2)), args))
  second <- do.call(spawn_and_run_apsim, c(list(theta = list(rate = 2)), args))
  expect_equal(first$status, "success")
  expect_equal(second$status, "cached")
  expect_equal(sort(unique(first$simulated$variable)), c("LAI", "Yield"))
  expect_equal(readLines(file.path(first$run_dir, "commands.txt"), n = 1),
               paste("load", .apsim_command_path(file.path(first$run_dir, "candidate.apsimx"))))
})

test_that("APSIM evaluate_design selects the matching candidate end to end", {
  root <- tempfile("apsim-design-"); dir.create(root)
  cfg <- make_apsim_cfg(root)
  design <- data.frame(rate = c(1, 2, 3))
  evaluated <- evaluate_design(cfg, design, progress = FALSE)
  best <- evaluated$design[which.min(as.numeric(evaluated$design$score)), , drop = FALSE]
  expect_equal(as.numeric(best$rate), 2)
  expect_equal(as.numeric(best$score), 0)
})

test_that("spawn_results_for uses the selected APSIM adapter", {
  root <- tempfile("apsim-results-"); dir.create(root)
  cfg <- make_apsim_cfg(root)
  results <- spawn_results_for(cfg, list(rate = 2))
  expect_equal(results$E1$status, "success")
  expect_equal(sort(unique(results$E1$simulated$variable)), c("LAI", "Yield"))
})


testthat::test_that("native macOS app layout is discovered", {
  executable <- tempfile("Models")
  file.create(executable)
  on.exit(unlink(executable))
  resolver <- resolve_apsim_executable
  env <- new.env(parent = environment(resolver))
  env$Sys.which <- function(...) ""
  env$Sys.getenv <- function(..., unset = "") ""
  env$Sys.glob <- function(pattern) {
    if (identical(pattern, "/Applications/APSIM*.app/Contents/Resources/bin/Models"))
      executable else character()
  }
  environment(resolver) <- env
  testthat::expect_equal(resolver(list()), normalizePath(executable))
})

test_that("standard calibration and evaluation cache use the APSIM adapter", {
  skip_on_os("windows")
  root <- tempfile("apsim-calibration-"); dir.create(root)
  cfg <- make_apsim_cfg(root)
  cfg$method$sample$n <- 3L
  cfg$calibrator$cache_evaluations <- TRUE
  fitted <- cropmodelcalibration::calibrate(cfg, progress = FALSE)
  expect_equal(as.numeric(fitted$best_theta$rate), 2)
  expect_equal(fitted$best$score, 0)
  before <- evaluate_thetas(cfg, list(list(rate = 2)))
  after <- evaluate_thetas(cfg, list(list(rate = 2)))
  expect_equal(before$results[[1]]$score, after$results[[1]]$score)
})
