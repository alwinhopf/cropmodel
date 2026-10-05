args <- commandArgs(trailingOnly=TRUE)
root <- normalizePath(args[[1]])
validation <- normalizePath(args[[2]])
library(cropmodelruntime)
library(cropmodelcalibration)
cfg <- jsonlite::read_json(file.path(validation,'r-task-config.json'), simplifyVector=FALSE)
canonical <- function(x) {
  if (!is.list(x)) return(x)
  if (!is.null(names(x))) x <- x[sort(names(x))]
  lapply(x, canonical)
}
# R JSON list roundtrips preserve arrays, object-valued empty dictionaries, and null dates.
results <- run_grid(cfg$tasks, cfg$cache_dir, 1L)
stopifnot(results[[1]]$status == 'cached')
expected <- jsonlite::read_json(file.path(validation,'apsim-baseline.json'), simplifyVector=FALSE)
stopifnot(isTRUE(all.equal(canonical(results[[1]]$records), canonical(expected))))
obs <- jsonlite::read_json(file.path(validation,'synthetic-observations.json'), simplifyVector=FALSE)
stopifnot(score(results,obs) == 0)
params <- list(list(name='rue',lower=1.2,upper=1.8,start=1.5),list(name='grain_fill_tt',lower=450,upper=650,start=545))
fit <- calibrate(cfg$tasks,obs,params,cfg$cache_dir,n=4L,seed=17L)
expected_fit <- jsonlite::read_json(file.path(validation,'apsim-validation.json'))$calibration
stopifnot(isTRUE(all.equal(canonical(fit$best_theta),canonical(expected_fit$best_theta))), fit$training_score < 1e-10)
badobs <- obs;badobs[[1]]$date <- '2099-01-01'
stopifnot(is.infinite(score(results,badobs)))
# Test constructor as well as manifests, including singleton command vectors and empty objects.
x <- cfg$tasks[[1]]
spec <- RunSpec(x$model,x$task_id,x$template_dir,x$entrypoint,unlist(x$command),x$mappings,
                parameters=x$parameters,runtime_files=unlist(x$runtime_files),metadata=x$metadata,timeout=x$timeout)
constructed <- run(spec,cfg$cache_dir)
stopifnot(constructed$status %in% c('success','cached'), isTRUE(all.equal(canonical(constructed$records),canonical(expected))))
cat('PASS: R/Python real APSIM records, cache, LHS scores, missing-data penalty, and RunSpec constructor\n')
