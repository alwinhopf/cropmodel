# In-season forecast, identifiability/adequacy diagnostics, and new-crop
# scaffolding. R twins of python/cropmodelcalibration/{forecast,diagnostics,scaffold}.py.
# The pure numeric helpers (percentiles, anchor, diagnostics) port exactly.

# ---- prediction from the best-fitting curves ------------------------------
# Follow the curves that fit the observations best past the last observation, as far as
# the observed weather goes. See forecast.py for the settings of the `forecast` block.

.CURVE_WEIGHTINGS <- c("none", "inverse_error")

# Quantiles of weighted values; equal weights give the usual (type 7) quantiles.
.weighted_quantiles <- function(values, weights, probs) {
  sorted <- order(values); values <- values[sorted]; weights <- weights[sorted]
  n <- length(values)
  if (n == 1L) return(rep(values, length(probs)))
  position <- (seq_len(n) - 1) * weights + (n - 1) * (cumsum(weights) - weights)
  stats::approx(position / position[n], values, xout = probs, rule = 2)$y
}

#' Daily percentiles of `variable` across an ensemble of simulated curves.
#'
#' `weights` holds one weight per curve (default: all equal). `best` is the position of
#' the best-fitting curve, whose values are then added as column `best`. `n` counts the
#' curves that still run on that day. Curves that carry a `treatment` column are
#' summarised per treatment (first column `treatment`); pooling would report treatment
#' differences as uncertainty. Mirrors forecast.py:ensemble_percentiles.
#' @export
ensemble_percentiles <- function(curves, variable = "LAID", quantiles = c(0.1, 0.5, 0.9),
                                 weights = NULL, best = NULL) {
  weights <- if (is.null(weights)) rep(1, length(curves)) else as.numeric(weights)
  empty <- vapply(curves, function(c) is.null(c) || nrow(c) == 0, logical(1))
  usable <- curves[!empty]
  if (length(usable) && all(vapply(usable, function(c) "treatment" %in% names(c), logical(1)))) {
    treatments <- sort(unique(unlist(lapply(usable, function(c) as.integer(c$treatment)))))
    parts <- lapply(treatments, function(trt) {
      part <- ensemble_percentiles(lapply(curves, function(c) if (is.null(c) || nrow(c) == 0) NULL else
        c[as.integer(c$treatment) %in% trt, setdiff(names(c), "treatment"), drop = FALSE]),
        variable, quantiles, weights, best)
      if (nrow(part)) cbind(data.frame(treatment = trt), part) else NULL
    })
    parts <- Filter(Negate(is.null), parts)
    if (length(parts)) return(do.call(rbind, parts))
  }
  frames <- list()
  for (i in which(!empty & weights > 0)) {
    curve <- curves[[i]]
    if (!all(c(variable, "date") %in% names(curve))) next
    day <- data.frame(date = as.Date(curve$date), value = as.numeric(curve[[variable]]),
                      weight = rep(weights[i], nrow(curve)), curve = rep(i, nrow(curve)))
    frames[[length(frames) + 1L]] <- day[stats::complete.cases(day), ]
  }
  all_days <- do.call(rbind, frames)
  columns <- c("date", if (!is.null(best)) "best", "p10", "p50", "p90", "mean", "n")
  if (is.null(all_days) || nrow(all_days) == 0) {
    return(data.frame(date = as.Date(character(0)), best = numeric(0), p10 = numeric(0), p50 = numeric(0),
                      p90 = numeric(0), mean = numeric(0), n = integer(0))[columns])
  }
  dates <- sort(unique(all_days$date))
  days <- lapply(split(seq_len(nrow(all_days)), match(all_days$date, dates)), function(rows) {
    value <- all_days$value[rows]; weight <- all_days$weight[rows]
    own <- if (is.null(best)) NA_real_ else value[all_days$curve[rows] == best]
    c(if (length(own)) mean(own) else NA_real_, .weighted_quantiles(value, weight, quantiles),
      sum(value * weight) / sum(weight), length(rows))
  })
  out <- as.data.frame(unname(do.call(rbind, days)))
  names(out) <- c("best", "p10", "p50", "p90", "mean", "n")
  out$n <- as.integer(out$n)
  cbind(data.frame(date = dates), out)[columns]
}

#' Shift a forecast to start from the last observation, decaying over `decay_days`.
#'
#' The range moves with `p50`; a `best` column has its own gap. A shift never makes a
#' quantity negative that the model simulates as zero or more. Mirrors
#' forecast.py:anchor_correction.
#' @export
anchor_correction <- function(forecast, last_obs_value, last_obs_date, decay_days = 21,
                              mode = "additive", cols = c("p10", "p50", "p90", "mean")) {
  out <- forecast
  if (nrow(out) == 0 || is.na(last_obs_value)) return(out)
  last_obs_date <- as.Date(last_obs_date)
  anchor_row <- out[out$date == last_obs_date, , drop = FALSE]
  if (nrow(anchor_row) == 0) {
    prior <- out[out$date <= last_obs_date, , drop = FALSE]
    if (nrow(prior) == 0) return(out)
    anchor_row <- prior[nrow(prior), , drop = FALSE]
  }
  days_past <- pmax(as.numeric(out$date - last_obs_date), 0)
  weight <- ifelse(days_past <= decay_days, 1.0 - days_past / max(decay_days, 1), 0.0)
  weight <- ifelse(out$date < last_obs_date, 0.0, weight)
  members <- list(best = "best", p50 = cols)
  for (reference in intersect(names(members), names(out))) {
    simulated <- as.numeric(anchor_row[[reference]][1])
    if (is.na(simulated) || (mode == "multiplicative" && simulated == 0)) next
    for (c in intersect(members[[reference]], names(out))) {
      adjusted <- if (mode == "multiplicative") {
        out[[c]] * (1.0 + (last_obs_value / simulated - 1.0) * weight)
      } else out[[c]] + (last_obs_value - simulated) * weight
      if (all(out[[c]] >= 0, na.rm = TRUE)) adjusted <- pmax(adjusted, 0)
      out[[paste0(c, "_adj")]] <- adjusted
    }
  }
  if (any(endsWith(names(out), "_adj"))) out$anchor_weight <- weight
  out
}

#' Forecast spread (P90-P10) vs lead time. Mirrors forecast.py:lead_time_table.
#' @export
lead_time_table <- function(forecast, last_obs_date) {
  if (nrow(forecast) == 0) return(data.frame(lead_days = integer(0), date = as.Date(character(0)),
                                            p50 = numeric(0), spread = numeric(0), rel_spread = numeric(0)))
  last_obs_date <- as.Date(last_obs_date)
  out <- forecast[forecast$date >= last_obs_date, , drop = FALSE]
  out$lead_days <- as.integer(out$date - last_obs_date)
  out$spread <- out$p90 - out$p10
  out$rel_spread <- out$spread / ifelse(out$p50 == 0, NA, out$p50)
  out[, c(intersect("treatment", names(out)), "lead_days", "date", "p50", "spread", "rel_spread")]
}

# The best parameter set and the next best ones, up to `n`: list(list(theta, score)).
# Sets that failed (no finite score) or repeat an earlier one are left out. Mirrors
# forecast.py:_ranked_sets.
.ranked_sets <- function(result, n) {
  best <- as.list(result$best_theta); design <- result$design
  cols <- if (is.null(design)) character(0) else intersect(result$space$names, names(design))
  key <- function(theta) paste(sprintf("%.10f", as.numeric(unlist(theta[cols]))), collapse = "\r")
  scored <- list()
  if (length(cols) && nrow(design)) {
    scores <- if ("score" %in% names(design)) as.numeric(design$score) else rep(NA_real_, nrow(design))
    rows <- if ("score" %in% names(design)) order(scores)[is.finite(sort(scores, na.last = TRUE))] else seq_len(nrow(design))
    scored <- lapply(rows, function(i) list(theta = as.list(design[i, cols, drop = FALSE]), score = scores[i]))
  }
  best_score <- result$best$score
  if (is.null(best_score)) {
    same <- Filter(function(set) key(set$theta) == key(best), scored)
    best_score <- if (length(same)) same[[1]]$score else NA_real_
  }
  chosen <- list(list(theta = best, score = as.numeric(best_score))); seen <- key(best)
  for (set in scored) {
    if (length(chosen) >= n) break
    if (key(set$theta) %in% seen) next
    seen <- c(seen, key(set$theta)); chosen[[length(chosen) + 1L]] <- set
  }
  chosen
}

# The best parameter set and the next best ones, up to `n` (0: only the best).
.behavioural_thetas <- function(result, n) lapply(.ranked_sets(result, n), `[[`, "theta")

# Scores as errors: squared scores are brought back to the scale of the error.
.curve_errors <- function(scores, cfg) if (.score_is_rmse(cfg)) scores else sqrt(pmax(scores, 0))

# Weight of each curve in the range (forecast.curve_weighting), 1 for the best.
# inverse_error: (smallest error / error) ^ curve_weight_power. The default power 2 is
# inverse-variance weighting. Mirrors forecast.py:_curve_weights.
.curve_weights <- function(scores, cfg) {
  fcfg <- .cfg_get(cfg, "forecast", list())
  mode <- tolower(as.character(.cfg_get(fcfg, "curve_weighting", "none")))
  if (!mode %in% .CURVE_WEIGHTINGS)
    stop("forecast.curve_weighting '", mode, "' is not one of ", paste(.CURVE_WEIGHTINGS, collapse = ", "), ".")
  errors <- .curve_errors(scores, cfg)
  if (mode == "none" || !any(is.finite(errors))) return(rep(1, length(errors)))
  smallest <- min(errors, na.rm = TRUE)
  ratio <- ifelse(!is.na(errors) & errors > smallest, smallest / errors, 1)
  ratio^as.numeric(.cfg_get(fcfg, "curve_weight_power", 2))
}

#' The curves behind a forecast: `rank | best | score | error | weight | <parameters>`.
#'
#' `error` is the misfit in units of the observation error. For `weighting: sigma` it
#' grows with the number of observations, so only its ratios are meaningful. Mirrors
#' forecast.py:selected_curves.
#' @export
selected_curves <- function(cfg, result) {
  sets <- .ranked_sets(result, as.integer(.cfg_get(.cfg_get(cfg, "forecast", list()), "n_ensemble", 30)))
  scores <- vapply(sets, function(set) as.numeric(set$score), numeric(1))
  out <- data.frame(rank = seq_along(sets), best = seq_along(sets) == 1L, score = scores,
                    error = .curve_errors(scores, cfg), weight = .curve_weights(scores, cfg))
  for (name in names(result$best_theta))
    out[[name]] <- vapply(sets, function(set) as.numeric(set$theta[[name]] %||% NA_real_), numeric(1))
  out
}

#' Last day to report (`forecast.end`); `NULL`: as far as the weather goes.
#' Mirrors forecast.py:forecast_end.
#' @export
forecast_end <- function(cfg, as_of = NULL) {
  raw <- trimws(as.character(.cfg_get(.cfg_get(cfg, "forecast", list()), "end", "weather")))
  if (!nzchar(raw) || tolower(raw) == "weather") return(NULL)
  if (tolower(raw) == "as_of") {
    if (is.null(as_of)) stop("forecast.end: as_of needs an as-of date; use it with nowcast().")
    return(as.Date(as_of))
  }
  end <- if (grepl("^[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}$", raw)) as.Date(raw, format = "%Y-%m-%d") else NA
  if (is.na(end)) stop("forecast.end must be weather, as_of or a YYYY-MM-DD date (got '", raw, "').")
  end
}

# Last observations of one variable, found by its own or its model name.
.last_obs_for <- function(last_obs, variable, cfg) {
  mapping <- .cfg_get(.cfg_get(cfg, "engine", list()), "timeseries_outputs", list())
  model_name <- function(name) as.character(mapping[[name]] %||% name)
  for (name in names(last_obs)) if (model_name(name) == model_name(variable)) return(last_obs[[name]])
  NULL
}

.last_by_treatment <- function(last) !is.null(names(last)) && is.list(last[[1]])

# Label each day "fitted" (observations up to it) or "predicted". Mirrors forecast.py:_mark_phase.
.mark_phase <- function(table, last) {
  if (nrow(table) == 0) return(table)
  limit <- rep(as.Date(NA), nrow(table))
  if (!is.null(last) && .last_by_treatment(last)) {
    dates <- as.Date(vapply(last, function(seen) as.numeric(as.Date(seen[[1]])), numeric(1)), origin = "1970-01-01")
    limit <- if ("treatment" %in% names(table)) unname(dates[match(as.character(table$treatment), names(last))])
             else rep(max(dates), nrow(table))
  } else if (!is.null(last)) limit <- rep(as.Date(last[[1]]), nrow(table))
  at <- match("date", names(table))
  cbind(table[seq_len(at)], phase = ifelse((table$date <= limit) %in% TRUE, "fitted", "predicted"),
        table[-seq_len(at)], stringsAsFactors = FALSE)
}

# Anchor each treatment to its own last observation. `last` is a named list by
# treatment of list(date, value), or one list(date, value) for a single treatment.
# Mirrors forecast.py:_anchor_by_treatment.
.anchor_by_treatment <- function(forecast, last, exp, decay) {
  if (nrow(forecast) == 0) return(forecast)
  by_treatment <- .last_by_treatment(last)
  if (!("treatment" %in% names(forecast))) {
    lo <- if (by_treatment) last[[1]] else last
    return(anchor_correction(forecast, lo[[2]], lo[[1]], decay_days = decay))
  }
  treatments <- unique(forecast$treatment)
  if (!by_treatment) {
    if (length(treatments) > 1L) {
      warning(sprintf("%s has %d treatments but one last observation without a treatment; anchor correction skipped.",
                      exp, length(treatments)), call. = FALSE)
      return(forecast)
    }
    last <- setNames(list(last), as.character(treatments))
  }
  parts <- lapply(treatments, function(trt) {
    part <- forecast[forecast$treatment == trt, , drop = FALSE]
    lo <- last[[as.character(trt)]]
    if (is.null(lo)) part else anchor_correction(part, lo[[2]], lo[[1]], decay_days = decay)
  })
  columns <- unique(unlist(lapply(parts, names)))
  parts <- lapply(parts, function(part) { part[setdiff(columns, names(part))] <- NA_real_; part[columns] })
  do.call(rbind, parts)
}

#' Run the best-fitting curves once and summarise them for each variable.
#'
#' `variables` are own or model names (default `forecast.variables`). `last_obs` is an
#' optional list `variable -> experiment -> treatment -> list(date, value)`: rows then
#' get a `phase` (`fitted` up to the variable's last observation, `predicted` after it or
#' without one) and, with `anchor_continuity`, columns shifted to start from that
#' observation. `as_of` is the date used by `forecast.end: as_of`. Returns
#' `variable -> experiment -> table`. Mirrors forecast.py:forecast_variables.
#' @export
forecast_variables <- function(cfg, result, variables = NULL, last_obs = NULL, as_of = NULL) {
  fcfg <- .cfg_get(cfg, "forecast", list())
  variables <- as.character(unlist(variables %||% .cfg_get(fcfg, "variables", list("LAID"))))
  end <- forecast_end(cfg, as_of)
  curves <- selected_curves(cfg, result)
  if (as.integer(.cfg_get(fcfg, "n_ensemble", 30)) > 1L && nrow(curves) == 1L) {
    warning("The calibration returned a single parameter set, so the range equals the best curve. ",
            "Use an estimator that keeps its samples, such as glue.", call. = FALSE)
  }
  thetas <- lapply(seq_len(nrow(curves)), function(i) as.list(curves[i, names(result$best_theta), drop = FALSE]))
  runs <- .spawn_ensemble(cfg, thetas, result$experiments)
  failed <- function(run) identical(tolower(as.character(run$status)), "error")

  out <- setNames(lapply(variables, function(variable) list()), variables)
  for (exp in result$experiments) {
    members <- lapply(runs, `[[`, exp)
    bad <- Filter(failed, members)
    if (length(bad)) warning(sprintf("%s: %d of %d curves failed and are left out: %s", exp, length(bad),
                                     length(members), substr(bad[[1]]$message, 1, 200)), call. = FALSE)
    for (variable in variables) {
      table <- ensemble_percentiles(
        lapply(members, function(m) if (failed(m)) NULL else forecast_curve(m, cfg, variable)),
        variable = variable, weights = curves$weight, best = 1L)
      if (nrow(table) == 0) {
        warning(sprintf("%s: no simulated values of %s; check that engine.timeseries_outputs (and for APSIM the daily report) provides it.",
                        exp, variable), call. = FALSE)
      } else if (!is.null(end)) table <- table[table$date <= end, , drop = FALSE]
      if (!is.null(last_obs)) {
        seen <- .last_obs_for(last_obs, variable, cfg)[[exp]]
        table <- .mark_phase(table, seen)
        if (!is.null(seen) && isTRUE(.cfg_get(fcfg, "anchor_continuity", TRUE)))
          table <- .anchor_by_treatment(table, seen, exp, as.integer(.cfg_get(fcfg, "decay_days", 21)))
      }
      rownames(table) <- NULL
      out[[variable]][[exp]] <- table
    }
  }
  out
}

#' Forecast one variable (default LAI): `experiment -> table`.
#'
#' `last_obs` is `experiment -> treatment -> list(date, value)`, or
#' `experiment -> list(date, value)` for an experiment with a single treatment. The
#' `last_obs` that `nowcast` returns, keyed by variable, works too. Mirrors
#' forecast.py:forecast_lai.
#' @export
forecast_lai <- function(cfg, result, last_obs = NULL, variable = "LAID") {
  if (!length(last_obs)) last_obs <- NULL
  if (!is.null(last_obs) && is.null(.last_obs_for(last_obs, variable, cfg)))
    last_obs <- setNames(list(last_obs), variable)
  forecast_variables(cfg, result, variable, last_obs = last_obs)[[variable]]
}

#' Read native or adapter time series for the shared forecast.
#' `variable` is an own or a model name. `forecast.treatment` selects one treatment;
#' otherwise all are returned with their `treatment` column.
#' @export
forecast_curve <- function(result, cfg, variable) {
  simulated <- result$simulated
  treatment <- .cfg_get(.cfg_get(cfg, "forecast", list()), "treatment", NULL)
  mapping <- .cfg_get(.cfg_get(cfg, "engine", list()), "timeseries_outputs", list())
  target <- as.character(mapping[[variable]] %||% variable)
  if (is.data.frame(simulated) && nrow(simulated)) {
    rows <- simulated[simulated$kind == "timeseries" & simulated$variable == target, , drop=FALSE]
    if (!is.null(treatment)) rows <- rows[rows$treatment == as.integer(treatment), , drop=FALSE]
    out <- data.frame(treatment=as.integer(rows$treatment), date=as.Date(rows$date),
                      value=suppressWarnings(as.numeric(rows$value)))
    names(out)[3] <- variable
    return(out)
  }
  curve <- result$plantgro
  if (!is.null(curve) && !(variable %in% names(curve)) && target %in% names(curve)) curve[[variable]] <- curve[[target]]
  if (!is.null(treatment) && !is.null(curve) && "treatment" %in% names(curve))
    curve <- curve[as.integer(curve$treatment) == as.integer(treatment), , drop = FALSE]
  curve
}

#' Compare each observation with the span of all tested curves.
#'
#' `results` are the objective results of the tested parameter sets. Returns
#' `exp_id | treatment | user_var | date | obs | sigma | sim_min | sim_max | inside`;
#' `inside` allows for the observation error. Mirrors forecast.py:observation_coverage.
#' @export
observation_coverage <- function(results) {
  key <- c("exp_id", "treatment", "user_var", "date")
  tables <- lapply(unname(results), function(result) {
    table <- result$residuals
    if (is.null(table) || nrow(table) == 0) return(NULL)
    table$sim[table$missing_simulation %in% TRUE] <- NA_real_
    id <- paste(table$exp_id, table$treatment, table$user_var, as.character(table$date), sep = "\r")
    cbind(table[c(key, "obs", "sigma", "sim")], id = paste(id, stats::ave(seq_along(id), id, FUN = seq_along), sep = "\r"))
  })
  all_rows <- do.call(rbind, tables)
  if (is.null(all_rows)) {
    return(data.frame(exp_id = character(0), treatment = integer(0), user_var = character(0),
                      date = as.Date(character(0)), obs = numeric(0), sigma = numeric(0), sim_min = numeric(0),
                      sim_max = numeric(0), inside = logical(0)))
  }
  out <- all_rows[!duplicated(all_rows$id), , drop = FALSE]
  spans <- split(all_rows$sim, factor(all_rows$id, levels = out$id))
  span <- function(edge) vapply(spans, function(sim) if (all(is.na(sim))) NA_real_ else edge(sim, na.rm = TRUE), numeric(1))
  out$sim_min <- unname(span(min)); out$sim_max <- unname(span(max))
  out$inside <- (out$obs >= out$sim_min - out$sigma & out$obs <= out$sim_max + out$sigma) %in% TRUE
  rownames(out) <- NULL
  out[c(key, "obs", "sigma", "sim_min", "sim_max", "inside")]
}

#' How the best curve fits each objective.
#'
#' `variable | share | n_obs | last_obs | error | rmse`: `share` as configured in
#' `objective.targets` (missing without targets), `error` in units of the observation
#' error and `rmse` in the variable's own unit. Mirrors forecast.py:target_table.
#' @export
target_table <- function(cfg, result) {
  shares <- objective_targets(cfg); resid <- result$best$residuals
  observed <- if (is.null(resid) || nrow(resid) == 0) character(0) else sort(unique(as.character(resid$user_var)))
  rows <- lapply(union(names(shares), observed), function(name) {
    part <- if (length(observed)) resid[as.character(resid$user_var) == name, , drop = FALSE] else NULL
    real <- if (is.null(part)) NULL else part[!part$missing_simulation %in% TRUE, , drop = FALSE]
    dates <- if (is.null(part)) NULL else part$date[!is.na(part$date)]
    rms <- function(values) if (length(values)) sqrt(mean(values^2)) else NA_real_
    data.frame(variable = name, share = if (name %in% names(shares)) shares[[name]] else NA_real_,
               n_obs = if (is.null(part)) 0L else nrow(part),
               last_obs = if (length(dates)) as.Date(max(dates)) else as.Date(NA),
               error = rms(real$resid / real$sigma), rmse = rms(real$resid), stringsAsFactors = FALSE)
  })
  if (!length(rows)) return(data.frame(variable = character(0), share = numeric(0), n_obs = integer(0),
                                       last_obs = as.Date(character(0)), error = numeric(0), rmse = numeric(0)))
  do.call(rbind, rows)
}

# ---- diagnostics ----------------------------------------------------------

.prior_std <- function(spec) {
  prior <- spec$prior; if (is.null(prior)) prior <- list()
  dist <- tolower(as.character(.cfg_get(prior, "dist", "uniform")))
  lo <- as.numeric(spec$min); hi <- as.numeric(spec$max)
  if (dist %in% c("normal", "lognormal") && !is.null(prior$sd)) return(as.numeric(prior$sd))
  (hi - lo) / sqrt(12.0)
}

#' Per-parameter identifiability (posterior vs prior width + collinearity).
#' Mirrors diagnostics.py:identifiability.
#' @export
identifiability <- function(result, behavioural_quantile = 0.1) {
  cfg <- result$cfg; space <- result$space; design <- result$design
  specs <- setNames(active_parameters(cfg), vapply(active_parameters(cfg), function(s) s$name, character(1)))
  names_ <- intersect(space$names, if (!is.null(design)) names(design) else character(0))
  if (is.null(design) || nrow(design) == 0 || length(names_) == 0) {
    return(data.frame(parameter = character(0), posterior_sd = numeric(0), prior_sd = numeric(0),
                      sd_ratio = numeric(0), max_abs_corr = numeric(0), identifiable = logical(0)))
  }
  d <- design
  if ("score" %in% names(d) && nrow(d) > 5) {
    k <- max(5L, as.integer(ceiling(behavioural_quantile * nrow(d))))
    d <- d[order(d$score), ][seq_len(k), ]
  }
  sub <- as.data.frame(lapply(d[names_], as.numeric))
  corr <- abs(suppressWarnings(cor(sub))); diag(corr) <- NA
  rows <- lapply(names_, function(n) {
    post_sd <- if (nrow(sub) > 1) sd(sub[[n]]) else NA_real_
    pri_sd <- if (!is.null(specs[[n]])) .prior_std(specs[[n]]) else NA_real_
    ratio <- if (!is.na(pri_sd) && pri_sd > 0) post_sd / pri_sd else NA_real_
    max_corr <- if (n %in% colnames(corr)) suppressWarnings(max(corr[, n], na.rm = TRUE)) else NA_real_
    if (is.infinite(max_corr)) max_corr <- NA_real_
    data.frame(parameter = n, posterior_sd = post_sd, prior_sd = pri_sd, sd_ratio = ratio,
               max_abs_corr = max_corr, identifiable = isTRUE(is.finite(ratio) && ratio < 0.6),
               stringsAsFactors = FALSE)
  })
  out <- do.call(rbind, rows); out[order(out$sd_ratio), ]
}

#' Per-variable structural-adequacy check on the best fit.
#' Mirrors diagnostics.py:structural_adequacy.
#' @export
structural_adequacy <- function(result, ef_floor = 0.0, nrmse_ceiling = 50.0) {
  per_var <- result$best$per_var %||% list()
  rows <- lapply(names(per_var), function(var) {
    m <- per_var[[var]]; ef <- m$EF %||% NA_real_; nrmse <- m$nRMSE_pct %||% NA_real_
    reasons <- character(0)
    if (is.finite(ef) && ef < ef_floor) reasons <- c(reasons, sprintf("EF=%.2f<%s", ef, ef_floor))
    if (is.finite(nrmse) && nrmse > nrmse_ceiling) reasons <- c(reasons, sprintf("nRMSE=%.0f%%>%s%%", nrmse, nrmse_ceiling))
    data.frame(variable = var, EF = ef, nRMSE_pct = nrmse, n = m$n %||% NA_real_,
               flag = length(reasons) > 0, reason = paste(reasons, collapse = "; "), stringsAsFactors = FALSE)
  })
  if (length(rows) == 0) return(data.frame())
  do.call(rbind, rows)
}

# ---- scaffold a new crop --------------------------------------------------

.PHENOLOGY_HINT <- c("CSDL", "PPSEN", "EM-FL", "FL-SD", "SD-PM", "FL-SH", "FL-LF",
                     "PL-EM", "PLEM", "P1", "P2", "P3", "P4", "P5", "P1V", "P1D",
                     "PHINT", "EM-V1", "PHTHRS")

.scaffold_role <- function(name) if (toupper(name) %in% .PHENOLOGY_HINT) "obligatory" else "candidate"

#' Clone analog genotype files and emit a starter parameter block.
#' Mirrors scaffold.py:scaffold_crop.
#' @export
scaffold_crop <- function(dssat_dir, analog_stem, new_stem, new_code, source_anchor,
                          new_anchor = NULL, out_dir = NULL, spread = 0.3, copy_spe = TRUE) {
  geno <- file.path(dssat_dir, "Genotype")
  if (is.null(out_dir)) out_dir <- resolve_template_dir(required = TRUE)
  dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
  exts <- c("CUL", "ECO", if (copy_spe) "SPE")
  files <- list()
  for (e in exts) {
    src <- file.path(geno, sprintf("%s.%s", analog_stem, e))
    if (file.exists(src)) { dst <- file.path(out_dir, sprintf("%s.%s", new_stem, e)); file.copy(src, dst, overwrite = TRUE); files[[e]] <- dst }
  }
  cul <- file.path(out_dir, sprintf("%s.CUL", new_stem))
  fmap <- cultivar_field_map(cul); starts <- read_cultivar_values(cul, source_anchor); bounds <- read_cul_calibration_bounds(cul)
  coeffs <- list()
  for (name in names(fmap)) {
    start <- starts[[name]]; if (is.null(start) || is.na(start)) next
    if (!is.null(bounds[[name]])) { lo <- bounds[[name]]$min; hi <- bounds[[name]]$max }
    else { lo <- start * (1 - spread); hi <- start * (1 + spread); if (lo > hi) { tmp <- lo; lo <- hi; hi <- tmp } }
    coeffs[[name]] <- list(min = round(lo, 4), max = round(hi, 4), start = round(start, 4), role = .scaffold_role(name))
  }
  list(files = files, out_dir = out_dir, parameters_yaml = .emit_parameters_yaml(coeffs),
       coefficients = coeffs, new_anchor = new_anchor %||% source_anchor)
}

.emit_parameters_yaml <- function(coeffs) {
  lines <- c("parameters:", "  genetic_cultivar:")
  for (name in names(coeffs)) {
    c <- coeffs[[name]]
    active <- if (c$role == "obligatory") "true" else "false"
    sd <- round((c$max - c$min) / 6.0, 4); if (sd == 0) sd <- 1.0
    lines <- c(lines, sprintf('    "%s": { active: %s, role: %s, min: %s, max: %s, start: %s, prior: {dist: normal, sd: %s} }',
                              name, active, c$role, c$min, c$max, c$start, sd))
  }
  paste0(paste(lines, collapse = "\n"), "\n")
}
