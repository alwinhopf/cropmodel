# R-only platform policy; Python providers use spawn-safe process executors.
.soil_use_fork <- function(n_cores, os_type = .Platform$OS.type,
                           sysname = Sys.info()[["sysname"]]) {
  n_cores > 1L && os_type != "windows" && sysname != "Darwin"
}

# process_point(row) for each point on the workers `cl` (a cluster, a fork count or NULL).
# A forked worker that was killed, usually for lack of memory, leaves no answer at all:
# its points get not_answered(row), so that they are reported and retried.
.soil_each_point <- function(rows, process_point, cl, not_answered) {
  if (!is.numeric(cl)) return(pbapply::pblapply(rows, process_point, cl = cl))
  # mclapply only warns about a killed worker; the reason below says more.
  answers <- suppressWarnings(pbapply::pblapply(rows, function(row) list(process_point(row)), cl = cl))
  lapply(seq_along(rows), function(i)
    if (is.list(answers[[i]])) answers[[i]][[1]] else not_answered(rows[[i]]))
}
.soil_worker_ended <- "worker process ended without an answer; run again, with fewer cores if this repeats"
