# Mirrors test_daily_weather_definitions.py.
with_setting <- function(settings, code) {
  testthat::with_mocked_bindings(code, .cropmodeldata_config_get = function(path, default = NULL) {
    value <- settings[[sub(".*\\.", "", path)]]
    if (is.null(value)) default else value
  }, .package = "cropmodeldata")
}

test_that("AgERA5 humidity is a daily mean from the dew point", {
  wd <- data.frame(TMAX = c(30, 10), TMIN = c(10, 10), TDEW = c(10, 12), RH2M = c(35, 90))
  expect_equal(.agera5_daily_rh2m(wd), c(100 * 1.228 / 2.338, 100), tolerance = 0.002)
  expect_equal(with_setting(list(rh2m = "15h"), .agera5_daily_rh2m(wd)), c(35, 90))
  expect_error(with_setting(list(rh2m = "noon"), .agera5_daily_rh2m(wd)), "rh2m")
})

test_that("Open-Meteo asks for the configured day and refreshes files from another one", {
  out <- tempfile(); dir.create(out); on.exit(unlink(out, recursive = TRUE))
  points <- sf::st_sf(ID = "1", LAT = 42, LONG = -93, geometry = sf::st_sfc(sf::st_point(c(-93, 42)), crs = 4326))
  sent <- character()
  run <- function(settings) with_setting(settings, testthat::with_mocked_bindings(
    process_weather_openmeteo(points, 2020, 2020, out, "ID", "LAT", "LONG", 1, file.path(out, "log.txt")),
    GET = function(url, query, ...) {
      sent <<- c(sent, query$timezone)
      days <- seq(as.Date(query$start_date), as.Date(query$end_date), by = "day"); n <- length(days)
      daily <- list(time = as.character(days), shortwave_radiation_sum = rep(12, n),
                    temperature_2m_max = rep(20, n), temperature_2m_min = rep(8, n),
                    precipitation_sum = rep(1, n), wind_speed_10m_mean = rep(3, n),
                    dew_point_2m_mean = rep(7, n), relative_humidity_2m_mean = rep(65, n))
      structure(list(url = url, status_code = 200L, headers = list(`content-type` = "application/json"),
                     content = charToRaw(as.character(jsonlite::toJSON(list(daily = daily))))), class = "response")
    }, .package = "httr"))
  header <- function() readLines(file.path(out, "1.WTH"), n = 1)
  invisible(utils::capture.output(suppressMessages({
    run(list()); expect_match(header(), "days: auto", fixed = TRUE)
    run(list())                                    # same setting: reused
    run(list(timezone = "UTC"))                    # other setting: fetched again
  })))
  expect_equal(sent, c("auto", "UTC"))
  expect_match(header(), "days: UTC", fixed = TRUE)
})
