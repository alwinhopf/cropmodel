testthat::test_that("deterministic repair bridge preserves originals and supports reruns", {
 testthat::skip_if(!nzchar(Sys.getenv("CROPMODEL_PYTHON")))
 d <- tempfile(); dir.create(d); on.exit(unlink(d,recursive=TRUE))
 p <- file.path(d,"x.WTH")
 writeLines(c("@ DATE SRAD TMAX TMIN RAIN TDEW RH2M WIND", "2001001 0 0 0 0 1 -99 -99"),p)
 original <- readLines(p)
 policy <- list(zero_temperature_pair=TRUE,radiation_floor=TRUE,dewpoint_cap=TRUE)
 preview <- repair_input_quality(p,"weather",policy=policy,in_place=TRUE,dry_run=TRUE)
 testthat::expect_false(preview$published)
 testthat::expect_identical(readLines(p),original)
 fixed <- repair_input_quality(p,"weather",policy=policy,in_place=TRUE)
 testthat::expect_true(fixed$published)
 testthat::expect_identical(readLines(fixed$backup),original)
 again <- repair_input_quality(p,"weather",policy=policy,in_place=TRUE)
 testthat::expect_length(again$changes,0L)
})

testthat::test_that("soil repair handles SLMH spaces, Oa or non-bedrock, -99 SBDM, negative silt, and World SITE alignment", {
 p <- tempfile(fileext = ".SOL")
 writeLines(c(
  "*SOILS: test",
  "",
  "*00309734    SSURGO      -99     150 SSURGO Alderman profile",
  "@SITE        COUNTRY          LAT     LONG SCS FAMILY",
  " 00309734    World            28.427   -99.055 ",
  "@ SCOM  SALB",
  "    BN   .13",
  "@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF",
  "     5 Oa or  .120  .250  .255  0.01  1.20   -99  1.50  80.0  30.0    99",
  "    20 A, AB  .120  .250  .420  0.80  1.20  0.30  1.00  30.0  -0.2     0",
  "    40    Cg  .120  .250  .420  0.60  1.20  0.29 34.00  15.0  20.0     0",
  "   150     R   -99   -99   -99  0.01  0.00   -99   -99   -99   -99    99"
 ), p)
 policy <- list(
  truncate_bedrock = TRUE,
  normalize_texture = TRUE,
  saturation_gap = TRUE,
  bulk_density_floor = TRUE,
  site_spacing = TRUE,
  compact_slmh = TRUE
 )
 r <- repair_input_quality(p, "soil", policy = policy, in_place = TRUE)
 testthat::expect_true(isTRUE(r$published))
 testthat::expect_true(isTRUE(r$after$valid))
 ls <- readLines(p)
 testthat::expect_equal(strsplit(trimws(ls[3]), "\\s+")[[1]][4], "40")
 testthat::expect_equal(as.numeric(substr(ls[5], 26, 33)), 28.427, tolerance = 1e-4)
 testthat::expect_equal(as.numeric(substr(ls[5], 35, 42)), -99.055, tolerance = 1e-4)
 testthat::expect_length(ls, 11L)
 row1 <- strsplit(trimws(ls[9]), "\\s+")[[1]]
 row2 <- strsplit(trimws(ls[10]), "\\s+")[[1]]
 row3 <- strsplit(trimws(ls[11]), "\\s+")[[1]]
 testthat::expect_equal(row1[2], "Oaor")
 testthat::expect_equal(row2[2], "A,AB")
 testthat::expect_equal(as.numeric(row1[12]), 0)
 testthat::expect_equal(as.numeric(row1[6]), 1.0)
 testthat::expect_equal(as.numeric(row1[8]), 1.40)
 testthat::expect_equal(as.numeric(row2[8]), 0.80)
 testthat::expect_equal(as.numeric(row3[8]), 0.40)
 testthat::expect_equal(as.numeric(row2[11]), 0.0)
 testthat::expect_gte(as.numeric(row1[5]), as.numeric(row1[4]) + 0.02 - 1e-6)
 testthat::expect_lte(as.numeric(row1[10]) + as.numeric(row1[11]), 100.0 + 1e-6)
})
