\name{input_recovery}
\alias{acquire_input_lock}
\alias{release_input_lock}
\alias{repair_fallback_weather}
\alias{record_provider_outcome}
\title{Input preparation locking and recovery helpers}
\description{Coordinate preparation of shared input directories, apply configured weather repairs before spatial fallback, and record per-point download outcomes.}
\usage{
acquire_input_lock(directory, timeout_seconds = 86400)
release_input_lock(lock)
repair_fallback_weather(directory, ids, config = list())
record_provider_outcome(output_dir, point_id, status, reason = "")
}
\arguments{
\item{directory, output_dir}{Input directory.}
\item{timeout_seconds}{Maximum lock wait in seconds.}
\item{lock}{Handle returned by acquire_input_lock.}
\item{ids, point_id}{Point identifiers.}
\item{config}{Weather repair configuration.}
\item{status, reason}{Diagnostic status and explanation.}
}
\value{A lock handle for acquisition; the other helpers are called for their side effects.}
