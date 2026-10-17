read_sampling_record <- function(output, point_id, extension) {
  target<-file.path(output,paste0(point_id,extension)); path<-file.path(output,"sampling_provenance",paste0(point_id,".json"))
  if(!file.exists(path)) return(NULL)
  tryCatch({
    record<-jsonlite::read_json(path,simplifyVector=TRUE)
    hash<-if(file.exists(target)) digest::digest(file=target,algo="sha256",serialize=FALSE) else NULL
    if(!identical(record$input_sha256,hash)) return(NULL)
    record
  },error=function(e) NULL)
}

write_sampling_record <- function(output,point_id,extension,provider,requested,sampled=NULL,
    distance=NULL,fallback=NULL,status,reason="",cell_id=NULL,sampling_method=NULL) {
  folder<-file.path(output,"sampling_provenance");dir.create(folder,recursive=TRUE,showWarnings=FALSE)
  target<-file.path(output,paste0(point_id,extension))
  record<-list(schema=1L,point_id=as.character(point_id),cell_id=cell_id,sampling_method=sampling_method,
    layer=if(extension==".SOL") "soil" else "weather",provider=provider,status=status,reason=reason,
    requested_longitude=unname(requested[1]),requested_latitude=unname(requested[2]),
    sampled_longitude=if(is.null(sampled)) NULL else unname(sampled[1]),sampled_latitude=if(is.null(sampled)) NULL else unname(sampled[2]),
    fallback_distance_m=distance,fallback_applied=fallback,coordinate_basis="provider_request_not_native_pixel",
    input_sha256=if(file.exists(target)) digest::digest(file=target,algo="sha256",serialize=FALSE) else NULL)
  tmp<-tempfile(".record-",tmpdir=folder);on.exit(unlink(tmp),add=TRUE)
  jsonlite::write_json(record,tmp,auto_unbox=TRUE,null="null",digits=NA)
  if(!file.rename(tmp,file.path(folder,paste0(point_id,".json")))) stop("Cannot publish sampling provenance")
  invisible(record)
}

sampling_provenance <- function(output,ids,layer) {
  keys<-c("status","fallback_applied","fallback_distance_m","requested_longitude","requested_latitude","sampled_longitude","sampled_latitude","reason")
  rows<-lapply(as.character(ids),function(id) {
    rec<-read_sampling_record(output,id,if(layer=="soil") ".SOL" else ".WTH")
    row<-list(point_id=id)
    for(k in keys) row[[paste0(layer,"_",k)]]<-if(is.null(rec[[k]])) if(k=="status") "unknown" else NA else rec[[k]]
    as.data.frame(row,stringsAsFactors=FALSE)
  })
  do.call(rbind,rows)
}

constrain_sampling_candidates <- function(candidates,point_id,settings) {
  if(!nrow(candidates)) return(candidates)
  if(!is.null(settings$cell_file) && nzchar(settings$cell_file)) {
    cells<-sf::st_transform(sf::st_read(settings$cell_file,layer="sample_support",quiet=TRUE),4326)
    cells<-cells[as.character(cells$point_id)==as.character(point_id),]
    if(nrow(cells)!=1) stop("Missing/duplicate immutable sample support: ",point_id)
    pts<-sf::st_as_sf(candidates,coords=c("longitude","latitude"),crs=4326,remove=FALSE)
    # Planar lon/lat containment matches shapely; polygons originate in projected CRS.
    old<-sf::sf_use_s2(FALSE);on.exit(suppressMessages(sf::sf_use_s2(old)),add=TRUE)
    candidates<-candidates[lengths(suppressMessages(sf::st_intersects(pts,cells)))>0,,drop=FALSE]
  }
  if(nrow(candidates) && !is.null(settings$eligibility_mask) && nzchar(settings$eligibility_mask)) {
    r<-terra::rast(settings$eligibility_mask)[[1]]
    pts<-sf::st_transform(sf::st_as_sf(candidates,coords=c("longitude","latitude"),crs=4326,remove=FALSE),terra::crs(r))
    values<-terra::extract(r,terra::vect(pts),ID=FALSE)[,1]
    candidates<-candidates[!is.na(values) & values %in% settings$eligibility_values,,drop=FALSE]
  }
  candidates
}
