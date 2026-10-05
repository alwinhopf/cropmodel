# Install local R sources without imposing Git revisions on sibling packages.
# Usage from the workspace parent: Rscript scripts/install_local.R WORKSPACE [LIBRARY]
args <- commandArgs(trailingOnly=TRUE)
if (!length(args)) stop('Usage: Rscript workflows/scripts/install_local.R WORKSPACE [LIBRARY]')
root <- normalizePath(args[[1]], mustWork=TRUE)
packages <- c('packages/cropmodel_data/R/cropmodeldata', 'packages/cropmodel_runtime/R/cropmodelruntime',
              'packages/cropmodel_calibration/R/cropmodelcalibration')
for (p in packages) if (!file.exists(file.path(root,p,'DESCRIPTION'))) stop('Missing local R package: ',p)
if (length(args)>1L) {
  dir.create(args[[2]], recursive=TRUE, showWarnings=FALSE)
  .libPaths(c(normalizePath(args[[2]]), .libPaths()))
}
if (!requireNamespace('remotes',quietly=TRUE)) install.packages('remotes',repos='https://cloud.r-project.org')
# Build/install subprocesses should not activate a repository's unrelated renv profile.
install_profile <- tempfile(); file.create(install_profile)
Sys.setenv(R_PROFILE_USER=install_profile)
for (p in packages) remotes::install_local(file.path(root,p), dependencies=NA, upgrade='never', force=TRUE)
cat('Installed current local R sources. Restart R after updating; use options(cropmodel.python=...) for the Python bridge.\n')

unlink(install_profile)
