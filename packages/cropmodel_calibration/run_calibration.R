#!/usr/bin/env Rscript
# The canonical repository owns this CLI; do not maintain a second copy.
argument <- grep("^--file=", commandArgs(FALSE), value=TRUE)[[1]]
folder <- dirname(normalizePath(sub("^--file=", "", argument), mustWork=TRUE))
script <- file.path(dirname(folder), "cropmodelcalibration", "run_calibration.R")
if (!file.exists(script)) stop("Missing canonical sibling CLI: ", script)
source(script, local=globalenv())
