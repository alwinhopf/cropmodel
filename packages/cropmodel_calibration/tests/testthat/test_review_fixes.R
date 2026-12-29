# Regression tests for the repository review of December 2026. Offline and
# DSSAT-free; tests/test_review_fixes.py asserts the same behaviour in Python.

fix_space <- function(n = 1, low = 0, high = 10, prior = list(dist = "uniform")) {
  names <- paste0("p", seq_len(n) - 1L)
  structure(list(names = names, low = rep(low, n), high = rep(high, n), start = rep(low, n),
    specs = lapply(names, function(name) list(name = name, min = low, max = high, start = low, prior = prior))),
    class = "parameter_space")
}
fix_scored <- function(value, residuals = data.frame())
  list(score = value, loglik = -value, residuals = residuals, per_var = list())

test_that("Summary.OUT is read by column position", {
  path <- file.path("..", "..", "cropmodel_runtime", "tests", "fixtures", "Summary.OUT")
  candidates <- c(path, file.path("..", "..", path), file.path("..", path))
  path <- candidates[file.exists(candidates)][1]
  skip_if(is.na(path), "runtime fixtures not available")
  first <- parse_summary(path)[1, ]
  expect_equal(c(first$HWAM, first$CWAM, first$ADAT, first$MDAT), c(4329, 10788, 2002125, 2002190))
})

test_that("Evaluate.OUT treatments come from TRNO", {
  path <- tempfile(); on.exit(unlink(path))
  writeLines(c("*EVALUATION : X", "", "@RUN EXCODE     TRNO RN CR  HWAMS  HWAMM",
               "   1 UFGA8201MZ    4  1 MZ   2929   2929"), path)
  parsed <- parse_evaluate(path)
  expect_equal(unique(parsed$treatment), 4)
  expect_equal(unique(parsed$variable), "HWAM")
})

fix_two <- function(...) list(
  experiments = list("E1", "E2"), crops = list(list(code = "MZ", cultivar_anchor = "IB1")),
  parameters = list(genetic_cultivar = list(
    A = list(active = TRUE, min = 0, max = 10, start = 4, ...),
    B = list(active = TRUE, min = 0, max = 10, start = 6))))

test_that("deselected parameters stay at their start value", {
  out <- .apply_active_subset(fix_two(), "A")
  expect_true(out$parameters$genetic_cultivar$A$active)
  frozen <- fixed_parameters(out)
  expect_equal(vapply(frozen, function(s) s$name, ""), "B")
  expect_equal(frozen[[1]]$start, 6)
  staged <- fix_two(); staged$method <- list(staging = list(freeze_params = list("A")))
  expect_equal(vapply(fixed_parameters(.apply_staging(staged)), function(s) s$name, ""), "A")
  expect_true(.apply_active_subset(fix_two(scope = "experiment"), "A__E1")$parameters$genetic_cultivar$A$active)
})

test_that("warm starts reach scoped parameters", {
  cfg <- .seed_starts(fix_two(scope = "experiment"), list(A__E1 = 2, A__E2 = 3, B = 7))
  specs <- lapply(names(cfg$parameters$genetic_cultivar), function(name)
    c(cfg$parameters$genetic_cultivar[[name]], list(name = name, group = "genetic_cultivar")))
  expanded <- expand_parameter_specs(cfg, specs)
  expect_equal(setNames(vapply(expanded, function(s) as.numeric(s$start), 0), vapply(expanded, function(s) s$name, "")),
               c(A__E1 = 2, A__E2 = 3, B = 7))
})

fix_obj_cfg <- function(weighting = "unified", source = NULL) {
  cfg <- list(engine = list(timeseries_outputs = list(), scalar_outputs = list(grain_yield = "HWAM", harvest = "HDAP")),
              objective = list(weighting = weighting, weights = list(harvest = 5), error_model = list()))
  if (!is.null(source)) cfg$source <- source
  cfg
}
fix_season <- function(variable, sim, meas) list(E1 = list(
  evaluate = data.frame(treatment = 1L, variable = variable, sim = sim, meas = meas, stringsAsFactors = FALSE),
  plantgro = data.frame(treatment = 1L, date = as.Date("2021-05-01"), DAP = 0)))
fix_hdat <- function(sigma = NA_real_, weight = 1) data.frame(
  exp_id = "E1", treatment = 1L, variable = "HDAT", kind = "phenology", date = as.Date("2021-08-29"),
  value = 21241, sigma = sigma, weight = weight, stringsAsFactors = FALSE)

test_that("an in-season table does not leak end-of-season measurements", {
  empty <- fix_hdat()[0, ]
  results <- fix_season("HWAM", 900, 1000)
  expect_equal(nrow(build_residuals(results, empty, fix_obj_cfg())), 1)
  leaked <- build_residuals(results, empty, fix_obj_cfg(source = list(table = empty)))
  expect_true(is.null(leaked) || nrow(leaked) == 0)
})

test_that("harvest dates are scored once, with their own uncertainty", {
  results <- fix_season("HDAP", 118, 120)
  once <- build_residuals(results, fix_hdat(), fix_obj_cfg())
  expect_equal(nrow(once), 1)
  expect_equal(once$obs, 120)
  own <- build_residuals(results, fix_hdat(2.5), fix_obj_cfg("sigma"))
  expect_equal(c(own$sigma, own$weight), c(2.5, 5))   # 1.0 is the readers' default weight
  expect_equal(build_residuals(results, fix_hdat(2.5, 0.5), fix_obj_cfg("sigma"))$weight, 0.5)
})

test_that("zero observations use the minimum error", {
  results <- fix_season("HWAM", 2, 0); empty <- fix_hdat()[0, ]
  rm(list = ls(.sigma_warned), envir = .sigma_warned)
  expect_warning(plain <- score(results, empty, fix_obj_cfg()), "Zero observations of grain_yield")
  expect_gt(plain$score, 1e10)
  cfg <- fix_obj_cfg(); cfg$objective$error_model <- list(grain_yield = list(min = 50))
  expect_no_warning(floored <- score(results, empty, cfg))
  expect_equal(floored$score, (2 / 50)^2)
  expect_equal(.obj_sigma("grain_yield", 1000, cfg), 100)
  supplied <- fix_hdat(1e-9); supplied$variable <- "HWAM"; supplied$kind <- "scalar"
  supplied$date <- as.Date(NA); supplied$value <- 0
  expect_equal(build_residuals(results, supplied, cfg)$sigma, 50)
})

test_that("date uncertainty is in days", {
  expect_equal(src_error_model(source_field_measurements(list()), "HDAT", 21241, list()), 3)
  relative <- source_field_measurements(list(error_model = list(ADAT = list(type = "relative", value = 0.1))))
  expect_warning(value <- src_error_model(relative, "ADAT", 21200, list()), "cannot apply to a date")
  expect_equal(value, 3)
})

test_that("agmip weights do not depend on units", {
  residuals <- data.frame(user_var = c("yield", "yield", "date", "date", "perfect"),
                          resid = c(200, -200, 6, -6, 0), sigma = c(100, 100, 3, 3, 1))
  local_mocked_bindings(evaluate_thetas = function(cfg, thetas, ...)
    list(results = lapply(thetas, function(t) fix_scored(1, residuals))), .package = "cropmodelcalibration")
  out <- .agmip_reweight(list(calibrator = list(wls_probe_n = 3)), list(space = fix_space()), 1, 1, FALSE)
  expect_equal(unlist(out$objective$weights)[c("yield", "date", "perfect")], c(yield = 0.25, date = 0.25, perfect = 0.25))
})

test_that("agmip weights ignore missing simulations", {
  # A synthetic +1000 penalty says nothing about the error of LAI or biomass.
  residuals <- data.frame(user_var = c("yield", "lai", "lai", "biomass"),
                          resid = c(200, 0.6, 1000, 1000), sigma = c(100, 0.3, 0.3, 500),
                          missing_simulation = c(FALSE, FALSE, TRUE, TRUE))
  local_mocked_bindings(evaluate_thetas = function(cfg, thetas, ...)
    list(results = lapply(thetas, function(t) fix_scored(1, residuals))), .package = "cropmodelcalibration")
  cfg <- list(calibrator = list(wls_probe_n = 3), objective = list(weights = list(biomass = 0.5)))
  expect_warning(out <- .agmip_reweight(cfg, list(space = fix_space()), 1, 1, FALSE), "no simulated values for biomass")
  expect_equal(unlist(out$objective$weights)[c("yield", "lai", "biomass")], c(yield = 0.25, lai = 0.25, biomass = 0.5))
})

test_that("failed evaluations are not cached", {
  expect_true(.cacheable(list(E1 = list(status = "success")), fix_scored(1)))
  expect_false(.cacheable(list(E1 = list(status = "error")), fix_scored(1)))
  expect_false(.cacheable(list(E1 = list(status = "success")), fix_scored(Inf)))
})

fix_abc <- function(score, space = fix_space(), waves = 5, oversample = 1, n_particles = 400) run_abc_smc(
  list(calibrator = list(seed = 3), method = list(bayesian = list(
    engine = "abc_smc", n_particles = n_particles, oversample = oversample, waves = waves))),
  function(thetas) lapply(thetas, function(t) fix_scored(score(t$p0))), space, progress = FALSE)
fix_moments <- function(result) {
  final <- result$design[which(result$design$weight > 0), ]
  expect_equal(sum(final$weight), 1)
  expect_equal(result$ess, 1 / sum(final$weight^2))
  centre <- sum(final$weight * final$p0)
  c(centre, sqrt(sum(final$weight * (final$p0 - centre)^2)))
}

test_that("ABC-SMC reproduces the prior when the data say nothing", {
  flat <- fix_moments(fix_abc(function(p) 1))
  expect_equal(flat[1], 5, tolerance = 0.12)
  expect_equal(flat[2], 10 / sqrt(12), tolerance = 0.12)
  normal <- fix_moments(fix_abc(function(p) 1, fix_space(prior = list(dist = "normal", mean = 4, sd = 1))))
  expect_equal(normal[1], 4, tolerance = 0.09)
  expect_equal(normal[2], 1, tolerance = 0.25)
})

test_that("ABC-SMC narrows with every wave and never keeps failed runs", {
  sds <- vapply(c(1, 3, 5), function(w) fix_moments(fix_abc(function(p) abs(p - 3), waves = w, oversample = 2))[2], 0)
  expect_true(all(diff(sds) < 0))
  kept <- fix_abc(function(p) if (p > 2) Inf else 1, n_particles = 40)$design
  expect_true(all(kept$p0[as.logical(kept$accepted)] <= 2))
})

test_that("searches without a valid run say so", {
  expect_error(run_optimizer(fix_space(2), function(thetas) rep(Inf, length(thetas)), method = "nelder_mead",
                             seed = 1, restarts = 1, maxiter = 5), "no valid candidates", class = "optimization_failed")
  skip_if_not_installed("DiceKriging")
  expect_error(run_bayesopt(list(calibrator = list(seed = 1), method = list(bayesian = list(n_init = 6, n_iter = 2))),
                            function(thetas) lapply(thetas, function(t) fix_scored(Inf)), fix_space(), progress = FALSE),
               "no valid candidates")
})

test_that("grid designs cover every parameter", {
  for (case in list(c(5, 2), c(10, 3), c(25, 2), c(30, 3), c(6, 4), c(3, 12))) {
    rows <- sample_design(fix_space(case[2]), n = case[1], engine = "grid", seed = 1, include_start = FALSE)
    expect_true(nrow(rows) >= 1 && nrow(rows) <= case[1])
    expect_equal(anyDuplicated(rows), 0)
    expect_true(all(vapply(rows, min, 0) == 0) && all(vapply(rows, max, 0) == 10))
  }
  # Same rows in the same order as Python's _grid_unit(5, 2) and _grid_unit(3, 3).
  expect_equal(.grid_unit(5, 2), rbind(c(0, 0), c(0, 1), c(1, 0), c(1, 1)))
  expect_equal(.grid_unit(3, 3), rbind(c(0, 0, 0), c(1, 1, 1), c(0, 1, 1)))
})

test_that("overfit ratios handle perfect and unknown fits", {
  expect_equal(.cv_overfit_ratio(0, 5), Inf)
  expect_equal(.cv_overfit_ratio(0, 0), 1)
  expect_true(is.na(.cv_overfit_ratio(2, NA_real_)))
})

test_that("fold labels use the four-character site and a full year", {
  cases <- list(c("UFGA8201", "1982", "UFGA"), c("YUKU2101", "2021", "YUKU"), c("12342101", "2021", "1234"),
                c("trial_2019", "2019", "trial_"), c("plain", "plain", "plain"))
  for (case in cases) expect_equal(c(.year_key(case[1]), .site_key(case[1])), case[2:3])
})

test_that("update frequency sets the checkpoints", {
  days <- as.Date("2021-06-01") + c(0, 3, 6, 8, 20)
  expect_equal(.checkpoint_dates(days, "on_observation"), days)
  expect_equal(.checkpoint_dates(days, "weekly"), days[c(3, 4, 5)])
  expect_equal(.checkpoint_dates(days, "biweekly"), days[c(4, 5)])
})

test_that("forecast uncertainty excludes treatment differences", {
  dates <- as.Date("2021-06-01") + 0:2
  curves <- lapply(c(0, 0.2), function(shift) rbind(
    data.frame(treatment = 1L, date = dates, LAID = 1 + shift), data.frame(treatment = 2L, date = dates, LAID = 5 + shift)))
  out <- ensemble_percentiles(curves)
  expect_equal(names(out)[1], "treatment")
  expect_lt(max(out$p90 - out$p10), 0.2)
  anchored <- .anchor_by_treatment(out, list(`1` = list(dates[1], 2), `2` = list(dates[1], 5.1)), "E1", 21)
  expect_equal(anchored$p50_adj[anchored$date == dates[1]], c(2, 5.1))
  expect_warning(same <- .anchor_by_treatment(out, list(dates[1], 2), "E1", 21), "2 treatments")
  expect_equal(same, out)
})

test_that("observation design uses sample weights", {
  residuals <- function(sim) fix_scored(1, data.frame(user_var = "lai", sim = sim, sigma = 1, exp_id = "E1",
                                                      treatment = 1L, date = as.Date(NA)))
  result <- list(design = data.frame(sample_id = c(7, 3), weight = c(0.75, 0.25)),
                 obj_results = list(`3` = residuals(4), `7` = residuals(0)))
  expect_equal(recommend_observations(result, list(list(variable = "lai")))$utility, 3)
  result$obj_results <- result$obj_results["3"]
  expect_warning(out <- recommend_observations(result, list(list(variable = "lai"))), "keep_all_objectives")
  expect_true(is.na(out$utility))
})

test_that("misspelled configuration keys are reported", {
  found <- .misspelled_keys(list(objective = list(wieghting = "sigma"), method = list(bayesian = list(n_partcles = 5)),
    parameters = list(genetic_cultivar = list(P1 = list(min = 0, max = 1, strat = 0.5, my_label = "x")))))
  expect_equal(sub(".*mean '(.*)'.*", "\\1", found$errors), c("n_particles", "weighting", "start"))
  expect_equal(found$unknown, "parameters.genetic_cultivar.P1.my_label")
})
