testthat::test_that("layer replacement preserves unrelated profiles", {
  path <- tempfile(fileext=".csv")
  on.exit(unlink(path))
  .soil_publish_layers(data.frame(ID=c("001","001","002"), depth_bottom=c(5,20,10)),path)
  .soil_publish_layers(data.frame(ID=c("001","001"), depth_bottom=c(10,30)),path)
  x <- read.csv(path,colClasses=c(ID="character"))
  testthat::expect_equal(x$ID,c("002","001","001"))
  testthat::expect_equal(x$depth_bottom,c(10,10,30))
})

testthat::test_that("Alderman coalesce_num recycles scalar defaults and flat HSG-B CN is 73", {
  testthat::expect_equal(coalesce_num(c(NA_real_, NA_real_, 5), 0), c(0, 0, 5))
  testthat::expect_equal(coalesce_num(c(10, NA_real_, NA_real_), 0), c(10, 0, 0))
  testthat::expect_equal(soil_ptf_curve_number(0, 2), 73)
})
