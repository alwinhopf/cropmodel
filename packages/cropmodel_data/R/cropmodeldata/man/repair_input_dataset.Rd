\name{repair_input_dataset}
\alias{repair_input_dataset}
\title{Optional Offline Dataset Repairs}
\description{Execute explicit, local-only repair and recovery operations through the shared Python policy.}
\usage{repair_input_dataset(manifest, dry_run = TRUE)}
\arguments{
\item{manifest}{A list of operation lists, or path to a JSON manifest. See the package README for supported operations and required fields.}
\item{dry_run}{Preview without publishing outputs. Dependencies must already exist.}
}
\value{A list containing validity, per-operation results, errors, and provenance.}
\details{Publication preserves originals and records source hashes. No network downloads are performed. Explicit cross-source transfers retain their donor identity. Numerical repairs are user-selected model compatibility assumptions.}
