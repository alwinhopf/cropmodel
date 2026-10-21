library(testthat)
library(sf)

find_engine <- function() {
  dir <- normalizePath(getwd(), mustWork = FALSE)
  for (i in seq_len(6)) {
    candidate <- file.path(dir, "R", "cropmodelruntime", "R", "engine.R")
    if (file.exists(candidate)) return(candidate)
    parent <- dirname(dir)
    if (identical(parent, dir)) break
    dir <- parent
  }
  stop("Could not locate R/engine.R relative to ", getwd())
}
source(find_engine())

test_boundary <- function() {
  st_sf(
    name = "test",
    geometry = st_sfc(st_polygon(list(rbind(
      c(0, 0), c(4000, 0), c(4000, 4000), c(0, 4000), c(0, 0)
    ))), crs = 5070)
  )
}

test_that("master-grid subsets are exact and stable", {
  master_path <- tempfile(fileext = ".gpkg")
  master <- create_master_grid_points(
    test_boundary(), 1000, master_path,
    grid_crs = "EPSG:5070", origin_x = 0, origin_y = 0
  )
  grid_2k <- derive_nested_grid_points(master, 2000, tempfile(fileext = ".gpkg"))
  grid_4k <- derive_nested_grid_points(master, 4000, tempfile(fileext = ".gpkg"))

  expect_equal(nrow(master), 25)
  expect_equal(nrow(grid_2k), 9)
  expect_equal(nrow(grid_4k), 4)
  expect_true(all(grid_4k$ID %in% grid_2k$ID))
  expect_true(all(grid_2k$ID %in% master$ID))
  expect_true(all(grid_2k$MROW %% 2 == 0))
  expect_true(all(grid_2k$MCOL %% 2 == 0))
  expect_true(all(grid_2k$MSPACE_M == 1000))
  expect_true(all(grid_2k$SAMP_M == 2000))
  expect_true(all(grid_2k$NEST_F == 2))
})

test_that("master-grid target spacing must be an integer multiple", {
  master <- create_master_grid_points(
    test_boundary(), 1000, tempfile(fileext = ".gpkg"), grid_crs = "EPSG:5070"
  )
  expect_error(
    derive_nested_grid_points(master, 1500, tempfile(fileext = ".gpkg")),
    "integer multiple"
  )
})

test_that("legacy independent grid remains available", {
  legacy <- create_grid_points(test_boundary(), 2000, tempfile(fileext = ".gpkg"))
  expect_gt(nrow(legacy), 0)
  expect_false("MROW" %in% names(legacy))
})

test_that("intersection selection covers boundary slivers and excludes zero-area touches", {
  make_boundary<-function(x0,y0,x1,y1) st_sf(geometry=st_sfc(st_polygon(list(rbind(
    c(x0,y0),c(x1,y0),c(x1,y1),c(x0,y1),c(x0,y0)))),crs=5070))
  for(b in list(make_boundary(10,10,160,160),make_boundary(49,1,51,249),make_boundary(-210,-210,-160,-160))) {
    m<-create_master_grid_points(b,100,tempfile(fileext=".gpkg"),grid_crs="EPSG:5070",grid_boundary_selection="cell_intersection",coverage_spacing_m=400)
    for(width in c(100,200,400)) {
      p<-derive_nested_grid_points(m,width,tempfile(fileext=".gpkg"),grid_boundary_selection="cell_intersection",boundary_shape=b)
      xy<-round(st_coordinates(st_transform(p,5070)),6);h<-width/2
      squares<-st_sfc(lapply(seq_len(nrow(xy)),function(i) st_polygon(list(rbind(xy[i,]+c(-h,-h),xy[i,]+c(h,-h),xy[i,]+c(h,h),xy[i,]+c(-h,h),xy[i,]+c(-h,-h))))),crs=5070)
      cells<-suppressWarnings(st_intersection(squares,st_union(b)))
      expect_lt(sum(as.numeric(st_area(st_difference(st_union(b),st_union(cells))))),1e-7)
      expect_lt(abs(sum(as.numeric(st_area(cells)))-sum(as.numeric(st_area(st_union(cells))))),1e-7)
      expect_true(all(p$ID %in% m$ID))
    }
    expect_error(derive_nested_grid_points(m,800,tempfile(fileext=".gpkg"),grid_boundary_selection="cell_intersection",boundary_shape=b),"coverage")
    expect_error(derive_nested_grid_points(m,200,tempfile(fileext=".gpkg")),"Intersection masters")
  }
  b<-make_boundary(50,50,150,150)
  p<-create_grid_points(b,100,tempfile(fileext=".gpkg"),grid_boundary_selection="cell_intersection",grid_crs="EPSG:5070")
  expect_equal(nrow(p),1L)
  expect_error(create_master_grid_points(b,100,tempfile(fileext=".gpkg"),grid_boundary_selection="typo"),"grid_boundary_selection")
  expect_error(create_master_grid_points(b,100,tempfile(fileext=".gpkg"),grid_boundary_selection="cell_intersection",grid_crs="EPSG:4326"),"projected")
  expect_error(create_master_grid_points(b,100,tempfile(fileext=".gpkg"),grid_boundary_selection="cell_intersection",coverage_spacing_m=50),"coverage")
})
