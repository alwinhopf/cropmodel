# Shared bounded recovery for transient service/network failures. Exhausting
# the budget raises a connectivity condition so callers can resume missing points
# without classifying them as missing geographic coverage.
.provider_transient <- function(error) {
  # An HTTP status decides where there is one: the digits of a URL would mislead.
  if (!is.null(error$http_status)) return(error$http_status %in% c(408L, 429L, 502L, 503L, 504L))
  if (grepl("certificate|peer verification|unknown ca", conditionMessage(error), ignore.case = TRUE)) return(FALSE)
  grepl("resolve host|resolv.*host|name resolution|nodename nor servname|connection|connect to|ssl connect error|ssl handshake|tls handshake|unexpected eof|timed? ?out|timeout|429|50[234]|temporarily unavailable",
        conditionMessage(error), ignore.case = TRUE)
}
.provider_retry <- function(operation, attempts = 5L, delay_seconds = 5, sleep = Sys.sleep,
                            max_delay_seconds = 60) {
  if (length(attempts) != 1L || !is.finite(attempts) || attempts < 1 || attempts != floor(attempts) ||
      length(delay_seconds) != 1L || !is.finite(delay_seconds) || delay_seconds < 0 ||
      length(max_delay_seconds) != 1L || !is.finite(max_delay_seconds) || max_delay_seconds < 0)
    stop("Retry attempts must be a positive integer and delays finite and nonnegative")
  for (attempt in seq_len(attempts)) {
    result <- tryCatch(list(value = operation()), error = function(e) e)
    if (!inherits(result, "error")) return(result$value)
    if (!.provider_transient(result)) stop(result)
    if (attempt == attempts) {
      stop(structure(list(message = paste("Provider connectivity unavailable after bounded retries:",
                                        conditionMessage(result)), call = NULL),
                     class = c("dssat_connectivity_error", "error", "condition")))
    }
    wait <- min(delay_seconds * 2^(attempt - 1L), max_delay_seconds)
    message(sprintf("Provider connection failed; retry %d/%d in %.0f seconds", attempt + 1L, attempts, wait))
    sleep(wait)
  }
}

# Run job(item) for each item on up to n_cores worker processes; results keep the order
# of the items. After an outage no further item is started, and the connectivity error is
# raised as such: foreach would try every item first and then raise a plain error.
.provider_map <- function(items, job, n_cores = 1L) {
  n_cores <- suppressWarnings(as.integer(n_cores))
  if (length(n_cores) != 1L || is.na(n_cores) || n_cores < 1L) stop("n_cores must be a positive integer.")
  n_cores <- min(n_cores, length(items))
  # One core stays in this process: no worker startup, and local mocks stay visible.
  if (n_cores <= 1L) return(lapply(items, job))
  failed <- tempfile("provider-failed-")
  cl <- parallel::makeCluster(n_cores)
  on.exit({ try(parallel::stopCluster(cl), silent = TRUE); unlink(failed) })
  parallel::clusterCall(cl, .provider_worker_setup, job, failed)
  results <- parallel::clusterApplyLB(cl, items, .provider_worker_run)
  errors <- Filter(function(result) inherits(result, "error"), results)
  outage <- Filter(function(error) inherits(error, "dssat_connectivity_error"), errors)
  if (length(errors)) stop(c(outage, errors)[[1]])
  results
}

# The job travels to each worker once instead of with every item.
.provider_worker <- new.env(parent = emptyenv())
.provider_worker_setup <- function(job, failed) {
  .provider_worker$job <- job
  .provider_worker$failed <- failed
  NULL
}
.provider_worker_run <- function(item) {
  if (file.exists(.provider_worker$failed)) return(NULL)
  tryCatch(.provider_worker$job(item), error = function(e) {
    file.create(.provider_worker$failed)
    e
  })
}
