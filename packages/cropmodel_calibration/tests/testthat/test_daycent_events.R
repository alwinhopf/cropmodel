testthat::test_that("dated scalar events in one cycle remain separate", {
  obs <- data.frame(exp_id="site", treatment=1L, kind="scalar", variable="yield",
    date=as.Date(c("2000-06-01","2000-10-01")), value=c(10,20), sigma=1, weight=1, unit="kg/ha")
  simulated <- obs; simulated$value <- c(11,22)
  residuals <- .adapter_residuals(list(site=list(simulated=simulated)),obs,list())
  testthat::expect_equal(residuals$resid,c(1,2))
})
