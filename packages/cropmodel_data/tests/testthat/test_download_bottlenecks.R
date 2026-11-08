test_that("GridMET metadata preserves leap years and rejects duplicate coordinates", {
  path <- tempfile(fileext = ".nc")
  day <- ncdf4::ncdim_def("day", "days since 1900-01-01 00:00:00", 30680 + 0:365)
  variable <- ncdf4::ncvar_def("pr", "mm", list(day), -999)
  nc <- ncdf4::nc_create(path, variable); ncdf4::ncvar_put(nc, variable, rep(0,366)); ncdf4::nc_close(nc)
  expect_equal(as.vector(.gridmet_calendar(path,366)), as.vector(seq(as.Date("1984-01-01"),as.Date("1984-12-31"),by="day")))
  expect_error(.gridmet_calendar(path,365), "Invalid")
  nc <- ncdf4::nc_open(path,write=TRUE); ncdf4::ncvar_put(nc,"day",rep(30680,366)); ncdf4::nc_close(nc)
  expect_error(.gridmet_calendar(path,366), "Invalid")
  unlink(path)
})

test_that("bulk parser preserves adjacent fields and rejects truncated rows", {
  row <- paste0("1984001",paste(sprintf("%6.1f",c(20,-100,-100,0,5,50,100)),collapse=""))
  expect_equal(.weather_repair_parse_daily_rows(rep(row,3))$TMIN, rep(-100,3))
  expect_equal(.weather_repair_parse_daily_rows(row)$TMIN, -100)
  expect_error(.weather_repair_parse_daily_rows("1984001 20 30 10 0 5 50"),"Malformed")
})

test_that("SSL transient errors use bounded backoff", {
  for (msg in c("SSL connect error","SSL handshake failed","TLS handshake failed","unexpected EOF")) {
    waits <- numeric()
    expect_error(.provider_retry(function() stop(msg),sleep=function(x) waits <<- c(waits,x)),class="dssat_connectivity_error")
    expect_equal(waits,c(5,10,20,40))
  }
  waits <- numeric()
  expect_error(.provider_retry(function() stop("SSL certificate verification failed"),sleep=function(x) waits <<- c(waits,x)),"certificate")
  expect_length(waits,0)
})

test_that("hybrid cache validates coordinates and preserves wind run", {
  parent <- tempfile(); dir.create(parent)
  output <- file.path(parent,"study_NASA_POWER_CHIRPS_grid1"); dir.create(output)
  base <- file.path(parent,"study_NASA_POWER_grid1"); dir.create(base)
  path <- file.path(base,"p.WTH")
  lines <- c("$WEATHER DATA: NASA-POWER (Point ID: p)","@ INSI LAT LONG ELEV TAV AMP REFHT WNDHT",
             " NASA 32.0000 -90.0000 -99 20 10 2 2","@ DATE SRAD TMAX TMIN RAIN TDEW RH2M WIND",
             vapply(1:2,function(i) paste0(sprintf("2024%03d",i),paste(sprintf("%6.1f",c(20,30,10,1,5,50,172.8)),collapse="")),character(1)))
  writeLines(lines,path)
  result <- .hybrid_cached_power(output,"p",32,-90,"2024-01-01","2024-01-02")
  expect_equal(result$WIND,c(172.8,172.8))
  expect_equal(result$YEAR,c(2024L,2024L))
  expect_null(.hybrid_cached_power(output,"p",33,-90,"2024-01-01","2024-01-02"))
  expect_null(.hybrid_cached_power(output,"p",32,-90,"2024-01-01","2024-01-03"))
  expect_identical(readLines(path),lines)
  unlink(parent,recursive=TRUE)
})

test_that("hybrid batches skip completed points", {
  output <- tempfile(); dir.create(output); writeLines("completed",file.path(output,"a.WTH"))
  batches <- list()
  old <- .process_weather_nasapower_chirps_batch
  # Public function resolves its private helper in the package namespace.
  testthat::local_mocked_bindings(.process_weather_nasapower_chirps_batch=function(shapefile, ...) {
    batches[[length(batches)+1L]] <<- shapefile$id
  }, .package="cropmodeldata")
  cropmodeldata::process_weather_nasapower_chirps(data.frame(id=c("a","b","c")),2024,2024,output,"id","lat","lon",1,"log","nc",chunk_size=1L)
  expect_equal(batches,list("b","c"))
  unlink(output,recursive=TRUE)
})


test_that("hybrid writer merges cached rain without converting wind twice", {
  testthat::local_mocked_bindings(get_power=function(...) stop("Unexpected POWER network request"), .package="nasapower")
  testthat::local_mocked_bindings(.download_valid_chirps=function(...) stop("Unexpected CHIRPS download"), .package="cropmodeldata")
  parent <- tempfile(); dir.create(parent)
  on.exit(unlink(parent,recursive=TRUE))
  output <- file.path(parent,"study_NASA_POWER_CHIRPS_grid1")
  base <- file.path(parent,"study_NASA_POWER_grid1"); dir.create(base)
  cache <- file.path(parent,"nc"); dir.create(cache)
  dates <- seq(as.Date("2024-01-01"),as.Date("2024-12-31"),by="day")
  lines <- c("$WEATHER DATA: NASA-POWER (Point ID: p)","@ INSI LAT LONG ELEV TAV AMP REFHT WNDHT",
             " NASA 32.0000 -90.0000 -99 20 10 2 2","@ DATE SRAD TMAX TMIN RAIN TDEW RH2M WIND",
             paste0(format(dates,"%Y%j"),paste(sprintf("%6.1f",c(20,30,10,1,5,50,172.8)),collapse="")))
  path <- file.path(base,"p.WTH"); writeLines(lines,path)
  raster <- terra::rast(nrows=2,ncols=2,nlyrs=366,xmin=-91,xmax=-89,ymin=31,ymax=33,crs="EPSG:4326")
  terra::values(raster) <- 9
  terra::time(raster) <- dates
  terra::writeCDF(raster,file.path(cache,"chirps-v2.0.2024.days_p25.nc"),varname="precip",overwrite=TRUE)
  cropmodeldata::process_weather_nasapower_chirps(data.frame(id="p",lat=32,lon=-90),2024,2024,
    output,"id","lat","lon",1,file.path(parent,"errors.log"),cache)
  expect_true(file.exists(file.path(output,"p.WTH")))
  result <- .weather_repair_parse_wth(file.path(output,"p.WTH"))$dat
  expect_equal(result$RAIN,rep(9,366))
  expect_equal(result$WIND,rep(172.8,366))
  expect_identical(readLines(path),lines)
})
