# R twin of tests/test_scientific_integrity.py plus the YAML key contract.
ns <- asNamespace("cropmodelcalibration")

test_that("config keys n and y keep their names and values", {
  path <- tempfile(fileext = ".yaml"); on.exit(unlink(path))
  writeLines(c("method:", "  sample:", "    n: 37", "  bayesian:", "    n: 5",
               "flags:", "  a: yes", "  b: no", "  c: true", "  y: 2"), path)
  cfg <- load_config(path, validate = FALSE)
  expect_identical(cfg$method$sample$n, 37L)
  expect_identical(cfg$method$bayesian$n, 5L)
  expect_identical(cfg$flags, list(a = TRUE, b = FALSE, c = TRUE, y = 2L))
})

test_that("the default sampler is a declared dependency", {
  imports <- utils::packageDescription("cropmodelcalibration")$Imports
  expect_match(imports, "\\blhs\\b")
})

test_that("pointwise loss follows the likelihood and the missing penalty", {
  resid <- data.frame(resid = c(2, 1000), sigma = c(1, 500), missing_simulation = c(FALSE, TRUE))
  cfg <- list(objective = list(likelihood = list(type = "huber", delta = 1),
                               missing_simulation_standardized_penalty = 50))
  expect_equal(ns$.pointwise_loss(resid, cfg), c(3, 2500))
})

test_that("history matching says when nothing is plausible", {
  space <- list(names = "p", low = 0, high = 1, start = 0.5,
                specs = list(list(name = "p", min = 0, max = 1, start = 0.5)))
  scorer <- function(thetas) lapply(thetas, function(t) {
    r <- t$p + 100
    list(score = r^2, loglik = -0.5 * r^2, residuals = data.frame(resid = r, sigma = 1), per_var = list())
  })
  cfg <- list(calibrator = list(seed = 1), method = list(bayesian = list(n = 10, waves = 1)))
  expect_warning(result <- run_history_matching(cfg, scorer, space, progress = FALSE),
                 "no candidate met the implausibility cutoff")
  expect_equal(result$waves[[1]]$n_passed_cutoff, 0)
  expect_gt(result$waves[[1]]$cutoff_used, 3)
})

normal_problem <- function() {
  specs <- list(list(name = "P1", min = 0, max = 10, start = 5), list(name = "P2", min = 0, max = 100, start = 50))
  list(space = list(names = c("P1", "P2"), low = c(0, 0), high = c(10, 100), start = c(5, 50),
                    step = c(NA_real_, NA_real_), specs = specs),
       scorer = function(thetas) lapply(thetas, function(t) {
         z <- ((t$P1 - 4) / 0.5)^2 + ((t$P2 - 60) / 5)^2
         list(score = z, loglik = -0.5 * z, residuals = data.frame(resid = 0), per_var = list())
       }))
}

test_that("DE-MC split updates recover a known posterior", {
  p <- normal_problem()
  cfg <- list(calibrator = list(seed = 3), method = list(bayesian = list(
    n_chains = 8, n_generations = 1500, burn_in = 300)))
  d <- run_dream(cfg, p$scorer, p$space, progress = FALSE)$design
  expect_equal(nrow(d), 8 * 1200)
  expect_equal(mean(d$P1), 4, tolerance = 0.03)
  expect_equal(stats::sd(d$P1), 0.5, tolerance = 0.15)
  expect_equal(stats::sd(d$P2), 5, tolerance = 0.15)
})

test_that("DE-MC runs each half as one batch and validates chain_update", {
  p <- normal_problem(); batches <- integer()
  spy <- function(thetas) { batches <<- c(batches, length(thetas)); p$scorer(thetas) }
  cfg <- list(calibrator = list(seed = 3), method = list(bayesian = list(n_chains = 7, n_generations = 2, burn_in = 0)))
  run_dream(cfg, spy, p$space, progress = FALSE)
  expect_equal(batches, c(7, 3, 4, 3, 4))
  cfg$method$bayesian$chain_update <- "snapshot"; batches <- integer()
  run_dream(cfg, spy, p$space, progress = FALSE)
  expect_equal(batches, c(7, 7, 7))
  cfg$method$bayesian$chain_update <- "other"
  expect_error(run_dream(cfg, spy, p$space, progress = FALSE), "chain_update")
})

test_that("the GLUE start point can win but carries no weight", {
  d <- data.frame(a = c(5, 1, 2), score = c(0, 1, 2), loglik = c(0, -0.5, -1))
  cfg <- list(method = list(bayesian = list(behavioural_quantile = 1)))
  g <- run_glue(d, "a", cfg, has_start = TRUE)
  expect_equal(g$best_theta$a, 5)
  expect_equal(g$design$weight[1], 0); expect_equal(sum(g$design$weight), 1)
  expect_equal(g$behavioural$a, c(1, 2))
  expect_gt(run_glue(d, "a", cfg)$design$weight[1], 0)
})

test_that("the placeholder autocorrelation time is announced", {
  expect_warning(ns$.autocorr_settings(list(objective = list(obs_autocorr = TRUE))), "placeholder decorrelation time")
})

test_that("the missing penalty comes from the configuration", {
  expect_equal(ns$.missing_penalty(list()), 1000)
  expect_equal(ns$.missing_penalty(list(objective = list(missing_simulation_penalty = 7))), 7)
})
