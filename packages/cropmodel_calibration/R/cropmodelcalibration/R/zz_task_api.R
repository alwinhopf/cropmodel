.native_score <- score
.native_calibrate <- calibrate
# Uses cropmodel_runtime's JSON bridge, preserving a single optimizer implementation.
# Task scoring has a distinct entry point; preserve the native three-argument API.
score_specs <- function(results, observations)
  cropmodel_request("score", list(results=unname(results), observations=unname(observations)))
score <- function(results, obs_table=NULL, cfg=NULL, observations=obs_table) {
  if (!is.null(cfg)) return(.native_score(results, observations, cfg))
  score_specs(results, observations)
}
calibrate_specs <- function(specs, observations, parameters, cache_dir, method="lhs", n=20L,
                      seed=42L, workers=1L, maxiter=20L, popsize=8L, engine_options=list())
  cropmodel_request("calibrate", list(specs=unname(specs), observations=unname(observations),
    parameters=unname(parameters), cache_dir=cache_dir, method=method, n=n, seed=seed,
    workers=workers, maxiter=maxiter, popsize=popsize, engine_options=engine_options))
leave_one_site_out <- function(specs, observations, parameters, cache_dir, ...)
  cropmodel_request("leave_one_site_out", c(list(specs=unname(specs), observations=unname(observations),
    parameters=unname(parameters), cache_dir=cache_dir), list(...)))

calibrate <- function(specs=NULL, ..., cfg=NULL, config=NULL) {
  supplied <- sum(!vapply(list(specs, cfg, config), is.null, logical(1)))
  if (supplied != 1L) stop("Supply exactly one of specs, cfg or config.")
  input <- if (!is.null(cfg)) cfg else if (!is.null(config)) config else specs
  if (!is.null(input$model) || !is.null(input$calibrator)) .native_calibrate(input, ...)
  else calibrate_specs(input, ...)
}
