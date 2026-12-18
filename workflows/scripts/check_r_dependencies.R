# Enforce the installed version: setup-r-dependencies may resolve an any:: ref
# to the latest binary even when that ref includes a version suffix.
ensure_r43_macos_tbb <- function(platform = Sys.info()[["sysname"]],
                                 r_version = getRversion(), lib = .libPaths()[[1]],
                                 installer = remotes::install_version) {
  if (platform != "Darwin" || r_version < "4.3" || r_version >= "4.4") return(invisible(NULL))
  expected <- "5.1.10"
  installed <- tryCatch(as.character(packageVersion("RcppParallel", lib.loc = lib)),
                        error = function(e) "")
  if (installed != expected) {
    installer("RcppParallel", version = expected, lib = lib,
      repos = "https://cloud.r-project.org", type = "source",
      dependencies = FALSE, upgrade = "never", force = TRUE)
  }
  stopifnot(as.character(packageVersion("RcppParallel", lib.loc = lib)) == expected)
  cat("R 4.3 macOS TBB compatibility: RcppParallel", expected, "\n")
}
ensure_r43_macos_tbb()

# Installation success does not guarantee that compiled dependencies can load.
# loadNamespace preserves the actual DLL/ABI error for CI diagnostics.
for (package in c("sensitivity", "posterior", "DBI", "RSQLite", "processx", "testthat", "xml2", "R.utils", "zoo")) {
  loadNamespace(package)
  cat(package, as.character(packageVersion(package)), "loaded\n")
}
