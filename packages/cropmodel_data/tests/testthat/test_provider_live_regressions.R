testthat::test_that("ERA5 request uses current CDS date range", {
  req <- .build_era5_land_request(31,-83,as.Date("2019-01-01"),as.Date("2021-12-31"),"weather.csv")
  testthat::expect_identical(req$date,"2019-01-01/2021-12-31")
})

testthat::test_that("ERA5 grouped CSV archive joins timestamps and rejects mismatches", {
  path<-testthat::test_path("..","fixtures","era5_groups.zip")
  hourly<-.read_era5_land_hourly_csv(path)
  testthat::expect_equal(nrow(hourly),24)
  daily<-.aggregate_era5_land_to_daily(hourly,"2020-01-01","2020-01-01")
  testthat::expect_equal(unlist(daily[1,c("SRAD","RAIN","TMAX","TMIN","WIND")],use.names=FALSE),c(24,24,16.85,16.85,5))
  path<-testthat::test_path("..","fixtures","era5_groups_mismatch.zip")
  testthat::expect_error(.read_era5_land_hourly_csv(path),"coverage")
})

testthat::test_that("USDA saturation retains supplied organic-soil water limits", {
  row<-data.frame(sand_pct=12,clay_pct=15,om_pct=60,bulk_density=.29,
    wfifteenbar_r=15,wthirdbar_r=52,wsatiated_r=64)
  result<-soil_usda_hydraulics(row)
  testthat::expect_equal(unlist(result[1,c("SLLL","SDUL","SSAT")],use.names=FALSE),c(.15,.52,.64))
  provenance<-jsonlite::fromJSON(result$hydraulic_provenance)
  testthat::expect_equal(provenance$SSAT$input_method,"NRCS_wsatiated_r")
  row$wsatiated_r<-40
  testthat::expect_error(soil_usda_hydraulics(row),"require")
})

testthat::test_that("GHCN candidates need all core elements over the requested years", {
  line<-function(sid,element,first,last) sprintf("%-11s %8.4f %9.4f %-4s %4d %4d",sid,31,-83,element,first,last)
  lines<-c("invalid",line("RAIN","PRCP",1900,2025),
    vapply(c("TMAX","TMIN","PRCP"),function(v) line("OLD",v,1950,2018),character(1)),
    vapply(c("TMAX","TMIN","PRCP"),function(v) line("GOOD",v,1950,2025),character(1)))
  testthat::expect_equal(.ghcn_inventory_eligible(lines,2019,2021),"GOOD")
})

testthat::test_that("EOBS accepts current ZIP response and reuses full-variable cache", {
  testthat::skip_if_not_installed("ecmwfr")
  root<-tempfile();dir.create(root);on.exit(unlink(root,recursive=TRUE))
  fixture<-normalizePath(testthat::test_path("..","fixtures","eobs_variable.zip"))
  calls<-0L
  testthat::local_mocked_bindings(.cropmodeldata_ensure_cds_credentials=function(...) NULL,.package="cropmodeldata")
  testthat::local_mocked_bindings(wf_request=function(request,user,transfer,path,verbose) {
    calls<<-calls+1L
    testthat::expect_equal(request$grid_resolution,"0_1deg")
    testthat::expect_equal(request$version,"30_0e")
    testthat::expect_false(any(c("area","period","format") %in% names(request)))
    file.copy(fixture,file.path(path,request$target))
  },.package="ecmwfr")
  first<-.eobs_download_cds("tx",2020,2020,c(42,8,38,12),root)
  second<-.eobs_download_cds("tx",2019,2021,c(44,6,36,14),root)
  testthat::expect_true(file.exists(first))
  testthat::expect_equal(first,second)
  testthat::expect_equal(calls,1L)
})
