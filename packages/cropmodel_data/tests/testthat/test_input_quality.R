testthat::test_that("physical QA bridge rejects zero radiation without mutation", {
  testthat::skip_if(!nzchar(Sys.getenv("CROPMODEL_PYTHON")))
  p <- tempfile(fileext=".WTH"); q <- tempfile(fileext=".WTH")
  on.exit(unlink(c(p,q,paste0(q,".quality.json"))))
  writeLines(c("@ DATE SRAD TMAX TMIN RAIN TDEW RH2M WIND",
    "2001001 10 25 15 0 -99 -99 -99", "2001002 0 25 15 0 -99 -99 -99",
    "2001003 30 25 15 0 -99 -99 -99"), p)
  original <- readLines(p)
  testthat::expect_false(audit_input_quality(p,"weather")$valid)
  testthat::expect_true(repair_input_quality(p,"weather",q)$after$valid)
  testthat::expect_identical(readLines(p),original)
})
