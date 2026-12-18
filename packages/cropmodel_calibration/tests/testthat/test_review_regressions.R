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

test_that("neutral_objective handles NA simulated units, dated scalars, and timeseries kind filtering", {
  cfg <- list(
    model = list(platform = "apsim_ng"),
    engine = list(timeseries_outputs = list(LAI = "LAI"), scalar_outputs = list(grain_yield = "Yield")),
    objective = list(weights = list(), error_model = list(), missing_simulation_penalty = 1000)
  )
  obs <- data.frame(
    exp_id = c("E1", "E1"),
    treatment = c(1L, 1L),
    variable = c("LAI", "grain_yield"),
    kind = c("timeseries", "scalar"),
    date = as.Date(c("2000-01-02", "2000-01-02")),
    value = c(4, 20),
    unit = c("m2/m2", "kg/ha"),
    sigma = c(0.2, 1.0),
    weight = c(1, 1),
    stringsAsFactors = FALSE
  )
  simulated <- data.frame(
    exp_id = c("E1", "E1", "E1"),
    treatment = c(1L, 1L, 1L),
    variable = c("LAI", "LAI", "Yield"),
    kind = c("timeseries", "scalar", "scalar"),
    date = as.Date(c("2000-01-02", "2000-01-02", "2000-01-02")),
    value = c(4, 99, 20),
    unit = c(NA_character_, NA_character_, NA_character_),
    stringsAsFactors = FALSE
  )
  res <- cropmodelcalibration:::.adapter_residuals(list(E1 = list(simulated = simulated)), obs, cfg)
  expect_equal(res$sim, c(4, 20))
  expect_equal(res$date, as.Date(c("2000-01-02", "2000-01-02")))
})
