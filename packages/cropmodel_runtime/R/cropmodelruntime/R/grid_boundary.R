#' Content identity for optional boundary-intersecting cell grids
#' @export
grid_boundary_key <- function(config,base) {
  mode<-if(is.null(config$grid_boundary_selection)) "centre_inside" else config$grid_boundary_selection
  if(!mode %in% c("centre_inside","cell_intersection")) stop("grid_boundary_selection must be centre_inside or cell_intersection")
  if(mode=="centre_inside") return("")
  target<-if(is.null(config$grid_spacing_meters)) 1000 else config$grid_spacing_meters
  width<-if(is.null(config$master_grid_coverage_spacing_m)) target else config$master_grid_coverage_spacing_m
  if(length(width)!=1L || !is.finite(width) || width<target) stop("master_grid_coverage_spacing_m must cover the target grid width")
  defaults<-list(grid_spacing_meters=1000,use_master_grid=FALSE,master_grid_spacing_meters=1000,
    master_grid_crs="EPSG:6933",master_grid_origin_x=0,master_grid_origin_y=0,
    master_grid_phase_row=0,master_grid_phase_col=0,enable_boundary_filter=TRUE,
    boundary_filter_column="NAME",state_name_filter=list())
  scalar<-function(v) if(is.logical(v)) ifelse(v,"true","false") else if(is.numeric(v)) sprintf("%.17g",v) else as.character(v)
  fields<-lapply(names(defaults),function(k) {
    value<-if(is.null(config[[k]])) defaults[[k]] else config[[k]]
    text<-scalar(unlist(value))
    if(!length(text)) return("")
    if(is.list(value) || length(value)>1L || k=="state_name_filter")
      paste0(paste0(nchar(enc2utf8(text),type="bytes"),":",text),collapse="") else paste(text,collapse=",")
  })
  names(fields)<-names(defaults);fields$grid_boundary_selection<-mode
  fields$master_grid_coverage_spacing_m<-sprintf("%.17g",width)
  resolve<-function(p) if(grepl("^([A-Za-z]:|/)",p)) p else file.path(base,p)
  directory<-if(is.null(config$shapefile_dir)) file.path(base,"shapefile") else resolve(config$shapefile_dir)
  name<-if(is.null(config$boundary_shapefile_name)) "tl_2024_us_state.shp" else config$boundary_shapefile_name
  shape<-file.path(directory,name)
  for(ext in c(".shp",".dbf",".prj")) fields[[ext]]<-digest::digest(file=paste0(tools::file_path_sans_ext(shape),ext),algo="sha256",serialize=FALSE)
  keys<-sort(names(fields),method="radix")
  payload<-paste0(paste(vapply(keys,function(k) paste0(k,"=",fields[[k]]),character(1)),collapse="\n"),"\n")
  paste0("bi",substr(digest::digest(enc2utf8(payload),algo="sha256",serialize=FALSE),1,15))
}
