# PROJ can fetch datum-shift grids from cdn.proj.org, and terra switches that on when it
# loads. Where that server cannot be reached, NAD83 coordinates (EPSG:5070 and 4269, used by
# gNATSGO and PRISM) become NaN without an error. Python's pyproj leaves it off, so with it
# off both languages sample the same cells. PROJ_NETWORK=ON in the environment keeps it on.
.onLoad <- function(libname, pkgname) {
  if (toupper(Sys.getenv("PROJ_NETWORK")) %in% c("ON", "YES", "TRUE")) return(invisible())
  switch_off <- function(...) suppressWarnings(sf::sf_proj_network(FALSE))
  setHook(packageEvent("terra", "onLoad"), switch_off)
  if (isNamespaceLoaded("terra")) switch_off()
  invisible()
}
