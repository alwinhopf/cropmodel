library(cropmodelcalibration)
# Tests exercise installed native functions, including private regression helpers.
ns <- asNamespace("cropmodelcalibration")
for (name in setdiff(ls(ns, all.names=TRUE), c(".__NAMESPACE__.", ".__S3MethodsTable__.", ".packageName"))) assign(name, get(name, ns), envir=globalenv())
testthat::test_dir("tests/testthat", stop_on_failure=TRUE)
