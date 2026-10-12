testthat::test_that("provider defaults are bounded and preserve fatal errors", {
  calls <- 0L; waits <- numeric()
  unavailable <- function() { calls <<- calls + 1L; stop("SSL connection reset") }
  sleeper <- function(x) waits <<- c(waits, x)
  testthat::expect_error(.provider_retry(unavailable, sleep = sleeper), "SSL connection reset",
                         class = "dssat_connectivity_error")
  testthat::expect_equal(calls, 5L)
  testthat::expect_equal(waits, c(5, 10, 20, 40))
  waits <- numeric()
  testthat::expect_error(.provider_retry(unavailable, attempts = 4L, delay_seconds = 50,
                                       sleep = sleeper), class = "dssat_connectivity_error")
  testthat::expect_equal(waits, c(50, 60, 60))
  waits <- numeric()
  testthat::expect_error(.provider_retry(function() stop("invalid variable name"), sleep = sleeper),
                         "invalid variable name")
  testthat::expect_length(waits, 0L)
  testthat::expect_error(.provider_retry(function() NULL, attempts = 0L), "Retry attempts")
  testthat::expect_error(.provider_retry(function() NULL, attempts = 1.5), "Retry attempts")
  testthat::expect_error(.provider_retry(function() NULL, max_delay_seconds = NaN), "Retry attempts")
})
