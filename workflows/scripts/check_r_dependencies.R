# Installation success does not guarantee that compiled dependencies can load.
# loadNamespace preserves the actual DLL/ABI error for CI diagnostics.
for (package in c("sensitivity", "posterior", "DBI", "RSQLite", "processx", "testthat")) {
  loadNamespace(package)
  cat(package, as.character(packageVersion(package)), "loaded\n")
}
