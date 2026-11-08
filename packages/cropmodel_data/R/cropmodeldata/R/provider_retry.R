# Shared bounded recovery for transient service/network failures. Exhausting
# the budget raises a connectivity condition so callers can resume missing points
# without classifying them as missing geographic coverage.
.provider_transient <- function(error) {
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
