testthat::test_that("DayCent R management and conversion share native contracts", {
  python <- Sys.getenv("CROPMODEL_PYTHON")
  testthat::skip_if(!nzchar(python) || !file.exists(python), "explicit Python unavailable")
  header <- tempfile(fileext=".sch"); output <- tempfile(fileext=".sch")
  on.exit(unlink(c(header,output)))
  writeLines(c("1 Start","2 End","site.100 Site","0 Label","Year Month Option"),header)
  write_daycent_schedule(header,output,2000L,2001L,"site.100","weather.wth",
    list(list(date="2000-02-29",operation="crop",code="C6"),
         list(date="2000-02-29",operation="plant")))
  testthat::expect_true(any(grepl("1   60 CROP C6",readLines(output),fixed=TRUE)))
  mapping <- daycent_mapping("yield","harvest.csv","cgrain","g C/m2","event",carbon_fraction=0.4)
  testthat::expect_equal(mapping$scale,25)
  testthat::expect_error(daycent_mapping("yield","harvest.csv","cgrain","g C/m2","event"),"carbon fraction")
})
