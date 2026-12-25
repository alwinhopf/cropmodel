testthat::test_that("supplied limits survive without texture and small capacities remain valid", {
  row <- list(SLLL=.1, SDUL=.11, SSAT=.3)
  result <- soil_resolve_layer(row)
  testthat::expect_equal(result[names(row)], row)
  testthat::expect_equal(soil_adjust_limits(row, "strict"), row)
  testthat::expect_equal(soil_adjust_limits(row, "legacy")$SDUL, .14)
  testthat::expect_error(soil_resolve_layer(list(SLLL=.4,SDUL=.2,SSAT=.5)), "require")
})
testthat::test_that("partial filling scales only fine-earth estimates", {
  result <- soil_resolve_layer(list(sand=40,clay=20,soc_pct=2/1.724,cfvo=30,SLLL=.1), "strict")
  expected <- soil_saxton_rawls(40,20,2, "strict")
  testthat::expect_equal(result$SLLL,.1)
  testthat::expect_equal(result$SDUL,expected$SDUL*.7)
  testthat::expect_equal(result$SSAT,expected$SSAT*.7)
  testthat::expect_error(soil_resolve_layer(list(sand=40,clay=20)), "requires finite")
  testthat::expect_error(soil_resolve_layer(list(sand=40,clay=20,soc_pct=1,cfvo=NA)), "coarse-fragment")
})
testthat::test_that("water units and basis convert once", {
  for (units in c("fraction","percent","cm3/dm3")) {
    value <- c(fraction=.25,percent=25,`cm3/dm3`=250)[[units]]
    testthat::expect_equal(soil_water_fraction(value,units,"whole_soil",30),.25)
    testthat::expect_equal(soil_water_fraction(value,units,"fine_earth",30),.175)
  }
  testthat::expect_equal(soil_water_fraction(20,"gravimetric_percent",bulk_density=1.4),.28)
  testthat::expect_error(soil_water_fraction(20,"gravimetric_percent"),"bulk density")
})
testthat::test_that("curve head units and named coefficients are explicit", {
  testthat::expect_equal(soil_vg_theta(33,.05,.45,.1,1.5),soil_vg_theta(33,.05,.45,.1/(100/9.80665),1.5,"cm^-1"))
  testthat::expect_true(is.na(soil_vg_theta(33,.05,.45,-1,1.5)))
  testthat::expect_equal(soil_vg_theta(0,.05,.45,.1,1.5),.45)
  testthat::expect_equal(soil_saxton_rawls(40,20,2,"strict")$SDUL,.2741115403008)
  testthat::expect_equal(soil_saxton_rawls(40,20,2,"strict","alderman_legacy")$SDUL,.2818211104768)
})
testthat::test_that("Alderman keeps coarse ten-kPa observations without 33-kPa observations", {
  row <- data.frame(sandtotal_r=90,silttotal_r=5,claytotal_r=5,wtenthbar_r=12,wthirdbar_r=NA_real_)
  testthat::expect_equal(calc_sdul_measured(row),.12)
  row$sandtotal_r <- 40; row$silttotal_r <- 40; row$claytotal_r <- 20
  testthat::expect_true(is.na(calc_sdul_measured(row)))
})
testthat::test_that("Alderman fragment scaling and compatibility floors are explicit", {
  testthat::expect_equal(soil_ptf_saxton_sdul(40,20,2/1.72,1.4,.3),.2818211104768*.7)
  row <- list(SLLL=.1,SDUL=.11,SSAT=.3)
  testthat::expect_equal(soil_alderman_limits(row,list(),policy="strict")$SDUL,.11)
  result <- soil_alderman_limits(row,list(),policy="legacy")
  testthat::expect_equal(result$SDUL,.14)
  testthat::expect_equal(jsonlite::fromJSON(result$hydraulic_provenance)$raw_limits$SDUL,.11)
  testthat::expect_error(soil_alderman_limits(list(),list()),"Missing hydraulic")
})
testthat::test_that("profile construction preserves retention and the density measurement convention", {
  horizons <- read.csv(file.path("..","fixtures","hydraulic_horizon.csv"))
  component <- data.frame(cokey="1",mukey="1",compname="Loam",comppct_r=100,
                         albedodry_r=.13,drainage="Well drained",slope_r=2,hydgrp="B")
  result <- build_dssat_profile_from_component(component,horizons,"TEST",40,-90)$layers
  testthat::expect_equal(result$SLLL,.12)
  testthat::expect_equal(result$SDUL,.25)
  testthat::expect_equal(result$SBDM,1.1)
  testthat::expect_equal(result$SSAT,.95*(1-1.4/2.65))
  testthat::expect_equal(result$SSKS,3.6)
})
testthat::test_that("conductivity uses volume fragments and bypasses unused estimates", {
  matrix <- soil_saxton_conductivity(.45,.28,.15)
  testthat::expect_equal(soil_saxton_conductivity(.45*.7,.28*.7,.15*.7,.3),matrix*.7/1.15)
  for (bad in c(-.1,1,NA_real_))
    testthat::expect_error(soil_saxton_conductivity(.45,.28,.15,bad),"fragment")
  testthat::expect_error(soil_saxton_conductivity(.45,.28,.15,.8),"fine-earth")
  testthat::expect_equal(soil_alderman_conductivity(10,FALSE,NA,NA,NA,NA),3.6)
})
testthat::test_that("conductivity retains its 33-kPa target when DUL uses 10 kPa", {
  row <- data.frame(sand_pct=90,clay_pct=5,om_pct=1,bulk_density=1.4,
                    wtenthbar_r=12,wthirdbar_r=10,wfifteenbar_r=5)
  result <- soil_usda_hydraulics(row)
  testthat::expect_equal(result$SDUL,.12)
  testthat::expect_equal(result$SSKS,soil_saxton_conductivity(result$SSAT,.1,.05))
})
testthat::test_that("Alderman weighted fallback keeps required texture fields", {
  row <- data.frame(hzdept_r="0",hzdepb_r="20",comppct_r="100",
                    claytotal_r="20",sandtotal_r="40",om_r="2",dbthirdbar_r="1.4")
  result <- calculate_soil_properties_fallback(row,0,20)
  testthat::expect_equal(result$silt_pct,40)
  testthat::expect_equal(gsub(" ","",result$depth_range),"0-20cm")
  row$claytotal_r <- NA_real_
  testthat::expect_true(is.na(calculate_soil_properties_fallback(row,0,20)$silt_pct))
})
testthat::test_that("mapped retention needs a declared basis and distinct suction", {
  row <- list(wv0010=310,wv0033=250,wv1500=100,SSAT=.45,retention_basis="whole_soil",dul_kpa=10)
  testthat::expect_equal(soil_resolve_layer(row)$SDUL,.31)
  row$dul_kpa <- 33
  testthat::expect_equal(soil_resolve_layer(row)$SDUL,.25)
  row$retention_basis <- NULL
  testthat::expect_error(soil_resolve_layer(row),"explicit retention_basis")
})

testthat::test_that("Alderman caps upper retention limits and keeps Oa or non-bedrock in R", {
  capped <- soil_alderman_limits(list(SLLL=.95, SDUL=.99, SSAT=1.00), list(), policy="legacy")
  testthat::expect_lte(capped$SLLL, .94)
  testthat::expect_lte(capped$SDUL, .98)
  testthat::expect_lte(capped$SSAT, 1.00)
  testthat::expect_gte(capped$SSAT, capped$SDUL + .02 - 1e-12)

  horizons <- data.frame(
    hzdept_r = c(0, 20, 60),
    hzdepb_r = c(20, 60, 100),
    cokey = c("1", "1", "1"),
    dbovendry_r = c(NA_real_, NA_real_, NA_real_),
    dbtenthbar_r = c(NA_real_, NA_real_, NA_real_),
    dbthirdbar_r = c(0.45, 1.40, 1.80),
    dbfifteenbar_r = c(NA_real_, NA_real_, NA_real_),
    wsatiated_r = c(100, 45, 10),
    wtenthbar_r = c(NA_real_, NA_real_, NA_real_),
    wthirdbar_r = c(99, 22, 5),
    wfifteenbar_r = c(95, 10, 2),
    partdensity = c(2.65, 2.65, 2.65),
    ksat_r = c(15, 15, NA_real_),
    sandtotal_r = c(5, 40, 90),
    claytotal_r = c(80, 20, 5),
    silttotal_r = c(40, 40, 5),
    om_r = c(30, 1.5, 0.1),
    hzname = c("Oa or", "Bt", "R"),
    fragvol_r = c(NA_real_, 0, NA_real_),
    stringsAsFactors = FALSE
  )
  component <- data.frame(
    cokey = "1", mukey = "1", compname = "Peat", comppct_r = 100,
    albedodry_r = .13, drainage = "Very poorly drained", slope_r = 1, hydgrp = "D",
    stringsAsFactors = FALSE
  )
  layers <- build_dssat_profile_from_component(component, horizons, "TEST", 30, -88)$layers
  testthat::expect_equal(layers$SLMH[1], "Oaor")
  testthat::expect_equal(layers$SLCF[1], 0)
  testthat::expect_lte(layers$SLCL[1] + layers$SLSI[1], 100.0 + 1e-6)
  testthat::expect_equal(layers$SLCF[3], 99)
})
testthat::test_that("estimated saturation stays within the pore space of the layer", {
  # The same values are checked in tests/test_soil_hydraulics.py.
  wet <- list(sand=24.7,clay=25.05,soc_pct=14.5/1.724,SLLL=.2845,SDUL=.3724)
  testthat::expect_warning(plain <- soil_resolve_layer(wet),"development domain")
  testthat::expect_equal(plain$SSAT,.7980767336,tolerance=1e-9)
  result <- suppressWarnings(soil_resolve_layer(c(wet,bdod=1.24)))
  testthat::expect_equal(result$SSAT,1-1.24/2.65)
  testthat::expect_equal(c(result$SLLL,result$SDUL),c(.2845,.3724))
  record <- jsonlite::fromJSON(result$hydraulic_provenance)$SSAT
  testthat::expect_equal(record$pore_space,1-1.24/2.65)
  testthat::expect_equal(record$bulk_density,1.24)
})
testthat::test_that("density adjusts estimated field capacity and scales fragments", {
  fields <- c("SLLL","SDUL","SSAT")
  loam <- list(sand=40,clay=20,soc_pct=2/1.724)
  plain <- soil_resolve_layer(loam)
  dense <- soil_resolve_layer(c(loam,bdod=1.7))
  pores <- 1-1.7/2.65
  testthat::expect_equal(dense$SSAT,pores)
  testthat::expect_equal(dense$SDUL,plain$SDUL-.2*(plain$SSAT-pores))
  testthat::expect_equal(dense$SLLL,plain$SLLL)
  stony <- soil_resolve_layer(c(loam,bdod=1.7,cfvo=30))
  testthat::expect_equal(unlist(stony[fields]),.7*unlist(dense[fields]))
  testthat::expect_equal(soil_resolve_layer(c(loam,bdod=1))$SSAT,plain$SSAT)
  testthat::expect_equal(soil_resolve_layer(c(loam,bdod=1.7,SSAT=.6))[fields[2:3]],list(SDUL=plain$SDUL,SSAT=.6))
  row <- list(sand=30,clay=30,soc_pct=1/1.724,SLLL=.2,SDUL=.36,bdod=1.75)
  testthat::expect_equal(soil_resolve_layer(row,"legacy")$SSAT,.40)
  testthat::expect_error(soil_resolve_layer(row,"strict"),"require")
})
testthat::test_that("USDA and Alderman estimates use the same density limit", {
  row <- data.frame(sand_pct=24.7,clay_pct=25.05,om_pct=14.5,bulk_density=1.24,
                    wtenthbar_r=NA_real_,wthirdbar_r=37.24,wfifteenbar_r=28.45)
  result <- suppressWarnings(soil_usda_hydraulics(row))
  testthat::expect_equal(result$SSAT,1-1.24/2.65)
  testthat::expect_equal(result$SSKS,soil_saxton_conductivity(1-1.24/2.65,.3724,.2845))
  testthat::expect_equal(soil_ptf_saxton_ssat(40,20,2/1.72,1.7,.3),.7*(1-1.7/2.65))
  testthat::expect_lt(soil_ptf_saxton_sdul(40,20,2/1.72,1.7,0),soil_ptf_saxton_sdul(40,20,2/1.72,1.4,0))
})
testthat::test_that("existing profiles with impossible saturation are flagged", {
  path <- tempfile(fileext=".SOL")
  text <- c("*SOILS: test","","*00000170    SSURGO      -99      20 SSURGO profile",
    "@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF",
    "     5   -99  .284  .372  .798  1.00 15.81  1.24  8.41  25.1  50.2   -99",
    "    20   -99  .284  .372  .580  1.00 15.81  1.24  8.41  25.1  50.2   -99")
  writeLines(text,path)
  testthat::expect_null(soil_file_issue(path))
  testthat::expect_equal(soil_file_warning(path),
    "saturation 0.798 exceeds the 0.532 pore space of bulk density 1.24 at 5 cm")
  writeLines(sub(".798",".581",text,fixed=TRUE),path)
  testthat::expect_null(soil_file_warning(path))
  testthat::expect_null(soil_file_warning(tempfile()))
})
