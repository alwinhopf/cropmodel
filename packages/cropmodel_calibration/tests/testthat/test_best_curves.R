# Best-fitting curves: shares of several objectives, range, weather end, in-season run.
# test_best_curves.py asserts the same; the numbers are in fixtures/best_curve_cases.json.
cases <- jsonlite::fromJSON(test_path("..", "fixtures", "best_curve_cases.json"), simplifyVector = FALSE)
numbers <- function(x) as.numeric(unlist(x))

# Run `code`, return its value and the text of its warnings.
with_warnings <- function(code) {
  text <- character(0)
  value <- withCallingHandlers(code, warning = function(w) {
    text <<- c(text, conditionMessage(w)); invokeRestart("muffleWarning")
  })
  list(value = value, text = paste(text, collapse = "\n"))
}

# ---- several objectives with chosen shares ------------------------------------------

test_that("shares are normalised and accept own and model names", {
  for (case in cases$targets$shares) {
    shares <- objective_targets(list(engine = cases$targets$engine, objective = list(targets = case$targets)))
    expect_equal(numbers(shares), numbers(case$expected))
    expect_equal(names(shares), if (length(case$expected)) names(case$expected))
  }
  # YAML gives a list of names as a character vector.
  expect_equal(objective_targets(list(engine = cases$targets$engine, objective = list(targets = c("LAI", "biomass")))),
               c(LAI = 0.5, biomass = 0.5))
})

validation_error <- function(changes) {
  cfg <- .deep_merge(.dssatcal_defaults(), c(list(
    source = list(hemp_dir = "."), experiments = list("E1"), crops = list(list(code = "HM")),
    parameters = list(cultivar = list(p = list(active = TRUE, min = 0, max = 1, start = 0.5)))), changes))
  tryCatch({ validate_config(cfg); "" }, error = conditionMessage)
}

test_that("unusable targets are rejected", {
  for (case in cases$targets$errors) {
    cfg <- list(engine = cases$targets$engine, objective = case$objective)
    expect_error(objective_targets(cfg), case$message)
    expect_match(validation_error(cfg), case$message)
  }
})

test_that("APSIM targets accept report variables", {
  cfg <- list(model = list(platform = "apsim"), objective = list(targets = list(Biomass = 1, leaf = 3)),
              engine = list(timeseries_outputs = list(leaf = "LAI")),
              apsim = list(reports = list(timeseries = list(table = "Daily", variables = list("LAI", "Biomass")))))
  expect_equal(objective_targets(cfg), c(Biomass = 0.25, leaf = 0.75))
  observed <- data.frame(variable = c("LAI", "leaf", "Biomass", "Nitrogen"), kind = "timeseries")
  expect_equal(unmatched_variables(observed, cfg), "Nitrogen")
})

test_that("shares balance the variables whatever their number of observations", {
  scoring <- cases$scoring
  growth <- data.frame(treatment = 1L, date = as.Date(unlist(scoring$plantgro$date)),
                       LAID = numbers(scoring$plantgro$LAID), CWAD = numbers(scoring$plantgro$CWAD))
  observed <- do.call(rbind, lapply(scoring$observations, function(o) data.frame(
    exp_id = "E1", treatment = 1L, variable = o$variable, kind = "timeseries", date = as.Date(o$date),
    value = o$value, sigma = NA_real_, weight = 1)))
  for (case in scoring$cases) {
    cfg <- list(engine = cases$targets$engine, objective = list(
      targets = case$targets, error_model = lapply(scoring$sigma, function(s) list(type = "absolute", value = s))))
    result <- score(list(E1 = list(status = "success", plantgro = growth, evaluate = data.frame())), observed, cfg)
    weights <- tapply(result$residuals$weight, result$residuals$user_var, function(w) w[1])
    expect_equal(as.list(weights[names(case$row_weights)]), case$row_weights)
    expect_length(weights, length(case$row_weights))
    expect_equal(result$score, case$score)
    expect_equal(result$loglik, case$loglik)
  }
})

test_that("settings are checked when the configuration is read", {
  message <- validation_error(list(
    engine = cases$targets$engine, objective = list(targets = list(LAI = 1)),
    method = list(staged = list(active = TRUE)),
    forecast = list(curve_weighting = "nearest", curve_weight_power = 0, end = "later")))
  for (part in c("method.staged", "forecast.curve_weighting", "forecast.curve_weight_power", "forecast.end"))
    expect_match(message, part, fixed = TRUE)
  expect_error(calibrate(cfg = list(calibrator = list(name = "x"), `_sparse_applied` = TRUE, objective = list(targets = list("LAI")),
                                    method = list(staged = list(active = TRUE)))), "method.staged")
})

# ---- range and best curve -----------------------------------------------------------

test_that("the range can be weighted", {
  for (case in cases$quantiles) {
    curves <- lapply(case$values, function(value) data.frame(date = as.Date("2021-06-01"), LAID = value))
    out <- ensemble_percentiles(curves, weights = numbers(case$weights), best = 1L)
    expect_equal(as.numeric(out[c("p10", "p50", "p90")]), numbers(case$expected))
    expect_equal(out$best, case$values[[1]])
    expect_equal(out$mean, stats::weighted.mean(numbers(case$values), numbers(case$weights)))
  }
})

test_that("the range is per treatment and counts the curves that still run", {
  dates <- as.Date("2021-06-01") + 0:1
  curves <- list(data.frame(date = dates, treatment = 1L, LAID = c(1, 2)), data.frame(), NULL,
                 rbind(data.frame(date = dates[1], treatment = 1L, LAID = 3),
                       data.frame(date = dates, treatment = 2L, LAID = c(5, 6))))
  out <- ensemble_percentiles(curves, best = 1L)
  expect_equal(out$treatment, c(1, 1, 2, 2))
  expect_equal(out$n, c(2, 1, 1, 1))
  expect_equal(out$p50, c(2, 2, 5, 6))
  expect_equal(out$best, c(1, 2, NA, NA))
  expect_named(ensemble_percentiles(list(), best = 1L), c("date", "best", "p10", "p50", "p90", "mean", "n"))
})

test_that("curves closer to the observations count more", {
  for (case in cases$curve_weights) {
    cfg <- list(objective = case$objective, forecast = list(curve_weighting = "inverse_error",
                                                            curve_weight_power = case$power))
    expect_equal(.curve_weights(numbers(case$scores), cfg), numbers(case$expected))
    cfg$forecast$curve_weighting <- "none"
    expect_equal(.curve_weights(numbers(case$scores), cfg), rep(1, length(case$scores)))
  }
})

test_that("best curve and range are anchored separately", {
  case <- cases$anchor
  table <- data.frame(date = as.Date(unlist(case$date)), best = numbers(case$best), p50 = numbers(case$p50))
  out <- anchor_correction(table, case$observed, case$date[[2]], decay_days = 2)
  expect_equal(out$best_adj, numbers(case$best_adj))
  expect_equal(out$p50_adj, numbers(case$p50_adj))
})

test_that("selected curves are the best distinct ones", {
  result <- list(best_theta = list(rate = 7), best = list(score = 1), experiments = "E1", space = list(names = "rate"),
                 design = data.frame(sample_id = 0:4, rate = c(5, 7, 6, 7, 4), score = c(3, 1, Inf, 1, 2)))
  cfg <- list(objective = list(targets = list("LAI")),
              forecast = list(n_ensemble = 10, curve_weighting = "inverse_error"))
  curves <- selected_curves(cfg, result)
  expect_equal(curves$rate, c(7, 4, 5))                       # no duplicate, no failed set
  expect_equal(curves$best, c(TRUE, FALSE, FALSE))
  expect_equal(curves$error, c(1, 2, 3))
  expect_equal(curves$weight, c(1, 1 / 4, 1 / 9))
  cfg$forecast$n_ensemble <- 0
  expect_equal(selected_curves(cfg, result)$rate, 7)
})

test_that("forecast end is the weather, the as-of date or a date", {
  expect_null(forecast_end(list()))
  expect_equal(forecast_end(list(forecast = list(end = "as_of")), "2021-07-01"), as.Date("2021-07-01"))
  expect_equal(forecast_end(list(forecast = list(end = "2021-08-01"))), as.Date("2021-08-01"))
  expect_error(forecast_end(list(forecast = list(end = "as_of"))), "as-of date")
})

test_that("observations outside all curves are found", {
  tested <- function(sims) list(residuals = data.frame(
    exp_id = "E1", treatment = 1L, user_var = c("LAI", "LAI", "grain"),
    date = as.Date(c("2021-06-01", "2021-06-02", NA)), obs = c(2, 9, 50), sigma = c(0.5, 0.5, 1),
    sim = sims, missing_simulation = c(FALSE, FALSE, TRUE)))
  out <- observation_coverage(list(tested(c(2.4, 3, 1050)), tested(c(4, 5, 1050))))
  expect_equal(out$sim_min, c(2.4, 3, NA))
  expect_equal(out$sim_max, c(4, 5, NA))
  expect_equal(out$inside, c(TRUE, FALSE, FALSE))             # 2.0 is within one sigma of 2.4
})

# ---- where the weather ends ---------------------------------------------------------

test_that("DSSAT weather end is read and the repeated last day dropped", {
  folder <- tempfile("weather-end-"); dir.create(folder)
  writeLines(unlist(cases$warning_out$lines), file.path(folder, "WARNING.OUT"))
  expect_equal(parse_weather_end(file.path(folder, "WARNING.OUT")), lapply(cases$warning_out$expected, as.Date))
  expect_length(parse_weather_end(file.path(folder, "missing.OUT")), 0)
  dates <- as.Date("2021-07-03") + 0:2                        # DSSAT repeats 07-04 as 07-05
  growth <- data.frame(treatment = rep(1:2, each = 3), date = rep(dates, 2))
  stopped <- .stop_with_weather(list(plantgro = growth), folder)
  expect_equal(stopped$weather_end, list(`1` = as.Date("2021-07-04"), `12` = as.Date("2020-12-30")))
  expect_equal(stopped$outputs$plantgro$date, dates[c(1, 2, 1, 2, 3)])
})

test_that("the last day of APSIM weather files is found", {
  for (case in cases$weather_files) {
    path <- file.path(tempdir(), case$name)
    writeLines(unlist(case$lines), path)
    expect_equal(last_weather_day(path), if (is.null(case$last)) NULL else as.Date(case$last), info = case$name)
  }
})

# ---- in-season run with an APSIM stand-in -------------------------------------------
# LAI = rate * day / 10 and biomass = 100 * rate * day. Weather lasts 10 days, the clock 20.

fake_apsim <- c(
  "args <- commandArgs(trailingOnly = TRUE)",
  "text <- readLines(args[match('--apply', args) + 1L], warn = FALSE)",
  "value <- function(key) sub(key, '', grep(key, text, value = TRUE))",
  "candidate <- value('^save ')",
  "writeLines('{}', candidate)",
  "rate <- as.numeric(value('^\\\\[Mock\\\\]\\\\.Rate='))",
  "end <- value('^\\\\.Simulations\\\\.Field\\\\.Clock\\\\.End=')",
  "days <- if (length(end)) as.integer(as.Date(end) - as.Date('2000-01-01')) + 1L else 20L",
  "if (days > 10L) stop('the clock passed the weather record')",
  "day <- seq_len(days)",
  "daily <- data.frame(Date = as.Date('2000-01-01') + day - 1L, LAI = rate * day / 10, Biomass = 100 * rate * day)",
  "write.csv(daily, paste0(tools::file_path_sans_ext(candidate), '.Daily.csv'), row.names = FALSE, quote = FALSE)"
)

season <- function(observed, objective = list(), forecast = list()) {
  root <- normalizePath(tempfile("season-", fileext = ""), mustWork = FALSE); dir.create(root)
  writeLines(fake_apsim, file.path(root, "fake.R"))
  writeLines(c("year day radn", "() () (MJ)", sprintf("2000 %d 20", 1:10)), file.path(root, "site.met"))
  writeLines(jsonlite::toJSON(list(`$type` = "Models.Core.Simulations, Models", Name = "Simulations", Children = list(
    list(`$type` = "Models.Core.Simulation, Models", Name = "Field", Children = list(
      list(`$type` = "Models.Climate.Weather, Models", Name = "Weather", FileName = "site.met"),
      list(`$type` = "Models.Clock, Models", Name = "Clock", End = "2000-01-20T00:00:00"))))), auto_unbox = TRUE),
    file.path(root, "base.apsimx"))
  rscript <- normalizePath(Sys.which("Rscript"), mustWork = TRUE)
  .deep_merge(.dssatcal_defaults(), list(
    `_config_path` = file.path(root, "config.yaml"), model = list(platform = "apsim_ng"),
    apsim = list(command = list(rscript, "--vanilla", file.path(root, "fake.R")),
                 experiments = list(E1 = list(file = "base.apsimx")),
                 reports = list(timeseries = list(table = "Daily", variables = list("LAI", "Biomass")),
                                scalar = list(table = "Harvest", variables = list("Yield")))),
    calibrator = list(name = "season", workdir = file.path(root, "work"), num_cores = 2L,
                      results_dir = file.path(root, "results"), cache_evaluations = FALSE),
    source = list(table = cbind(exp_id = "E1", treatment = 1L, observed, sigma = NA_real_, weight = 1)),
    experiments = list("E1"),
    engine = list(timeseries_outputs = list(leaf = "LAI", biomass = "Biomass"), scalar_outputs = list(grain = "Yield")),
    parameters = list(model_parameter = list(rate = list(active = TRUE, min = 1, max = 3, start = 1,
                                                         apsim_path = "[Mock].Rate"))),
    objective = .deep_merge(list(targets = list(leaf = 0.5, biomass = 0.5), error_model = list(
      leaf = list(type = "absolute", value = 0.05), biomass = list(type = "absolute", value = 50))), objective),
    method = list(sample = list(engine = "grid", n = 5L)),
    assimilation = list(recalibration = list(recal_sample_size = 5L)),
    forecast = .deep_merge(list(active = TRUE, variables = list("leaf", "Biomass")), forecast)))
}

series <- function(variable, rate, days, shift = 0) {
  unit <- if (variable %in% c("LAI", "leaf")) 0.1 else 100
  data.frame(variable = variable, kind = "timeseries", date = as.Date("2000-01-01") + days - 1,
             value = unit * rate * days + shift)
}

test_that("curves follow the weather after the last observation", {
  # LAI observations stop on day 4, biomass goes on; day 11 has no weather.
  observed <- rbind(series("LAI", 2, c(2, 4), 0.02), series("biomass", 2, c(2, 4, 8), 30), series("biomass", 2, 11),
                    data.frame(variable = "Yield", kind = "scalar", date = as.Date(NA), value = 999))
  cfg <- season(observed, forecast = list(curve_weighting = "inverse_error"))
  run <- with_warnings(nowcast(cfg, "2000-01-12", progress = FALSE)); out <- run$value
  expect_equal(out$best_theta, list(rate = 2))
  expect_equal(out$weather_end, list(E1 = list(`1` = as.Date("2000-01-10"))))
  expect_match(run$text, "the weather ends on 2000-01-10, before 2000-01-12", fixed = TRUE)
  expect_match(run$text, "E1: 1 observation(s) of biomass after the last day with weather (2000-01-10) are left out",
               fixed = TRUE)

  leaf <- out$forecast$leaf$E1; biomass <- out$forecast$Biomass$E1
  for (case in list(list(leaf, 4, 0.2), list(biomass, 8, 200))) {
    table <- case[[1]]; last <- case[[2]]
    expect_equal(table$date, as.Date("2000-01-01") + 0:9)
    expect_equal(table$best, case[[3]] * 1:10)
    expect_equal(table$phase, rep(c("fitted", "predicted"), c(last, 10 - last)))
    expect_true(all(table$p10 < table$best & table$p90 > table$best))
  }
  # Each variable starts from its own last observation.
  expect_equal(leaf$best_adj[4], 0.82)
  expect_equal(biomass$best_adj[8], 1630)
  expect_equal(out$last_obs$biomass$E1$`1`, list(as.Date("2000-01-08"), 1630))

  expect_equal(sort(out$curves$rate), c(1, 1.5, 2, 2.5, 3))
  expect_true(out$curves$weight[1] == 1 && !is.unsorted(-out$curves$weight))
  expect_equal(out$targets$variable, c("leaf", "biomass"))
  expect_equal(out$targets$share, c(0.5, 0.5))
  expect_equal(out$targets$n_obs, c(2, 3))
  expect_equal(out$targets$error, c(0.4, 0.6))
  expect_true(all(out$coverage$inside) && nrow(out$coverage) == 5)
})

test_that("the larger share decides between conflicting observations", {
  observed <- rbind(series("LAI", 1.5, 5), series("biomass", 2.5, c(2, 4, 6, 8)))
  for (case in list(list(list(leaf = 0.9, biomass = 0.1), 1.5), list(list(leaf = 0.1, biomass = 0.9), 2.5))) {
    out <- nowcast(season(observed, list(targets = case[[1]]), list(active = FALSE)), "2000-01-09", progress = FALSE)
    expect_equal(out$best_theta, list(rate = case[[2]]))
    expect_length(out$forecast, 0)
  }
})

test_that("missing and unreachable observations are reported", {
  observed <- rbind(series("biomass", 5, 6), series("LAI", 2, 9))
  run <- with_warnings(nowcast(season(observed, forecast = list(end = "as_of")), "2000-01-07", progress = FALSE))
  expect_match(run$text, "No observations of leaf up to 2000-01-07: the curves are chosen from biomass alone")
  expect_match(run$text, "1 of 1 observations lie outside the range of all 6 tested curves (biomass: 1)", fixed = TRUE)
  leaf <- run$value$forecast$leaf$E1
  expect_equal(max(leaf$date), as.Date("2000-01-07"))
  expect_equal(unique(leaf$phase), "predicted")
  expect_false("best_adj" %in% names(leaf))
  expect_true("best_adj" %in% names(run$value$forecast$Biomass$E1))
  expect_error(nowcast(season(observed), "2000-01-05", progress = FALSE), "No dated observation up to 2000-01-05")
})

test_that("simulation end dates follow the weather", {
  cfg <- season(series("LAI", 2, 4))
  limit <- get_model_adapter("apsim_ng")$limit_to_weather
  cfg$apsim$overrides <- list(`[Clock].End` = "2000-01-08")
  expect_length(limit(cfg)$ends, 0)                           # ends before the weather does
  cfg$apsim$overrides <- list(`[Clock].End` = "20/01/2000")
  expect_warning(limited <- limit(cfg), "is not a YYYY-MM-DD date")
  expect_length(limited$ends, 0)
  cfg$apsim$overrides <- NULL
  limited <- limit(cfg)
  expect_equal(limited$ends, list(E1 = as.Date("2000-01-10")))
  expect_equal(limited$cfg$apsim$experiments$E1$overrides, list(.Simulations.Field.Clock.End = "2000-01-10"))
  optional <- vapply(limited$cfg$apsim$reports, function(block) isTRUE(block$optional), logical(1))
  expect_equal(optional, c(FALSE, TRUE))                      # Daily, Harvest
})

test_that("synthetic weather is switched off", {
  run <- with_warnings(.observed_weather_only(list(weather = list(gap_fill = "climatology", horizon = 14L))))
  expect_equal(run$value$cfg$weather, list(gap_fill = "none", horizon = 0L))
  expect_match(run$text, "observed weather only")
})

test_that("DSSAT curves accept own names", {
  growth <- data.frame(treatment = 1L, date = as.Date("2021-06-01"), LAID = 2)
  run <- spawn_result("success", ".", list(), plantgro = growth)
  expect_equal(forecast_curve(run, list(engine = cases$targets$engine), "LAI")$LAI, 2)
})
