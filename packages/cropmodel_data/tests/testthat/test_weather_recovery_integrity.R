library(testthat)
library(cropmodeldata)
fixture <- testthat::test_path('..','fixtures','agera5_2001_complete.csv')

test_that('year bounds require every boundary day, including leap day', {
  p <- tempfile(fileext='.WTH'); on.exit(unlink(p))
  dates <- seq(as.Date('2000-01-01'),as.Date('2000-12-31'),by='day')
  rows <- paste(format(dates,'%Y%j'),'12 25 15 2 10 60 3')
  writeLines(rows,p); expect_true(is_wth_valid(p,2000,start_year=2000))
  for (part in list(rows[-1],head(rows,-1),rows[183],rows[-60])) {
    writeLines(part,p); expect_false(is_wth_valid(p,2000,start_year=2000))
  }
  writeLines(rows[1:60],p)
  expect_true(is_wth_valid(p,2000,start_year=2000,end_date='2000-02-29'))
  expect_false(is_wth_valid(p,2000,start_year=2000,end_date='2000-03-01'))
})

test_that('cache validates individual forcing values and multicell calendars', {
  p<-tempfile(fileext='.csv'); on.exit(unlink(p))
  original<-read.csv(fixture,check.names=FALSE)
  for (bad in c(NA,Inf,-99)) {
    x<-original; x$Solar_Radiation_Flux[6]<-bad; write.csv(x,p,row.names=FALSE)
    expect_false(cropmodeldata:::.agera5_validate_timeseries_csv(p,2001))
  }
  other<-original;other$longitude<- -89.9
  write.csv(rbind(original,other),p,row.names=FALSE)
  expect_true(cropmodeldata:::.agera5_validate_timeseries_csv(p,2001))
  expect_false(cropmodeldata:::.agera5_validate_timeseries_csv(p,2001,area=c(40.05,-90.05,39.95,-89.95)))
  write.csv(rbind(original,other[-1,]),p,row.names=FALSE)
  expect_false(cropmodeldata:::.agera5_validate_timeseries_csv(p,2001))
})

test_that('R download accepts staged response despite post-transfer exception', {
  skip_if_not_installed('ecmwfr')
  work<-tempfile();dir.create(work);on.exit(unlink(work,recursive=TRUE))
  local_mocked_bindings(.agera5_ensure_ecmwfr_key=function(...) invisible(TRUE), .package='cropmodeldata')
  local_mocked_bindings(wf_request=function(request,path,...) {
    file.copy(fixture,file.path(path,request$target));stop('post-transfer error')
  },.package='ecmwfr')
  job<-list(year=2001,area=c(40.05,-90.05,39.95,-89.95),cache_dir=work,data_format='csv')
  dest<-cropmodeldata:::.agera5_download_timeseries_job(job)
  expect_true(file.exists(dest))
  expect_true(cropmodeldata:::.agera5_validate_timeseries_csv(dest,2001))
  expect_equal(cropmodeldata:::.agera5_download_timeseries_job(job),dest)
})

test_that('parallel R assembly reads complete cached years without credentials or network', {
  work<-tempfile();dir.create(work);on.exit(unlink(work,recursive=TRUE))
  local_mocked_bindings(.agera5_ensure_ecmwfr_key=function(...) stop('unexpected credentials'), .package='cropmodeldata')
  points<-data.frame(ID='00000001',LAT=40,LONG=-90)
  area<-cropmodeldata:::.agera5_split_timeseries_chunks(40,-90,.1)[[1]]$area
  for(y in 2001:2002) {
    x<-read.csv(fixture,check.names=FALSE); x$valid_time<-sub('2001',as.character(y),x$valid_time)
    write.csv(x,cropmodeldata:::.agera5_timeseries_cache_path(work,y,area),row.names=FALSE)
  }
  out<-file.path(work,'weather')
  process_weather_agera5(points,2001,2002,out,'ID','LAT','LONG',2,NULL,work,
                        agera5_backend='timeseries',agera5_timeseries_chunk_degrees=.1,cache_only=TRUE)
  expect_true(is_wth_valid(file.path(out,'00000001.WTH'),2002,start_year=2001))
})

test_that('tiles publish complete histories before advancing and isolate missing years', {
  for (missing_year in c(FALSE, TRUE)) {
    work <- tempfile(); dir.create(work)
    out <- file.path(work, 'weather')
    points <- data.frame(ID=c('00000001','00000002','00000003'),
                         LAT=c(40,40,40), LONG=c(-90,-90,-87.6))
    chunks <- cropmodeldata:::.agera5_split_timeseries_chunks(points$LAT, points$LONG, 1.2)
    paths <- list()
    for (tile in seq_along(chunks)) for (year in 2001:2002) {
      x <- read.csv(fixture, check.names=FALSE)
      x$valid_time <- sub('2001', as.character(year), x$valid_time)
      x$longitude <- points$LONG[chunks[[tile]]$idx[1]]
      path <- file.path(work, paste0(tile, '-', year, '.csv'))
      write.csv(x, path, row.names=FALSE)
      paths[[paste(tile, year)]] <- path
    }
    calls <- integer()
    local_mocked_bindings(.agera5_download_timeseries_job=function(job) {
      tile <- which(vapply(chunks, function(x) identical(x$area, job$area), logical(1)))
      if (tile == 2L) {
        expect_identical(file.exists(file.path(out, '00000001.WTH')), !missing_year)
        expect_identical(file.exists(file.path(out, '00000002.WTH')), !missing_year)
      }
      calls <<- c(calls, tile)
      if (missing_year && tile == 1L && job$year == 2002L) return(NULL)
      paths[[paste(tile, job$year)]]
    }, .package='cropmodeldata')
    cropmodeldata:::.process_weather_agera5_timeseries(points,2001,2002,out,'ID','LAT','LONG',
                                                  1,NULL,work,agera5_timeseries_chunk_degrees=1.2,
                                                  cache_only=TRUE)
    expect_equal(calls, c(1L,1L,2L,2L))
    expect_true(is_wth_valid(file.path(out,'00000003.WTH'),2002,start_year=2001))
    if (!missing_year) {
      expect_true(is_wth_valid(file.path(out,'00000001.WTH'),2002,start_year=2001))
      expect_equal(readLines(file.path(out,'00000001.WTH'))[-(1:4)],
                   readLines(file.path(out,'00000003.WTH'))[-(1:4)])
    }
    expect_length(list.files(out, pattern='tmp-'), 0)
    unlink(work, recursive=TRUE)
  }
})
