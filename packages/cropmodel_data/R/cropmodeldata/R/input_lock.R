# OS-backed locks are released automatically if a process exits unexpectedly.
# Keep the lock file: unlinking it permits two different inodes to be locked.
acquire_input_lock <- function(directory, timeout_seconds = 86400) {
  dir.create(directory, recursive = TRUE, showWarnings = FALSE)
  path <- file.path(normalizePath(directory, mustWork = TRUE), ".input-preparation.lock")
  message("[input lock] waiting for ", directory)
  lock <- filelock::lock(path, timeout = timeout_seconds * 1000)
  if (is.null(lock)) stop("Input preparation lock timed out: ", directory)
  message("[input lock] acquired ", directory)
  lock
}

release_input_lock <- function(lock) {
  if (!is.null(lock)) filelock::unlock(lock)
  invisible(NULL)
}
