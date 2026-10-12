# Preparation does not enforce conversion provenance. Providers validate files.
provider_prepare_output <- function(output_dir, provider) {
  dir.create(output_dir, recursive = TRUE, showWarnings = FALSE)
  if (!dir.exists(output_dir)) stop("Cannot create provider output directory: ", output_dir)
  invisible(NULL)
}
