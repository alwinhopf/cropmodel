test_that("GridMET retries the official variable-specific archive only on failure", {
  original <- cropmodeldata:::.download_gridmet_nc
  for (abbrev in c("tmmn", "tmmx", "pr", "vs", "rmin", "rmax", "srad")) {
    for (outcomes in list(TRUE, c(FALSE, TRUE), c(FALSE, FALSE))) {
      urls <- character()
      helper <- original
      env <- new.env(parent = environment(original))
      env$.download_valid_netcdf <- function(url, dest) {
        urls <<- c(urls, url)
        outcomes[length(urls)]
      }
      environment(helper) <- env
      filename <- paste0(abbrev, "_2010.nc")
      primary <- paste0("http://www.northwestknowledge.net/metdata/data/", filename)
      expect_identical(helper(primary, file.path(tempdir(), filename), abbrev), tail(outcomes, 1))
      expected <- primary
      if (!outcomes[1]) expected <- c(expected, paste0(
        "https://thredds.northwestknowledge.net/thredds/fileServer/MET/", abbrev, "/", filename
      ))
      expect_identical(urls, expected)
    }
  }
})
