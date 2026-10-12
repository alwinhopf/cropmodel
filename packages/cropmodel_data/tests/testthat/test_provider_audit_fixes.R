test_that("Saxton-Rawls uses organic matter percent across providers", {
  reference <- c(.1524136, .3077191281408, .5260332081408)
  # Evaluated published equations at S=.4, C=.2 and OM=5 percent.
  for (fn in list(calculate_soil_physics, saxton_rawls, .isda_saxton_rawls, .lucas_saxton_rawls)) {
    actual <- fn(40,20,5)
    expect_equal(as.numeric(unlist(actual[c("SLLL","SDUL","SSAT")])),reference,tolerance=1e-10)
  }
})

test_that("USDA property weights exclude missing values independently", {
  x <- data.frame(mukey="M",hzdept_r=c("0","0"),hzdepb_r=c("30","30"),comppct_r=c("50","50"),
    claytotal_r=c(20,NA),sandtotal_r=c(NA,40),om_r=c(2,NA),dbthirdbar_r=c(1.4,NA))
  vals <- calculate_soil_properties(x,0,30)
  expect_equal(as.numeric(vals[1,c("clay_pct","sand_pct","om_pct","bulk_density")]),c(20,40,2,1.4))
  x$claytotal_r <- NA_real_
  expect_true(is.na(calculate_soil_properties(x,0,30)$clay_pct))
})

test_that("compound weather tokens match recursively without substrings", {
  root <- tempfile();dir.create(root);dir.create(file.path(root,"annual"))
  on.exit(unlink(root,recursive=TRUE),add=TRUE)
  for (name in c("2020.max_temp.nc","2021.max_temp.nc","tasmax_2020.nc")) file.create(file.path(root,"annual",name))
  expect_length(weather_find_nc_files(root,"max_temp"),2)
  expect_length(weather_find_nc_files(root,"tas_"),0)
})

test_that("ERA5 hourly flux gaps are missing rather than zero", {
  x <- data.frame(DATETIME_UTC=seq(as.POSIXct("2020-01-01",tz="UTC"),by="hour",length.out=24),T2M_K=290,DEW_K=280,TP_M=NA_real_,SSRD_J=NA_real_,U10=2,V10=0)
  got <- .aggregate_era5_land_to_daily(x,"2020-01-01","2020-01-01")
  expect_equal(unname(attr(got,"missing_before")[c("SRAD","RAIN")]),c(1L,1L))
  expect_true(is.na(got$RAIN) && is.na(got$SRAD))
  x$TP_M <- .001;x$SSRD_J <- 1e6
  expect_true(is.na(.aggregate_era5_land_to_daily(x[1:23,],"2020-01-01","2020-01-01")$RAIN))
  expect_error(.aggregate_era5_land_to_daily(rbind(x,x),"2020-01-01","2020-01-01"),"Duplicate")
})

test_that("publication preserves prior file and converted cache remains reusable", {
  root <- tempfile();dir.create(root);on.exit(unlink(root,recursive=TRUE),add=TRUE)
  path <- file.path(root,"P.WTH");writeLines("previous",path)
  x <- data.frame(DATE=c("2020001","2020002"),YEAR=2020,MM=1,TMAX=25,TMIN=15,RAIN=c(1,NA),SRAD=20,TDEW=10,RH2M=50,WIND=2)
  expect_error(weather_write_wth(x,"P",40,-90,root,"test","TEST"),"Missing")
  expect_equal(readLines(path),"previous")
  expect_silent(provider_prepare_output(root,"process_weather_prism"))
  expect_false(file.exists(file.path(root,".process_weather_prism-conversion.json")))
  expect_equal(readLines(path),"previous")
})

test_that("OpenLandMap carbon and density use explicit product scale", {
  root<-tempfile();dir.create(root);on.exit(unlink(root,recursive=TRUE),add=TRUE)
  vals<-rep(c(20,40,40,140,4),3);k<-0L;captured<-NULL
  local_mocked_bindings(.olm_resolve_assets=function(...) list(list(depth=15,url="asset")),
    .olm_nearest=function(...) "asset",
    .olm_sample=function(...) {k<<-k+1L;vals[k]},
    soil_write_profiles=function(df,...) {captured<<-df},.package="cropmodeldata")
  pts<-sf::st_as_sf(data.frame(ID="P",LAT=40,LONG=-90),coords=c("LONG","LAT"),crs=4326,remove=FALSE)
  process_soils_openlandmap(pts,file.path(root,"map.csv"),file.path(root,"sol"))
  expect_equal(captured$soc_pct,rep(2,3));expect_equal(captured$bdod,rep(1.4,3))
})

test_that("WoSIS derives horizon midpoints and rejects distant profiles", {
  root<-tempfile();dir.create(root);on.exit(unlink(root,recursive=TRUE),add=TRUE)
  source<-file.path(root,"profiles.csv")
  write.csv(data.frame(profile_id="S",latitude=40,longitude=-90,depth_bottom=c(60,30),sand=40,clay=20,silt=40,bdod=1.4,soc_pct=2),source,row.names=FALSE)
  captured<-NULL
  local_mocked_bindings(soil_write_profiles=function(df,...) {captured<<-df},.package="cropmodeldata")
  pts<-sf::st_as_sf(data.frame(ID="P",LAT=40,LONG=-90),coords=c("LONG","LAT"),crs=4326,remove=FALSE)
  process_soils_wosis(pts,source,file.path(root,"map.csv"),file.path(root,"sol"))
  expect_equal(captured$depth_center,c(15,45))
  pts2<-sf::st_as_sf(data.frame(ID="P",LAT=40,LONG=20),coords=c("LONG","LAT"),crs=4326,remove=FALSE)
  expect_error(process_soils_wosis(pts2,source,file.path(root,"map2.csv"),file.path(root,"sol2")),"max_distance")
})


test_that("PRISM native solar batches and extraction caches are reusable", {
  root<-tempfile();dir.create(root);on.exit(unlink(root,recursive=TRUE),add=TRUE)
  vals<-c(tmax=25,tmin=15,ppt=2,tdmean=10,soltotal=17)
  paths<-setNames(character(length(vals)),names(vals))
  for (v in names(vals)) {
    rr<-terra::rast(nrows=1,ncols=1,xmin=-91,xmax=-89,ymin=39,ymax=41,crs="EPSG:4326")
    terra::values(rr)<-vals[[v]]
    paths[v]<-file.path(root,paste0(v,".tif"));terra::writeRaster(rr,paths[[v]],overwrite=TRUE)
  }
  local_mocked_bindings(Sys.Date=function() as.Date("2020-01-05"),.package="base")
  calls<-0L
  local_mocked_bindings(.prism_download_grid=function(var,...) {calls<<-calls+1L;paths[[var]]},.package="cropmodeldata")
  pts<-sf::st_as_sf(data.frame(ID=c("A","B","C"),LAT=40,LONG=-90),coords=c("LONG","LAT"),crs=4326,remove=FALSE)
  out<-file.path(root,"wth");cache<-file.path(root,"cache")
  expect_equal(process_weather_prism(pts,2020,2020,out,"ID","LAT","LONG",1,file.path(root,"log"),cache,srad_method="prism",backend="nacse",point_chunk_size=2),3)
  expect_equal(calls,30L)
  rows<-readLines(file.path(out,"A.WTH"));expect_length(rows,7)
  expect_equal(as.numeric(strsplit(trimws(rows[5])," +")[[1]][2]),17)
  process_weather_prism(pts,2020,2020,file.path(root,"wth2"),"ID","LAT","LONG",1,file.path(root,"log"),cache,srad_method="prism",backend="nacse",point_chunk_size=2)
  expect_equal(calls,30L)
})

test_that("SLGA uses declared units rather than magnitude", {
  root<-tempfile();dir.create(root);on.exit(unlink(root,recursive=TRUE),add=TRUE)
  captured<-NULL
  local_mocked_bindings(soil_find_raster=function(dir,tokens,depth) paste(tokens,collapse="_"),
    soil_sample_raster=function(path,...) switch(path,sand=40,clay=20,silt=40,bulk=1300,organic_carbon=10),
    soil_write_profiles=function(df,...) {captured<<-df},.package="cropmodeldata")
  pts<-sf::st_as_sf(data.frame(ID="P",LAT=40,LONG=-90),coords=c("LONG","LAT"),crs=4326,remove=FALSE)
  process_soils_slga(pts,root,file.path(root,"map.csv"),file.path(root,"sol"),depth_specs=data.frame(token="one",bottom=30,center=15),soc_units="g/kg",bulk_density_units="kg/m3")
  expect_equal(captured$soc_pct,1);expect_equal(captured$bdod,1.3)
})


test_that("HiHydroSoil repairs field capacity before saturation", {
  root<-tempfile();dir.create(root);on.exit(unlink(root,recursive=TRUE),add=TRUE)
  vals<-c(pf42=.30,pf25=.20,thetas=.30,ksat=24,organic=1.724,texture=1,sand=40,clay=20,silt=40)
  captured<-NULL
  local_mocked_bindings(soil_find_raster=function(root,tokens,depth) tokens[1],
    soil_sample_raster=function(path,...) unname(vals[[path]]),
    soil_write_profiles=function(df,...) {captured<<-df},.package="cropmodeldata")
  pts<-sf::st_as_sf(data.frame(ID="P",LAT=40,LONG=-90),coords=c("LONG","LAT"),crs=4326,remove=FALSE)
  process_soils_hihydrosoil(pts,root,file.path(root,"map.csv"),file.path(root,"sol"))
  expect_equal(captured$SLLL,rep(.30,nrow(captured)))
  expect_equal(captured$SDUL,rep(.34,nrow(captured)))
  expect_equal(captured$SSAT,rep(.38,nrow(captured)))
  expect_equal(captured$bdod,rep((1-.38)*2.65,nrow(captured)))
})
