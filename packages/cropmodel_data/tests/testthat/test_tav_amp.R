test_that("shared TAV/AMP ignores partial years and matches Python", {
  seasonal <- function(a, b) { d <- seq(as.Date(a), as.Date(b), by = 1)
    list(d = d, t = 10 + 10 * sin(2 * pi * (as.integer(format(d, "%j")) - 105) / 365.25)) }
  s <- seasonal("2019-12-01", "2021-01-31")
  yr <- as.integer(format(s$d, "%Y")); mo <- as.integer(format(s$d, "%m"))
  ta <- .wth_tav_amp(yr, mo, s$t)
  ref <- .wth_tav_amp(yr[yr == 2020], mo[yr == 2020], s$t[yr == 2020])
  expect_equal(ta, ref); expect_gt(ta[["amp"]], 18)
  s2 <- seasonal("2020-07-01", "2021-06-30")
  ta2 <- .wth_tav_amp(as.integer(format(s2$d, "%Y")), as.integer(format(s2$d, "%m")), s2$t)
  expect_gt(ta2[["amp"]], 18)
  expect_true(all(is.na(.wth_tav_amp(2020, 1, NA_real_))))
  expect_equal(unname(ta[["amp"]]), 19.752118, tolerance = 1e-6)
})
