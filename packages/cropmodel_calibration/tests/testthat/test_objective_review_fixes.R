test_that("autocorr weights, sigma floor and metrics follow the review fixes", {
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
  expect_equal(.obj_sigma("LAI", 0.01, list(objective = list(error_model = list(LAI = list(type="relative", value=0.1, floor=0.2))))), 0.2)
  expect_equal(.obj_sigma("LAI", 0.01, list(objective = list(sigma_floor = list(LAI = 0.15)))), 0.15)
  expect_equal(.obj_sigma("LAI", 0.01, list()), 0.001)
  g <- data.frame(obs=c(1000,2000,3000), sim=c(1100,1900,4000), missing_simulation=c(FALSE,FALSE,TRUE))
  m <- .metrics_real(g)
  expect_equal(m$RMSE, 100); expect_equal(m$n_missing, 1L); expect_equal(m$n, 2L)
})
