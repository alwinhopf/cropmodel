args <- commandArgs(trailingOnly=TRUE)
root <- normalizePath(args[[1]])
library(cropmodelruntime)
library(cropmodelcalibration)
payload <- jsonlite::read_json(args[[2]],simplifyVector=FALSE)
canonical <- function(x) {
  if(!is.list(x)) return(x)
  if(!is.null(names(x))) x <- x[sort(names(x))]
  lapply(x,canonical)
}
equal <- function(a,b) isTRUE(all.equal(canonical(a),canonical(b),tolerance=1e-10))
actual <- run_grid(payload$config$tasks,payload$config$cache_dir,workers=4L)
stopifnot(all(vapply(actual,function(r) r$status=='cached',logical(1))))
for(i in seq_along(actual)) stopifnot(equal(actual[[i]]$records,payload$results[[i]]$records))
stopifnot(abs(score(actual,payload$observations)-payload$score)<1e-10)
fit <- calibrate(payload$config$tasks[1],payload$observations,payload$parameters,
                 payload$config$cache_dir,method='lhs',n=4L,seed=11L)
stopifnot(equal(fit$best_theta,payload$fit$best_theta),abs(fit$training_score-payload$fit$training_score)<1e-10)
bad <- payload$config$tasks[[1]]
bad$task_id <- 'R-invalid-report'
bad$mappings[[1]]$column <- 'NoSuchOutput'
failed <- run(bad,payload$config$cache_dir)
stopifnot(failed$status=='error', is.infinite(score(list(failed),payload$observations)))
cat('PASS: four real APSIM cells, 4408 R/Python records, cache replay, LHS fit, scores, and failed task propagation\n')
