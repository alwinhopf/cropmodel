library(cropmodelcalibration)
# Tests exercise installed native functions, including private regression helpers.
ns <- asNamespace("cropmodelcalibration")
for (name in setdiff(ls(ns, all.names=TRUE), c(".__NAMESPACE__.", ".__S3MethodsTable__.", ".packageName"))) assign(name, get(name, ns), envir=globalenv())
reporter <- testthat::MultiReporter$new(list(testthat::SummaryReporter$new(),
  testthat::JunitReporter$new(file=file.path(getwd(), "r-test-results.xml"))))
testthat::test_dir("tests/testthat", stop_on_failure=TRUE, reporter=reporter)
