# Native R APSIM adapter validation, driven by the Python counterpart.
args <- commandArgs(trailingOnly=TRUE)
out <- normalizePath(args[[1]], mustWork=TRUE)
library(cropmodelcalibration)
cfg <- jsonlite::read_json(file.path(out, 'config.json'), simplifyVector=FALSE)
spec <- cfg$parameters$model_parameter$rue
kwargs <- list(exp_id='E1', cfg=cfg, crop=list(platform='apsim_ng'),
               param_specs=list(spec), run_root=cfg$calibrator$workdir,
               treatments=1L, exe=resolve_apsim_executable(cfg))
first <- do.call(spawn_and_run_apsim, c(list(theta=list(rue=1.5)), kwargs))
stopifnot(first$status %in% c('success', 'cached'))
second <- do.call(spawn_and_run_apsim, c(list(theta=list(rue=1.5)), kwargs))
stopifnot(second$status == 'cached')
expected <- read.csv(file.path(out, 'python-records.csv'), stringsAsFactors=FALSE)
canonical <- function(x) {
  x$date <- ifelse(x$kind == 'timeseries', substr(as.character(x$date),1,10), '')
  x$key <- paste(x$exp_id, x$treatment, x$kind, x$variable, x$date, x$unit, sep='|')
  x[order(x$key), c('key','value')]
}
actual <- canonical(first$simulated)
expected <- canonical(expected)
stopifnot(identical(actual$key, expected$key),
          isTRUE(all.equal(actual$value, expected$value, tolerance=1e-10)))
fit <- calibrate_fixed_design(cfg, data.frame(rue=c(1.2,1.5,1.8)), progress=FALSE)
stopifnot(fit$best_theta$rue == 1.5, fit$best$score < 1e-12, max(fit$design$score) > 0)
jsonlite::write_json(list(passed=TRUE, records=nrow(actual), best_theta=fit$best_theta,
                         best_score=fit$best$score, cached_replay=TRUE),
                    file.path(out,'r-native.json'), auto_unbox=TRUE, pretty=TRUE)
cat('PASS: native R/Python APSIM records, fixed-design selection and cache replay\n')
