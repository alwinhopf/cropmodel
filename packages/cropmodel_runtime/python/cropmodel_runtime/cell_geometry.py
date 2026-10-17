"""Audit spatial support and intersect grids without assuming nested cells."""
import geopandas as gpd


def audit_cells(cells, boundary=None):
    if cells.crs is None or not cells.crs.is_projected:raise ValueError('Projected cell geometry required')
    if cells.cell_id.duplicated().any():raise ValueError('Duplicate cell IDs')
    if not cells.geometry.is_valid.all():raise ValueError('Invalid cell geometry')
    union=cells.geometry.union_all()
    answer=dict(sum_area_ha=float(cells.area.sum()/10000),union_area_ha=float(union.area/10000),
                overlap_area_ha=float((cells.area.sum()-union.area)/10000))
    if boundary is not None:
        domain=boundary.to_crs(cells.crs).geometry.union_all()
        answer.update(uncovered_domain_ha=float(domain.difference(union).area/10000),
                      outside_domain_ha=float(union.difference(domain).area/10000))
    return answer


def cell_intersections(left,right):
    """Geometric overlap only; never use these fractions as cropland weights."""
    audit_cells(left);audit_cells(right)
    right=right.to_crs(left.crs)
    a=left[['cell_id','geometry']].rename(columns={'cell_id':'left_cell_id'})
    b=right[['cell_id','geometry']].rename(columns={'cell_id':'right_cell_id'})
    out=gpd.overlay(a,b,how='intersection',keep_geom_type=True)
    out['intersection_ha']=out.area/10000
    return out
