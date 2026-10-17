test_that("spatial sampling conserves mass without selecting dominant soil", {
  xy<-as.matrix(expand.grid(x=seq(0,400,100),y=seq(0,400,100)))
  for(method in c("grid_anchor","nearest_cropland","cropland_centroid_snap","cropland_stratified")) {
    selected<-select_cropland_samples(xy,c(0,0),method,strata=5)
    expect_equal(sum(selected$weight),1)
    expect_true(all(selected$index %in% seq_len(nrow(xy))))
  }
  expect_error(select_cropland_samples(xy,c(0,0),"cropland_stratified",strata=2.5),"integer")
})

test_that("overlapping cells and uncovered domain remain visible", {
  square<-function(x1,x2) sf::st_polygon(list(matrix(c(x1,0,x2,0,x2,100,x1,100,x1,0),ncol=2,byrow=TRUE)))
  cells<-sf::st_sf(cell_id=c("a","b"),geometry=sf::st_sfc(square(0,100),square(50,150),crs=5070))
  boundary<-sf::st_sf(geometry=sf::st_sfc(square(0,200),crs=5070))
  out<-audit_cells(cells,boundary)
  expect_equal(out$overlap_area_ha,0.5)
  expect_equal(out$uncovered_domain_ha,0.5)
})
