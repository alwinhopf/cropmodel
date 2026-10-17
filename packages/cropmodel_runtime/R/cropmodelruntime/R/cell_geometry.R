audit_cells <- function(cells,boundary=NULL) {
  if(is.na(sf::st_crs(cells)) || sf::st_is_longlat(cells)) stop("Projected cell geometry required")
  if(anyDuplicated(cells$cell_id)) stop("Duplicate cell IDs")
  if(!all(sf::st_is_valid(cells))) stop("Invalid cell geometry")
  union<-sf::st_union(cells);area<-sum(as.numeric(sf::st_area(cells)));uarea<-as.numeric(sf::st_area(union))
  out<-list(sum_area_ha=area/10000,union_area_ha=uarea/10000,overlap_area_ha=(area-uarea)/10000)
  if(!is.null(boundary)) {
    domain<-sf::st_union(sf::st_transform(boundary,sf::st_crs(cells)))
    out$uncovered_domain_ha<-sum(as.numeric(sf::st_area(sf::st_difference(domain,union))))/10000
    out$outside_domain_ha<-sum(as.numeric(sf::st_area(sf::st_difference(union,domain))))/10000
  }
  out
}
cell_intersections <- function(left,right) {
  audit_cells(left);audit_cells(right);right<-sf::st_transform(right,sf::st_crs(left))
  a<-left["cell_id"];names(a)[names(a)=="cell_id"]<-"left_cell_id"
  b<-right["cell_id"];names(b)[names(b)=="cell_id"]<-"right_cell_id"
  out<-suppressWarnings(sf::st_intersection(a,b));out<-out[sf::st_dimension(out)==2,]
  out$intersection_ha<-as.numeric(sf::st_area(out))/10000
  out
}
