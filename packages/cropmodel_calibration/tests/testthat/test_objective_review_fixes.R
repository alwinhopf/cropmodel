test_that("autocorr weights and metrics follow the review fixes", {
  n <- 60
  dates <- seq(as.Date("2020-05-01"), by = 2, length.out = n)
  t <- 0:(n - 1)
  obs <- 5 / (1 + exp(-(t - 30) / 6)) + 0.1
  mk <- function(sim) { df <- data.frame(exp_id="E", user_var="LAI", treatment=1, kind="timeseries",
    date=dates, obs=obs, sim=sim, sigma=0.3, weight=1.0); df$resid <- df$sim - df$obs; df }
  cfg <- list(objective = list(obs_autocorr = TRUE))
  set.seed(1)
  a <- .downweight_autocorr(mk(obs + rnorm(n, 0, 0.3)), cfg)
  b <- .downweight_autocorr(mk(5 / (1 + exp(-(t - 36) / 6)) + 0.1), cfg)
  la <- sum(.standardized_loss(a$resid / a$sigma, cfg) * a$weight)
  lb <- sum(.standardized_loss(b$resid / b$sigma, cfg) * b$weight)
  expect_equal(a$weight, b$weight)
  expect_gt(lb, la)
  expect_equal(a$weight[1], (1 - exp(-2/14)) / (1 + exp(-2/14)))
  g <- data.frame(obs=c(1000,2000,3000), sim=c(1100,1900,4000), missing_simulation=c(FALSE,FALSE,TRUE))
  m <- .metrics_real(g)
  expect_equal(m$RMSE, 100); expect_equal(m$n_missing, 1L); expect_equal(m$n, 2L)
})

# The cases below run on DSSAT output; tests/test_objective_review_fixes.py scores the
# same numbers and expects the same results.
dssat_cfg <- function(...) list(
  engine = list(scalar_outputs = list(yield = "HWAM"), timeseries_outputs = list(lai = "LAID")),
  objective = list(...))
dssat_obs <- function(treatment, variable, kind, date, value) data.frame(
  exp_id = "E", treatment = treatment, variable = variable, kind = kind, date = as.Date(date),
  value = value, sigma = NA_real_, weight = 1, stringsAsFactors = FALSE)

test_that("a failed DSSAT yield is penalised or rejected", {
  measured <- c(3200, 3100, 3000)
  results <- list(E = list(status = "success", evaluate = data.frame(
    treatment = 1:3, variable = "HWAM", sim = c(3000, NA, 3100), meas = measured)))
  table <- dssat_obs(1:3, "HWAM", "scalar", NA, measured)
  # Without a table the measured values come from Evaluate.OUT.
  for (obs in list(table[0, ], table)) {
    scored <- score(results, obs, dssat_cfg())
    expect_equal(scored$residuals$missing_simulation, c(FALSE, TRUE, FALSE))
    expect_equal(scored$score, ((200 / 320)^2 + 1e6 + (100 / 300)^2) / 3)
    expect_equal(scored$loglik, -0.5 * ((200 / 320)^2 + 1e6 + (100 / 300)^2))
    expect_equal(scored$per_var$yield$n_missing, 1L)
    expect_equal(scored$per_var$yield$RMSE, sqrt((200^2 + 100^2) / 2))
    for (policy in c("reject", "Reject"))
      expect_equal(score(results, obs, dssat_cfg(missing_simulation_policy = policy))$score, Inf)
  }
})

test_that("an observation after the simulated season is missing unless carried forward", {
  results <- list(E = list(status = "success", plantgro = data.frame(
    treatment = 1L, date = as.Date("2020-06-01") + 0:2, DAP = 1:3, LAID = c(1, 2, 4))))
  obs <- dssat_obs(1L, "LAID", "timeseries", c("2020-06-02", "2020-06-13"), c(2, 5))
  for (cfg in list(dssat_cfg(), dssat_cfg(timeseries_after_simulation_policy = "missing"))) {
    scored <- score(results, obs, cfg)
    expect_equal(scored$residuals$missing_simulation, c(FALSE, TRUE))
    expect_equal(scored$score, (1000 / 0.5)^2 / 2)
  }
  carried <- score(results, obs, dssat_cfg(timeseries_after_simulation_policy = "carry_forward"))
  expect_equal(carried$residuals$sim, c(2, 4))
  expect_false(any(carried$residuals$missing_simulation))
  expect_equal(carried$score, (1 / 0.5)^2 / 2)
})
