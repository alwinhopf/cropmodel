# Portable installed-package test. Synthetic fixture; no DSSAT/APSIM installation.
args <- commandArgs(trailingOnly=TRUE)
root <- normalizePath(args[[1]], mustWork=TRUE)
dir.create(args[[2]], recursive=TRUE, showWarnings=FALSE)
out <- normalizePath(args[[2]], mustWork=TRUE)
library(cropmodelruntime)
library(cropmodelcalibration)
python <- Sys.getenv('CROPMODEL_PYTHON', unset=Sys.which(if (.Platform$OS.type=='windows') 'python' else 'python3'))
options(cropmodel.python=python)
template <- file.path(out, 'template');dir.create(template,showWarnings=FALSE)
jsonlite::write_json(list(Name='Simulations',gain=2,cycles=1,Children=list()),file.path(template,'test.apsimx'),auto_unbox=TRUE)
spec <- RunSpec('apsim','r-fixture',template,'test.apsimx',
 command=c(python,file.path(root,'workflows/tests/fixture_model.py')),
 mappings=list(list(table='Seasonal',column='Yield',variable='yield',kind='seasonal',unit='kg/ha',simulation_column='SimulationID',cycle_column='Cycle')),
 parameters=list(list(name='gain',lower=.5,upper=4,target=list(node='Simulations',property='gain'))))
cache <- file.path(out,'cache')
actual <- run(spec,cache)
stopifnot(actual$status %in% c('success','cached'),actual$records[[1]]$value==2000)
stopifnot(run(spec,cache)$status=='cached')
observations <- actual$records; observations[[1]]$sigma <- 1
stopifnot(score(list(actual),observations)==0)
fit <- calibrate(list(spec),observations,list(list(name='gain',lower=.5,upper=4,start=2)),cache,n=3L,seed=11L)
stopifnot(fit$best_theta$gain==2,fit$training_score==0)
bad <- spec;bad$task_id <- 'bad';bad$mappings[[1]]$column <- 'Missing'
failed <- run(bad,cache)
stopifnot(failed$status=='error',is.infinite(score(list(failed),observations)))
jsonlite::write_json(list(passed=TRUE,scope='Installed R/Python bridge with synthetic subprocess fixture',yield=actual$records[[1]]$value,score=fit$training_score),file.path(out,'r-contracts.json'),auto_unbox=TRUE)
cat('PASS: installed R bridge, native Python subprocess, score, calibration, cache and errors\n')
