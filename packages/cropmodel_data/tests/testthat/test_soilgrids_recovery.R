soilgrids_test_points <- function() sf::st_as_sf(data.frame(ID=c("A","B"),lon=c(-90,-89),lat=c(32,33)),coords=c("lon","lat"),crs=4326)

test_that("SoilGrids retries network errors and merges partial samples", {
  calls<-0L
  local_mocked_bindings(.soilgrids_read_vrt_layer=function(path,points) {
    if(grepl("clay_0-5cm",path)) {
      calls<<-calls+1L
      if(calls==1L) stop("SSL connection reset")
      return(if(calls==2L) c(100,NA) else c(NA,200))
    }
    c(100,200)
  },.package="cropmodeldata")
  result<-fetch_soilgrids_vrt(soilgrids_test_points(),"ID",retry_delay=0)
  expect_equal(calls,3L);expect_equal(nrow(result),72L)
  expect_equal(result$value[result$prop=="clay" & result$depth_label=="0-5cm"],c(100,200))
})

test_that("failed required SoilGrids layer preserves published files", {
  root<-tempfile();dir.create(root);on.exit(unlink(root,recursive=TRUE),add=TRUE)
  out<-file.path(root,"sol");provider_prepare_output(out,"process_soils_soilgrids_online")
  old<-file.path(out,"A.SOL");writeLines("previous profile",old)
  mapping<-file.path(root,"map.csv");writeLines("previous mapping",mapping)
  local_mocked_bindings(.soilgrids_read_vrt_layer=function(path,points) {
    if(grepl("sand_60-100cm",path)) stop("HTTP 503 tile unavailable")
    c(100,200)
  },.package="cropmodeldata")
  local_mocked_bindings(Sys.sleep=function(...) NULL,.package="base")
  expect_error(process_soils_soilgrids_online(soilgrids_test_points(),mapping,out,"ID",use_rest_api=FALSE),"sand 60-100cm.*HTTP 503")
  expect_equal(readLines(old),"previous profile");expect_equal(readLines(mapping),"previous mapping")
})

test_that("optional SoilGrids failure and clean nodata keep layer shape", {
  local_mocked_bindings(.soilgrids_read_vrt_layer=function(path,points) {
    if(grepl("cfvo_0-5cm",path)) stop("HTTP 503")
    if(grepl("clay_0-5cm",path)) return(c(NA_real_,NA_real_))
    c(100,200)
  },.package="cropmodeldata")
  result<-fetch_soilgrids_vrt(soilgrids_test_points(),"ID",retry_delay=0)
  expect_equal(nrow(result),72L)
  expect_true(all(is.na(result$value[result$depth_label=="0-5cm" & result$prop %in% c("cfvo","clay")])))
})

test_that("GDAL read warnings cannot publish zero soil attributes", {
  rr<-terra::rast(nrows=1,ncols=1,xmin=-91,xmax=-89,ymin=31,ymax=33,crs="EPSG:4326")
  points<-terra::vect(soilgrids_test_points())
  local_mocked_bindings(rast=function(...) rr,extract=function(...) {warning("TIFFReadEncodedTile failed: HTTP 503");data.frame(value=c(0,0))},.package="terra")
  expect_error(.soilgrids_read_vrt_layer("/vsicurl/test",points),"GDAL read warning.*HTTP 503")
})

test_that("optional missing SoilGrids attributes serialize as fixed-width -99", {
  out <- tempfile(); dir.create(out); on.exit(unlink(out, recursive=TRUE), add=TRUE)
  profile <- data.frame(ID="A", latitude=32, longitude=-90, depth_bottom=5,
    depth_center=2.5, sand=40, clay=20, bdod=1.3, soc_pct=1,
    SLLL=.12, SDUL=.25, SSAT=.45, silt=NA_real_, cfvo=NA_real_)
  for (missing in c(NA_real_, Inf, -99)) {
    profile$silt <- profile$cfvo <- missing
    format_dssat_sol_file(profile, out)
    expect_null(soil_file_issue(file.path(out, "A.SOL")))
    lines <- readLines(file.path(out, "A.SOL"))
    expect_equal(strsplit(trimws(lines[10]), "\\s+")[[1]][11:12], c("-99", "-99"))
  }
  lines[10] <- paste0(substr(lines[10], 1, 67), "   NA", substring(lines[10], 73))
  writeLines(lines, file.path(out, "A.SOL"))
  expect_match(soil_file_issue(file.path(out, "A.SOL")), "SLCF at 5 cm")
  repaired <- file.path(out, "repaired.SOL")
  repair_soil_file_format(file.path(out, "A.SOL"), repaired)
  expect_null(soil_file_issue(repaired))
  expect_match(readLines(file.path(out, "A.SOL"))[10], "   NA")
  lines[10] <- paste0(substr(lines[10],1,13), "   NA", substring(lines[10],19))
  writeLines(lines,file.path(out,"A.SOL"))
  expect_error(repair_soil_file_format(file.path(out,"A.SOL"),file.path(out,"required-missing.SOL")))
  profile$bdod <- Inf
  expect_error(format_dssat_sol_file(profile, out), "bdod at 5")
})

test_that("negative raw no-data and absent complete depths cannot publish profiles", {
  vals <- c(sand=400,clay=200,silt=400,soc=100,bdod=130,cfvo=0)
  raw <- expand.grid(ID=c("A","B"),depth_bottom=c(5,15,30,60,100,200),
                     prop=names(vals),stringsAsFactors=FALSE)
  raw$depth_label <- c("0-5cm","5-15cm","15-30cm","30-60cm","60-100cm","100-200cm")[match(raw$depth_bottom,c(5,15,30,60,100,200))]
  raw$depth_center <- c(2.5,10,22.5,45,80,150)[match(raw$depth_bottom,c(5,15,30,60,100,200))]
  raw$value <- unname(vals[raw$prop])
  raw$value[raw$ID=="B" & raw$depth_bottom==100] <- -32768
  local_mocked_bindings(fetch_soilgrids_vrt=function(...) raw,.package="cropmodeldata")
  out <- tempfile();dir.create(out);on.exit(unlink(out,recursive=TRUE),add=TRUE)
  sol <- file.path(out,"sol")
  process_soils_soilgrids_online(soilgrids_test_points(),file.path(out,"map.csv"),sol,"ID",use_rest_api=FALSE)
  expect_null(soil_file_issue(file.path(sol,"A.SOL")))
  expect_false(file.exists(file.path(sol,"B.SOL")))
  expect_equal(read.csv(file.path(out,"map.csv"))$ID,"A")
  expect_match(paste(readLines(file.path(sol,"soil_processing_errors.log")),collapse=" "),"sand at 100")
})
