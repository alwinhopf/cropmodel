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
