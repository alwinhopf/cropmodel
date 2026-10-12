test_that("repair occurs before original and fallback weather validation", {
  for (missing_original in c(FALSE,TRUE)) {
    work <- tempfile(); dir.create(work)
    grid <- sf::st_as_sf(data.frame(ID="A",x=-85,y=32),coords=c("x","y"),crs=4326)
    calls <- 0L
    provider <- function(gridfile,output_dir,id_col,start_year,end_year) {
      calls <<- calls+1L
      if (missing_original && calls==1L) return(NULL)
      dir.create(output_dir,showWarnings=FALSE)
      lines <- vapply(1:365,function(d) sprintf("%7s%6.1f%6.1f%6.1f%6.1f%6.1f%6.1f%6.1f",sprintf("2021%03d",d),20,15,16,0,10,70,-99),character(1))
      writeLines(c("$WEATHER DATA: fixture","@ INSI LAT LONG ELEV TAV AMP REFHT WNDHT"," TEST 32 -85 -99 15 2 -99 -99","@ DATE SRAD TMAX TMIN RAIN TDEW RH2M WIND",lines),file.path(output_dir,"A.WTH"))
    }
    settings <- list(enabled=TRUE,mode="nearest_valid",max_candidates=2,
      repair=function(directory,ids) repair_fallback_weather(directory,ids,list(repair_weather_temperature_inversions=TRUE,weather_repair_inversion_method="swap",weather_repair_max_inversion_c=2)))
    spatial_fallback_provider(provider,settings)(grid,work,"ID",2021,2021)
    expect_equal(calls,if(missing_original) 2L else 1L)
    expect_true(is_wth_valid(file.path(work,"A.WTH"),start_year=2021,end_year=2021))
    unlink(work,recursive=TRUE)
  }
})

test_that("Daymet server error splits years at original location", {
  calls <- list()
  testthat::local_mocked_bindings(.daymet_request_range=function(lat,lon,start_year,end_year) {
    calls[[length(calls)+1L]] <<- c(lat,lon,start_year,end_year)
    if (start_year != end_year) { e<-simpleError("Daymet HTTP 500");e$http_status<-500L;stop(e) }
    data.frame(year=start_year,yday=1)
  },.package="cropmodeldata")
  got <- cropmodeldata:::.daymet_download_range(36.08,-77.964,1984,1985)
  expect_equal(got$year,c(1984,1985))
  expect_length(calls,3)
  expect_true(all(vapply(calls,function(x) identical(x[1:2],c(36.08,-77.964)),logical(1))))
})

test_that("missing POLARIS and query failures remain distinct", {
  expect_equal(classify_provider_error("No usable POLARIS data for any point."),"no_data")
  expect_equal(classify_provider_error("POLARIS connection timed out"),"retryable")
  testthat::local_mocked_bindings(SDA_query=function(...) stop("offline"),.package="soilDB")
  expect_error(cropmodeldata:::robust_SDA_query_alderman("query",max_retries=1,retry_delay_seconds=0),"SDA query failed")
})

test_that("R lock excludes Python and releases cleanly", {
  python <- Sys.which("python")
  skip_if(!nzchar(python),"Python unavailable")
  directory <- tempfile();dir.create(directory)
  on.exit(unlink(directory,recursive=TRUE),add=TRUE)
  script <- file.path(directory,"probe.py")
  module <- normalizePath(testthat::test_path("..","..","python"),winslash="/")
  writeLines(c(sprintf("import sys;sys.path.insert(0,%s)",encodeString(module,quote='"')),
    "from cropmodel_data.input_lock import acquire_input_lock,release_input_lock",
    "try:","    lock=acquire_input_lock(sys.argv[1],0)","except TimeoutError:","    sys.exit(7)","release_input_lock(lock)"),script)
  lock <- acquire_input_lock(directory)
  on.exit(try(release_input_lock(lock),silent=TRUE),add=TRUE)
  expect_equal(suppressWarnings(system2(python,c(shQuote(script),shQuote(directory)),stdout=FALSE,stderr=FALSE)),7L)
  release_input_lock(lock);lock<-NULL
  expect_equal(system2(python,c(shQuote(script),shQuote(directory)),stdout=FALSE,stderr=FALSE),0L)
})
