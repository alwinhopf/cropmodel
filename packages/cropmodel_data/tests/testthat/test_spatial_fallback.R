test_that("land-mask candidates obey radius, class and cell bounds", {
  centre <- sf::st_as_sf(data.frame(x=-85,y=32),coords=c("x","y"),crs=4326)
  xy <- sf::st_coordinates(sf::st_transform(centre,5070))
  r <- terra::rast(nrows=5,ncols=5,xmin=xy[1]-625,xmax=xy[1]+625,
                   ymin=xy[2]-625,ymax=xy[2]+625,crs="EPSG:5070")
  terra::values(r) <- c(0,0,0,0,0,0,82,0,82,0,0,82,0,82,0,0,0,41,0,0,0,0,0,0,0)
  file <- tempfile(fileext=".tif"); on.exit(unlink(file),add=TRUE)
  terra::writeRaster(r,file,overwrite=TRUE)
  candidates <- nearest_land_candidates(-85,32,file,c(82),500)
  expect_equal(nrow(candidates),4)
  expect_true(all(diff(candidates$distance_m)>=0))
  expect_true(all(candidates$distance_m<=500))
  expect_equal(nrow(nearest_land_candidates(-85,32,file,c(82),100)),0)
  expect_equal(nrow(nearest_land_candidates(-85,32,file,c(82),500,cell_size_m=200)),0)
})

test_that("native wrapper preserves IDs and merges mappings after complete sampling", {
  centre <- sf::st_as_sf(data.frame(ID="00000001",x=-85,y=32,LONG=-85,LAT=32),coords=c("x","y"),crs=4326)
  xy <- sf::st_coordinates(sf::st_transform(centre,5070))
  r <- terra::rast(nrows=3,ncols=3,xmin=xy[1]-375,xmax=xy[1]+375,ymin=xy[2]-375,ymax=xy[2]+375,crs="EPSG:5070")
  terra::values(r) <- c(0,82,0,82,0,82,0,82,0)
  work <- tempfile();dir.create(work);on.exit(unlink(work,recursive=TRUE),add=TRUE)
  mask <- file.path(work,"land.tif");terra::writeRaster(r,mask)
  output <- file.path(work,"soils");dir.create(output)
  mapping <- file.path(work,"mapping.csv")
  write.csv(data.frame(ID="00000002",SOIL_ID="00000002"),mapping,row.names=FALSE)
  calls <- 0L
  provider <- function(grid_points,output_dir_csv,output_dir_individual,n_cores,id_col,lat_col,long_col) {
    calls <<- calls+1L
    if(calls==1L) stop("No usable soil data for any point (all coordinates returned null). Check coordinates or try SOILGRIDS_10K / SSURGO.")
    loc <- sf::st_coordinates(sf::st_transform(grid_points,4326))
    profile <- data.frame(ID=rep(grid_points[[id_col]][1],6),latitude=loc[2],longitude=loc[1],
      depth_bottom=c(5,15,30,60,100,200),depth_center=c(2.5,10,22.5,45,80,150),
      clay=20,silt=30,bd=1.3,SLLL=.1,SDUL=.25,SSAT=.45,SSKS=1,oc_pct=1,ph=6)
    format_dssat_sol_file_polaris(profile,output_dir_individual)
    write.csv(data.frame(ID=grid_points[[id_col]],SOIL_ID=grid_points[[id_col]]),output_dir_csv,row.names=FALSE)
  }
  wrapped <- spatial_fallback_provider(provider,list(enabled=TRUE,land_mask=mask,land_values=82,log_file=file.path(work,"sampling.log")))
  wrapped(centre,mapping,output,1,"ID","LAT","LONG")
  expect_equal(calls,2L)
  expect_null(soil_file_issue(file.path(output,"00000001.SOL")))
  expect_equal(sort(read.csv(mapping,colClasses="character")$ID),c("00000001","00000002"))
  expect_equal(sf::st_coordinates(centre)[1,],c(X=-85,Y=32))
  expect_true(grepl("sampling fallback",readLines(file.path(work,"sampling.log"))))
  unlink(file.path(output,"00000001.SOL"));calls <- 0L
  no_mask <- spatial_fallback_provider(provider,list(enabled=TRUE,mode="nearest_valid",max_distance_m=100,search_step_m=50))
  do.call(no_mask,list(grid_points=centre,output_dir_csv=mapping,output_dir_individual=output,n_cores=1,id_col="ID",lat_col="LAT",long_col="LONG"))
  expect_equal(calls,2L)
  expect_null(soil_file_issue(file.path(output,"00000001.SOL")))
})

test_that("transport outcomes prevent spatial substitution and disabled is transparent", {
  work <- tempfile();dir.create(work);on.exit(unlink(work,recursive=TRUE),add=TRUE)
  grid <- sf::st_as_sf(data.frame(ID="00000001",x=-85,y=32),coords=c("x","y"),crs=4326)
  calls <- 0L
  provider <- function(gridfile,output_sol_dir,id_col) {
    calls <<- calls+1L
    record_provider_outcome(output_sol_dir,"00000001","retryable","network timeout")
    123
  }
  wrapped <- spatial_fallback_provider(provider,list(enabled=TRUE,land_mask="not_needed.tif",land_values=82))
  expect_equal(wrapped(grid,work,"ID"),123)
  expect_equal(calls,1L)
  expect_equal(spatial_fallback_provider(provider,list(enabled=FALSE))(grid,work,"ID"),123)
  expect_equal(calls,2L)
})

test_that("POLARIS complete profile requirement applies before writing", {
  data <- data.frame(ID="00000001",depth_bottom=c(5,15,30,60,100))
  expect_error(format_dssat_sol_file_polaris(data,tempdir()),"Incomplete POLARIS")
})


testthat::test_that("nearest valid mode needs no mask and bounds its search", {
  candidates <- nearest_input_candidates(-85,32,max_distance_m=100,search_step_m=50)
  testthat::expect_equal(nrow(candidates),12)
  testthat::expect_true(all(diff(candidates$distance_m)>=0))
  testthat::expect_true(all(candidates$distance_m<=100))
  testthat::expect_equal(nrow(nearest_input_candidates(-85,32,100,50,cell_size_m=10)),0)
  testthat::expect_error(nearest_input_candidates(-85,32,search_step_m=0),"step")
  config <- list(input_fallback_enabled=TRUE,input_fallback_mode="nearest_valid")
  testthat::expect_false(identical(fallback_policy_key(config),fallback_policy_key(modifyList(config,list(input_fallback_mode="nearest_valid_land")))))
  testthat::expect_equal(fallback_policy_key(config),fallback_policy_key(modifyList(config,list(input_fallback_land_mask="unused.tif",input_fallback_land_values=list(82)))))
  testthat::expect_error(fallback_policy_key(modifyList(config,list(input_fallback_mode="typo"))),"mode")
})


test_that("do.call weather contracts work through an alias and missing output directory", {
  work<-tempfile();on.exit(unlink(work,recursive=TRUE),add=TRUE)
  grid<-sf::st_as_sf(data.frame(ID="00000001",x=-85,y=32),coords=c("x","y"),crs=4326)
  calls<-0L
  processor<-function(shapefile,start_year,end_year,output_dir,id_col="ID",lat_col="LAT",lon_col="LONG",n_cores=1,log_file=NULL) {
    expect_s3_class(shapefile,"sf");expect_equal(start_year,2000);expect_equal(lon_col,"LONG")
    calls<<-calls+1L
    record_provider_outcome(output_dir,"00000001","retryable","test network timeout")
    123
  }
  .weather_fn<-spatial_fallback_provider(processor,list(enabled=TRUE,mode="nearest_valid"))
  expect_equal(do.call(.weather_fn,list(shapefile=grid,start_year=2000,end_year=2000,output_dir=work,lon_col="LONG",n_cores=1,log_file="log")),123)
  expect_equal(calls,1L)
  expect_error(do.call(.weather_fn,list(shapefile=grid,start_year=2000,end_year=2000,output_dir=NULL)),"directory")
})


test_that("provider-managed missing formals remain missing in wrapper", {
  grid<-sf::st_as_sf(data.frame(ID="00000001",x=-85,y=32),coords=c("x","y"),crs=4326)
  work<-tempfile();on.exit(unlink(work,recursive=TRUE),add=TRUE)
  provider<-function(gridfile,output_sol_dir,id_col="ID",format_sql_func) {
    expect_true(missing(format_sql_func))
    record_provider_outcome(output_sol_dir,"00000001","retryable","test timeout")
    123
  }
  expect_equal(spatial_fallback_provider(provider,list(enabled=TRUE,mode="nearest_valid"))(grid,work),123)
})


test_that("registration loop freezes each provider and its options", {
  providers <- list(first=function(...) "first", second=function(...) "second")
  wrapped <- list()
  for (name in names(providers)) {
    options <- list(enabled=FALSE)
    wrapped[[name]] <- spatial_fallback_provider(providers[[name]], options)
  }
  options$enabled <- TRUE
  expect_equal(wrapped$first(), "first")
  expect_equal(wrapped$second(), "second")
})


test_that("batch transport failure does not suppress known no-data fallback", {
  root<-tempfile();dir.create(root);on.exit(unlink(root,recursive=TRUE),add=TRUE)
  grid<-sf::st_as_sf(data.frame(ID=c("A","B"),x=c(-85,-86),y=c(32,33)),coords=c("x","y"),crs=4326)
  calls<-list()
  provider<-function(gridfile,output_sol_dir,id_col) {
    calls[[length(calls)+1L]]<<-as.character(gridfile[[id_col]])
    if(nrow(gridfile)==2) {
      record_provider_outcome(output_sol_dir,"A","outside_coverage","outside coverage")
      record_provider_outcome(output_sol_dir,"B","retryable","connection timeout")
      writeLines("connection timeout for B",file.path(output_sol_dir,"errors.log"))
    }
  }
  spatial_fallback_provider(provider,list(enabled=TRUE,mode="nearest_valid",max_candidates=1))(grid,root,"ID")
  expect_equal(calls,list(c("A","B"),"A"))
  expect_equal(provider_outcomes(root)$B$status,"retryable")
})


test_that("adaptive relative search reaches outer radius while retaining close candidates", {
  x <- nearest_input_candidates(-85,32,30000,cell_size_m=300000,adaptive=TRUE)
  expect_equal(min(x$distance_m),50)
  expect_gt(max(x$distance_m),29000)
  expect_lt(nrow(x),10000)
  expect_true(all(diff(x$distance_m)>=0))
})

test_that("relative radius reaches provider wrapper with exact-site fixed fallback", {
  for (resolution in c(200000,5000,0)) {
    seen <- NULL
    testthat::local_mocked_bindings(nearest_input_candidates=function(...) {seen <<- list(...);data.frame()},.package="cropmodeldata")
    grid<-sf::st_as_sf(data.frame(ID="A",x=-85,y=32),coords=c("x","y"),crs=4326)
    provider<-function(gridfile,output_dir,id_col,start_year,end_year) NULL
    out<-tempfile();dir.create(out)
    spatial_fallback_provider(provider,list(enabled=TRUE,mode="nearest_valid",resolution_fraction=.1,resolution_m=resolution,max_distance_m=1000))(grid,out,"ID",2020,2020)
    expect_equal(seen$max_distance_m,if(resolution>0) resolution*.1 else 1000)
    expect_true(seen$adaptive)
    unlink(out,recursive=TRUE)
  }
})


test_that("gNATSGO reports network failures beside inputs and never relocates them", {
  calls<-0L
  testthat::local_mocked_bindings(gnatsgo_mukey_at_point=function(...) {
    calls<<-calls+1L;list(ok=FALSE,mukey=NA_character_,error="WCS returned non-raster HTML")
  },.package="cropmodeldata")
  root<-tempfile();dir.create(root);on.exit(unlink(root,recursive=TRUE),add=TRUE)
  grid<-sf::st_as_sf(data.frame(ID="00000001",LAT=32,LONG=-85),coords=c("LONG","LAT"),remove=FALSE,crs=4326)
  provider<-spatial_fallback_provider(cropmodeldata::process_soils_gnatsgo,list(enabled=TRUE,mode="nearest_valid",max_distance_m=100,search_step_m=50))
  provider(grid_points=grid,output_dir_csv=file.path(root,"mapping.csv"),output_dir_individual=file.path(root,"inputs"),n_cores=1,id_col="ID",lat_col="LAT",long_col="LONG")
  expect_equal(calls,1L)
  expect_equal(provider_outcomes(file.path(root,"inputs"))[["00000001"]]$status,"retryable")
})

test_that("spatial_fallback_provider enforces within-cell bounds and promotes no_data to outside_coverage", {
  lon0 <- -89.0
  lat0 <- 34.0
  pt5070 <- sf::st_transform(sf::st_sfc(sf::st_point(c(lon0, lat0)), crs = 4326), 5070)
  xy <- sf::st_coordinates(pt5070)
  cx <- xy[1, 1]
  cy <- xy[1, 2]

  tmp_dir <- tempfile("fb_cell_")
  dir.create(tmp_dir, recursive = TRUE)
  on.exit(unlink(tmp_dir, recursive = TRUE), add = TRUE)

  r <- terra::rast(
    xmin = cx - 15000, xmax = cx + 15000,
    ymin = cy - 15000, ymax = cy + 15000,
    resolution = 1000, crs = "EPSG:5070"
  )
  coords <- terra::crds(r, na.rm = FALSE)
  vals <- ifelse(coords[, 1] >= (cx + 7000) & abs(coords[, 2] - cy) <= 1500, 1L, 0L)
  terra::values(r) <- vals
  mask_tif <- file.path(tmp_dir, "land_mask.tif")
  terra::writeRaster(r, mask_tif, overwrite = TRUE)

  c10 <- nearest_land_candidates(lon0, lat0, mask_tif, 1L, max_distance_m = 15000, cell_size_m = 10000)
  expect_equal(nrow(c10), 0L)
  c25 <- nearest_land_candidates(lon0, lat0, mask_tif, 1L, max_distance_m = 15000, cell_size_m = 25000)
  expect_gt(nrow(c25), 0L)

  dates_2023 <- seq.Date(as.Date("2023-01-01"), as.Date("2023-12-31"), by = "day")
  valid_df <- data.frame(
    DATE = format(dates_2023, "%Y%j"),
    YEAR = as.integer(format(dates_2023, "%Y")),
    MM = as.integer(format(dates_2023, "%m")),
    SRAD = 15.0, TMAX = 24.0, TMIN = 12.0, RAIN = 0.0,
    TDEW = 10.0, RH2M = 60.0, WIND = 2.0,
    stringsAsFactors = FALSE
  )

  run_case <- function(out_dir, samp_m, opts) {
    dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
    tested <- list()
    fake_weather <- function(shapefile, start_year, end_year, output_dir,
                             id_col = "ID", lat_col = "LAT", lon_col = "LONG",
                             n_cores = 1L, log_file = NULL) {
      for (i in seq_len(nrow(shapefile))) {
        pid <- as.character(shapefile[[id_col]][i])
        la <- as.numeric(shapefile[[lat_col]][i])
        lo <- as.numeric(shapefile[[lon_col]][i])
        p5070 <- sf::st_coordinates(sf::st_transform(sf::st_sfc(sf::st_point(c(lo, la)), crs = 4326), 5070))
        px <- p5070[1, 1]
        py <- p5070[1, 2]
        tested[[length(tested) + 1L]] <<- c(px, py)
        if (px >= cx + 6000) {
          cropmodeldata:::weather_write_wth(valid_df, pid, la, lo, output_dir, "TEST", "TEST")
          record_provider_outcome(output_dir, pid, "success")
        } else {
          record_provider_outcome(output_dir, pid, "no_data", "masked cell")
        }
      }
    }
    df_pts <- data.frame(ID = "00000001", LAT = lat0, LONG = lon0, stringsAsFactors = FALSE)
    if (!is.null(samp_m)) df_pts$SAMP_M <- samp_m
    shp <- sf::st_sf(df_pts, geometry = sf::st_sfc(sf::st_point(c(lon0, lat0)), crs = 4326))
    wrapped <- spatial_fallback_provider(fake_weather, opts)
    wrapped(shp, 2023L, 2023L, out_dir, id_col = "ID", lat_col = "LAT", lon_col = "LONG",
            n_cores = 1L, log_file = file.path(out_dir, "fb.log"))
    tested
  }

  out_samp <- file.path(tmp_dir, "out_samp_10km")
  tested_a <- run_case(out_samp, 10000, list(enabled = TRUE, mode = "nearest_valid", max_distance_m = 15000, search_step_m = 2000))
  expect_gt(length(tested_a), 0L)
  expect_true(all(vapply(tested_a, function(p) max(abs(p[1] - cx), abs(p[2] - cy)) <= 5000 + 1e-6, logical(1))))
  expect_false(file.exists(file.path(out_samp, "00000001.WTH")))
  expect_equal(provider_outcomes(out_samp)[["00000001"]]$status, "outside_coverage")

  out_res <- file.path(tmp_dir, "out_res_10km")
  tested_b <- run_case(out_res, NULL, list(enabled = TRUE, mode = "nearest_valid", max_distance_m = 15000, search_step_m = 2000, resolution_m = 10000))
  expect_gt(length(tested_b), 0L)
  expect_true(all(vapply(tested_b, function(p) max(abs(p[1] - cx), abs(p[2] - cy)) <= 5000 + 1e-6, logical(1))))
  expect_false(file.exists(file.path(out_res, "00000001.WTH")))
  expect_equal(provider_outcomes(out_res)[["00000001"]]$status, "outside_coverage")

  out_25k <- file.path(tmp_dir, "out_25km")
  run_case(out_25k, NULL, list(enabled = TRUE, mode = "nearest_valid", max_distance_m = 15000, search_step_m = 2000, resolution_m = 25000))
  expect_true(file.exists(file.path(out_25k, "00000001.WTH")))
  expect_equal(provider_outcomes(out_25k)[["00000001"]]$status, "success")
})
