library(testthat)
test_that('DayCent native report identity and valid zeros survive the R bridge', {
  python <- Sys.getenv('CROPMODEL_PYTHON', unset='')
  skip_if(!nzchar(python) || !file.exists(python), 'explicit Python runtime unavailable')
  template <- tempfile('daycent-r-'); dir.create(template)
  cache <- tempfile('daycent-cache-')
  on.exit(unlink(c(template,cache),recursive=TRUE),add=TRUE)
  writeLines('fixture schedule',file.path(template,'experiment.sch'))
  script <- file.path(template,'fixture.py')
  writeLines(c('from pathlib import Path',
    "Path('simulation.bin').write_bytes(b'fixture')",
    "Path('harvest.csv').write_text('time,dayofyr,cgrain\\n2016.33,139,0\\n')",
    "print('Execution success.')"),script)
  spec <- RunSpec('daycent','Rfixture',template,'experiment.sch',c(python,script),
    list(list(kind='event',variable='seed',table='harvest.csv',column='cgrain',
      date_column='date',unit='g C/m2')))
  first <- run(spec,cache); second <- run(spec,cache)
  expect_identical(first$status,'success')
  expect_identical(second$status,'cached')
  expect_equal(first$records[[1]]$value,0)
  expect_identical(first$records[[1]]$date,'2016-05-18')
})
