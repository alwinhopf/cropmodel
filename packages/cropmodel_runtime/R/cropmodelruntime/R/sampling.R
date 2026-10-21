# Native twin of sampling.py. Pixel-centre support, with unknown area explicit.
sampling_strategy <- function(strategy=NULL, relocate_anchor=FALSE) {
  if(is.null(strategy) || !nzchar(strategy)) strategy <- if(relocate_anchor) "nearest_cropland" else "grid_anchor"
  if(!strategy %in% c("grid_anchor","nearest_cropland","cropland_centroid_snap","cropland_stratified"))
    stop("Unknown sampling_strategy: ",strategy)
  strategy
}

select_cropland_samples <- function(xy, anchor, strategy, strata=5L, with_bounds=FALSE) {
  strategy <- sampling_strategy(strategy); xy <- as.matrix(xy)
  if(!nrow(xy) || ncol(xy)!=2 || any(!is.finite(xy))) stop("Finite nonempty cropland coordinates required")
  if(!is.finite(strata) || strata!=as.integer(strata) || strata<1 || strata>32) stop("sampling_strata must be an integer in 1..32")
  choose <- function(ids,centre) {
    d <- rowSums(sweep(xy[ids,,drop=FALSE],2,centre)^2)
    ties<-ids[d==min(d)]; ties[order(xy[ties,1],xy[ties,2])[1]]
  }
  ids <- seq_len(nrow(xy))
  if(strategy!="cropland_stratified") {
    centre <- if(strategy %in% c("grid_anchor","nearest_cropland")) anchor else colMeans(xy)
    ans <- data.frame(index=choose(ids,centre),weight=1)
    if(with_bounds) ans$bounds <- I(list(c(-Inf,-Inf,Inf,Inf)))
    return(ans)
  }
  groups <- list(list(ids=ids,bounds=c(-Inf,-Inf,Inf,Inf)))
  while(length(groups)<min(strata,nrow(xy))) {
    sizes <- vapply(groups,function(g) length(g$ids),integer(1)); j <- which.max(ifelse(sizes>1,sizes,-1))
    bounds <- groups[[j]]$bounds; g <- groups[[j]]$ids; axis <- which.max(apply(xy[g,,drop=FALSE],2,function(x) diff(range(x))))
    g <- g[order(xy[g,axis],xy[g,3-axis])]
    cuts <- which(diff(xy[g,axis])>0)
    if(!length(cuts)) stop("Duplicate coordinates cannot form spatial strata")
    mid <- cuts[which.min(abs(cuts-length(g)/2))]
    cut <- mean(xy[g[c(mid,mid+1)],axis]); left<-bounds;right<-bounds
    left[axis+2]<-cut;right[axis]<-cut
    groups <- append(groups[-j],list(list(ids=g[seq_len(mid)],bounds=left),list(ids=g[seq.int(mid+1,length(g))],bounds=right)),after=j-1)
  }
  ans <- data.frame(index=vapply(groups,function(g) choose(g$ids,colMeans(xy[g$ids,,drop=FALSE])),integer(1)),
             weight=vapply(groups,function(g) length(g$ids),integer(1))/nrow(xy))
  if(with_bounds) ans$bounds <- I(lapply(groups,`[[`,"bounds"))
  ans
}

build_sampling_grid <- function(points, raster_file, grid_spacing_m, classes,
    strategy="grid_anchor", strata=5L, min_fraction=0, boundary=NULL,
    clip_to_boundary=TRUE, cell_crs="EPSG:5070", id_col="ID", output_path=NULL, mask_year=NULL) {
  strategy <- sampling_strategy(strategy)
  if(!is.finite(min_fraction) || min_fraction<0 || min_fraction>1 || grid_spacing_m<=0 || !length(classes)) stop("Invalid cell size, fraction or cropland classes")
  metric <- sf::st_transform(points,cell_crs)
  if("BND_MODE" %in% names(points) && any(points$BND_MODE=="cell_intersection")) {
    if(!all(points$BND_MODE=="cell_intersection") || !"GRID_CRS" %in% names(points) ||
       !all(vapply(unique(points$GRID_CRS),function(value) isTRUE(sf::st_crs(value)==sf::st_crs(cell_crs)),logical(1)))) stop("Intersection grid cell CRS must match sampling_cell_crs")
  }
  if(sf::st_is_longlat(metric) || !sf::st_crs(metric)$units_gdal %in% c("metre","meter","m")) stop("sampling_cell_crs must be a metric equal-area projection")
  if(!grepl("Equal Area|Equal_Area|Equal Earth|Mollweide|Sinusoidal",sf::st_crs(metric)$wkt,ignore.case=TRUE)) stop("sampling_cell_crs must be an equal-area projection")
  domain <- NULL
  if(clip_to_boundary) {
    if(is.null(boundary) || !nrow(boundary)) stop("Boundary required when cropland_clip_to_boundary is true")
    domain <- sf::st_union(sf::st_transform(boundary,cell_crs))
  }
  r <- terra::rast(raster_file)[[1]]
  if(!nzchar(terra::crs(r)) || terra::is.lonlat(r)) stop("Cropland raster requires a projected metric CRS")
  records <- list(); cells <- list(); strata_cells <- list(); half <- grid_spacing_m/2
  metric <- metric[order(metric[[id_col]]),]
  for(i in seq_len(nrow(metric))) {
    row <- metric[i,]; ident <- as.character(row[[id_col]]); anchor <- sf::st_coordinates(row)[1,]
    x<-anchor[1]; y<-anchor[2]
    cell <- sf::st_sfc(sf::st_polygon(list(matrix(c(x-half,y-half,x+half,y-half,x+half,y+half,x-half,y+half,x-half,y-half),ncol=2,byrow=TRUE))),crs=cell_crs)
    if(!is.null(domain)) cell <- suppressWarnings(sf::st_intersection(cell,domain))
    if(!length(cell) || all(sf::st_is_empty(cell))) next
    cell <- sf::st_union(cell); area <- as.numeric(sf::st_area(cell))/10000
    raster_cell <- sf::st_transform(cell,terra::crs(r)); v <- terra::vect(raster_cell)
    cropped <- tryCatch(terra::crop(r,v,snap="out"),error=function(e) NULL)
    crop_xy <- matrix(numeric(),ncol=2); frac <- 0; known <- 0
    if(!is.null(cropped)) {
      # touches=FALSE matches rasterio's centre-based polygon masking.
      inside_r <- terra::rasterize(v,terra::rast(cropped),field=1,background=NA,touches=FALSE)
      inside <- !is.na(terra::values(inside_r,mat=FALSE))
      vals <- terra::values(cropped,mat=FALSE)
      valid <- inside & !is.na(vals); crop <- valid & vals %in% classes
      denominator <- max(sum(inside),as.numeric(sf::st_area(raster_cell))/prod(terra::res(cropped)))
      if(denominator>0) { frac <- sum(crop)/denominator; known <- sum(valid)/denominator }
      if(any(crop)) {
        xy <- terra::xyFromCell(cropped,which(crop))
        # Rasterized centre containment is already known; transform a coordinate
        # matrix instead of creating millions of sf point objects.
        crop_xy <- sf::sf_project(from=terra::crs(r),to=sf::st_crs(cell_crs)$wkt,pts=xy)
      }
    }
    crop_ha <- area*frac
    eligible <- nrow(crop_xy)>0 && frac>0 && frac>=min_fraction
    cells[[length(cells)+1L]] <- sf::st_sf(cell_id=ident,cell_ha=area,cell_crop=crop_ha,known_frac=known,retained=as.integer(eligible),geometry=cell)
    if(!eligible) next
    chosen <- select_cropland_samples(crop_xy,anchor,strategy,strata,with_bounds=TRUE)
    orig <- sf::st_coordinates(sf::st_transform(row,4326))[1,]
    for(h in seq_len(nrow(chosen))) {
      target <- if(strategy=="grid_anchor") anchor else crop_xy[chosen$index[h],]
      sample_id <- ident
      if(strategy=="cropland_stratified") {
        if(!grepl("^[0-9]+$",ident) || as.numeric(ident)*strata+h>99999999) stop("Stratified DSSAT IDs exceed eight digits or cell ID is nonnumeric")
        sample_id <- sprintf("%08d",as.integer(as.numeric(ident)*strata+h))
      }
      rec <- row; rec[[id_col]] <- sample_id
      sf::st_geometry(rec) <- sf::st_sfc(sf::st_point(as.numeric(target)),crs=cell_crs)
      ll <- sf::st_coordinates(sf::st_transform(rec,4326))[1,]
      rec$cell_id<-ident; rec$samp_meth<-strategy; rec$samp_ver<-"crop-sampling-v1"
      rec$stratum<-h; rec$sample_n<-nrow(chosen); rec$weight_ha<-crop_ha*chosen$weight[h]
      rec$cell_crop<-crop_ha; rec$crop_ha<-rec$weight_ha; rec$cell_ha<-area
      rec$full_ha<-grid_spacing_m^2/10000; rec$crop_frac<-frac; rec$crop_pct<-100*frac; rec$known_frac<-known
      rec$orig_lon<-orig[1]; rec$orig_lat<-orig[2]; rec$LONG<-ll[1]; rec$LAT<-ll[2]
      distance <- sqrt(sum((target-anchor)^2)); rec$anchor_mv<-as.integer(distance>1e-8); rec$anchor_km<-distance/1000
      records[[length(records)+1L]]<-rec
      b<-chosen$bounds[[h]];cb<-as.numeric(sf::st_bbox(cell));b[1:2]<-pmax(b[1:2],cb[1:2]);b[3:4]<-pmin(b[3:4],cb[3:4])
      poly<-sf::st_as_sfc(sf::st_bbox(setNames(b,c("xmin","ymin","xmax","ymax")),crs=sf::st_crs(cell)))
      support<-suppressWarnings(sf::st_intersection(cell,poly))
      strata_cells[[length(strata_cells)+1L]]<-sf::st_sf(point_id=sample_id,cell_id=ident,geometry=support)
    }
  }
  if(!length(records)) stop("Cropland sampling retained no cells")
  out <- sf::st_transform(do.call(rbind,records),sf::st_crs(points)); cell_frame<-do.call(rbind,cells)
  if(!is.null(output_path)) {
    dir.create(dirname(output_path),recursive=TRUE,showWarnings=FALSE)
    sf::st_write(out,output_path,delete_layer=TRUE,quiet=TRUE)
    cell_path <- sub("\\.[^.]+$",".cells.gpkg",output_path)
    sf::st_write(cell_frame,cell_path,layer="cells",delete_layer=TRUE,quiet=TRUE)
    sf::st_write(do.call(rbind,strata_cells),cell_path,layer="sample_support",delete_layer=TRUE,quiet=TRUE)
    audit <- list(algorithm="crop-sampling-v1",sampling_method=strategy,
      mask_file=normalizePath(raster_file,winslash="/"),mask_year=mask_year,classes=as.list(classes),cell_crs=cell_crs,strata=as.integer(strata),
      area_basis="raster_pixel_centres_unknown_area_not_extrapolated",
      total_cropland_ha=sum(cell_frame$cell_crop),excluded_cropland_ha=sum(cell_frame$cell_crop[cell_frame$retained==0]),
      unknown_area_ha=sum(cell_frame$cell_ha*(1-cell_frame$known_frac)))
    audit<-c(audit,audit_cells(cell_frame,if(clip_to_boundary) boundary else NULL))
    if("BND_MODE" %in% names(points)) {
      audit$grid_boundary_selection<-as.character(points$BND_MODE[1])
      audit$coverage_spacing_m<-as.numeric(points$COVER_M[1])
    }
    jsonlite::write_json(audit,sub("\\.[^.]+$",".sampling.json",output_path),auto_unbox=TRUE,pretty=TRUE,digits=NA)
  }
  list(points=out,cells=cell_frame)
}

# Same ordered UTF-8 lines as sampling.py; file contents, never mtimes.
sampling_grid_identity <- function(config, base) {
  defaults <- list(sampling_strategy="grid_anchor",sampling_strata=5,sampling_cell_crs="EPSG:5070",sampling_mask_year=2024,
    grid_spacing_meters=1000,cropland_min_fraction=0,cropland_clip_to_boundary=TRUE,cropland_classes=list(82),
    use_master_grid=FALSE,master_grid_spacing_meters=1000,master_grid_crs="EPSG:6933",master_grid_origin_x=0,master_grid_origin_y=0,
    master_grid_phase_row=0,master_grid_phase_col=0,enable_boundary_filter=TRUE,boundary_filter_column="NAME",state_name_filter=list())
  scalar <- function(v) if(is.logical(v)) ifelse(v,"true","false") else if(is.numeric(v)) sprintf("%g",v) else as.character(v)
  fields <- lapply(names(defaults),function(k) paste(scalar(unlist(if(is.null(config[[k]])) defaults[[k]] else config[[k]])),collapse=","))
  names(fields)<-names(defaults);fields$version<-"crop-sampling-v1"
  if(!is.null(config$grid_boundary_selection) && config$grid_boundary_selection!="centre_inside")
    fields$grid_boundary_key<-grid_boundary_key(config,base)
  resolve<-function(p) if(grepl("^([A-Za-z]:|/)",p)) p else file.path(base,p)
  raster<-resolve(config$cropland_raster_file)
  shape_dir<-if(is.null(config$shapefile_dir)) file.path(base,"shapefile") else resolve(config$shapefile_dir)
  shape_name<-if(is.null(config$boundary_shapefile_name)) "tl_2024_us_state.shp" else config$boundary_shapefile_name
  boundary<-file.path(shape_dir,shape_name)
  files<-c(raster=raster,setNames(vapply(c(".shp",".dbf",".prj"),function(ext) paste0(tools::file_path_sans_ext(boundary),ext),character(1)),c(".shp",".dbf",".prj")))
  for(k in names(files)) {
    if(!file.exists(files[[k]])) stop("Sampling identity input missing: ",files[[k]])
    fields[[k]]<-digest::digest(file=files[[k]],algo="sha256",serialize=FALSE)
  }
  keys<-sort(names(fields),method="radix")
  text<-paste0(paste(vapply(keys,function(k) paste0(k,"=",fields[[k]]),character(1)),collapse="\n"),"\n")
  digest::digest(enc2utf8(text),algo="sha256",serialize=FALSE)
}
