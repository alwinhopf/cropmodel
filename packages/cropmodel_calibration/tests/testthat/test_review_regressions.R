test_that("boolean rendering matches numeric and string Python values", {
  for (v in list(TRUE, 1, "true")) expect_equal(.format_apsim_value(v, list(apsim_type="boolean")), "true")
  for (v in list(FALSE, 0, "false")) expect_equal(.format_apsim_value(v, list(apsim_type="boolean")), "false")
  expect_error(.format_apsim_value("invalid", list(apsim_type="boolean")), "boolean")
  expect_error(.format_apsim_value(Inf, list()), "finite")
})

test_that("experiment overrides replace common target specifications", {
  cfg <- list(apsim=list(experiments=list(E=list(file="x.apsimx",
    overrides=list(path=list(value=3)))), overrides=list(path=list(value=1, operation="append"))))
  expect_equal(.render_apsim_override("path", .apsim_overrides(cfg,"E")$path), "path=3")
})

test_that("nonfinite integer parameters are rejected", {
  for (value in c(Inf, -Inf, NaN)) {
    expect_error(.format_apsim_value(value, list(apsim_type="integer")), "finite")
  }
  expect_equal(.format_apsim_value(3000000000, list(apsim_type="integer")), "3000000000")
})

test_that("SQLite reports retain precision over rounded CSV", {
  root <- tempfile("apsim-precision-"); dir.create(root)
  exact <- 1.234567891
  connection <- DBI::dbConnect(RSQLite::SQLite(), file.path(root, "candidate.db"))
  DBI::dbWriteTable(connection, "Daily", data.frame(Date="2000-01-02", LAI=exact))
  DBI::dbDisconnect(connection)
  write.csv(data.frame(Date="2000-01-02", LAI=round(exact,3)),
            file.path(root,"candidate.Daily.csv"), row.names=FALSE)
  expect_equal(.read_apsim_report(root,"candidate","Daily")$LAI, exact, tolerance=1e-12)
})
