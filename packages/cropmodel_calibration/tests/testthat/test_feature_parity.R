.parity_cfg <- function() list(model=list(platform="apsim_ng"),
  engine=list(timeseries_outputs=list(LAI="LAI"), scalar_outputs=list(grain_yield="Yield")),
  apsim=list(reports=list(timeseries=list(table="Daily", date_column="Date"), scalar=list(table="Final"))),
  objective=list(weights=list(), error_model=list(), missing_simulation_penalty=1000))
test_that("APSIM SQLite reports match CSV and preserve units", {
  root <- tempfile(); dir.create(root)
  connection <- DBI::dbConnect(RSQLite::SQLite(), file.path(root, "candidate.db"))
  DBI::dbWriteTable(connection, "Daily", data.frame(Date="2000-01-02", LAI=4))
  DBI::dbWriteTable(connection, "Final", data.frame(Yield=20))
  DBI::dbDisconnect(connection)
  cfg <- .parity_cfg()
  result <- parse_apsim_reports(root, "candidate", cfg, "E1", 1L)
  expect_equal(sort(result$simulated$value), c(4,20))
})

test_that("late observations obey the same explicit carry-forward policy", {
  cfg <- .parity_cfg()
  obs <- data.frame(exp_id="E1", treatment=1L, variable="LAI", kind="timeseries", date=as.Date("2000-01-02"), value=4, sigma=.2, weight=1)
  obs$date <- as.Date("2000-01-03")
  simulated <- data.frame(exp_id="E1", treatment=1L, variable="LAI", kind="timeseries",
      date=as.Date("2000-01-02"), value=4, unit="m2/m2")
  results <- list(E1=list(simulated=simulated))
  expect_true(cropmodelcalibration:::.adapter_residuals(results, obs, cfg)$missing_simulation)
  cfg$objective$timeseries_after_simulation_policy <- "carry_forward"
  expect_equal(cropmodelcalibration:::.adapter_residuals(results, obs, cfg)$sim, 4)
  obs$unit <- "kg/ha"
  expect_error(cropmodelcalibration:::.adapter_residuals(results, obs, cfg), "Unit mismatch")
  obs$unit <- "m2/m2"; obs$date <- as.Date("2000-01-02")
  results$E1$simulated <- rbind(simulated, simulated)
  expect_error(cropmodelcalibration:::.adapter_residuals(results, obs, cfg), "Ambiguous")
})

test_that("native forecast reads APSIM neutral daily outputs", {
  simulated <- data.frame(exp_id="E1", treatment=1L, variable="LAI", kind="timeseries",
      date=as.Date("2000-01-02"), value=4)
  curve <- forecast_curve(list(simulated=simulated), list(engine=list(timeseries_outputs=list(LAI="LAI"))), "LAI")
  expect_equal(curve$LAI, 4)
  expect_equal(curve$date, as.Date("2000-01-02"))
})

test_that("APSIM ingests shared UAV observation sources", {
  root <- tempfile(); dir.create(root)
  csv <- file.path(root, "uav.csv")
  utils::write.csv(data.frame(exp_id="E1",treatment=1L,variable="LAID",date="2000-01-02",value=4), csv, row.names=FALSE)
  cfg <- .parity_cfg()
  cfg$apsim$executable <- unname(Sys.which("Rscript"))
  cfg$apsim$experiments <- list(E1=list(file="not-run.apsimx",units=list(1L)))
  cfg$experiments <- list("E1")
  cfg$source <- list()
  cfg$observation_sources <- list(uav_multispectral=list(active=TRUE,data_path=csv))
  cfg$engine$timeseries_outputs <- list(LAID="LAI")
  setup <- .setup_apsim_adapter(cfg)
  expect_equal(setup$observations$table$value, 4)
  expect_equal(setup$observations$table$variable, "LAID")
})
