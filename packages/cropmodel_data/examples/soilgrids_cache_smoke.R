# Run from cropmodel repository root; no installed-package replacement needed.
args <- commandArgs(TRUE)
if (length(args) != 2L) stop("Usage: soilgrids_cache_smoke.R CACHE_DIR OUTPUT_DIR")
pkgload::load_all("packages/cropmodel_data/R/cropmodeldata", quiet=TRUE)
dir.create(args[2], recursive=TRUE, showWarnings=FALSE)
points <- sf::st_as_sf(data.frame(ID="TEST000001", lon=-90, lat=32),
                      coords=c("lon","lat"), crs=4326)
process_soils_soilgrids_online(points, file.path(args[2],"mapping.csv"),
  file.path(args[2],"sol"), "ID", cache_dir=args[1])
path <- file.path(args[2],"sol","TEST000001.SOL")
issue <- soil_file_issue(path)
if (!is.null(issue)) stop(issue)
cat("PASS: local SoilGrids profile validated:", normalizePath(path), "\n")
