# Multi-variable, multi-experiment objective: align sim vs observed and score.
# R twin of python/cropmodelcalibration/objective.py.
#
# Two alignment paths (CONCEPT.md §8):
#   * scalars / phenology come from Evaluate.OUT (DSSAT pairs sim & measured).
#   * time-series are matched from PlantGro.OUT to FileT/CSV obs by (treatment,
#     date), averaging replicates.
#
# Scoring exposes a minimisation `score` and a maximisation `loglik`
# (sigma-weighted Gaussian) so optimisers/GLUE and the Bayesian engines share
# one residual table. Per-variable metrics: RMSE, nRMSE%, MBE, Willmott d, EF, R2.

#' @export
variable_maps <- function(cfg) {
  eng <- if (!is.null(cfg$engine)) cfg$engine else list()
  ts <- if (!is.null(eng$timeseries_outputs)) eng$timeseries_outputs else list()
  sc <- if (!is.null(eng$scalar_outputs)) eng$scalar_outputs else list()
  inv <- function(m) {
    if (length(m) == 0) return(list())
    setNames(as.list(names(m)), unlist(m, use.names = FALSE))
  }
  list(ts = ts, sc = sc, ts_inv = inv(ts), sc_inv = inv(sc))
}

.TARGETS_WITH_STAGES <- paste("objective.targets cannot be combined with method.staged: each stage names",
                              "the variables it is fitted to.")

# Every name an output can be configured by, as a vector name -> own name. NULL for
# platforms whose outputs are not listed in the configuration. Mirrors
# objective.py:_output_names.
.output_names <- function(cfg) {
  vm <- variable_maps(cfg); platform <- model_platform(cfg)
  known <- list()
  if (identical(platform, "apsim_ng")) {
    for (block in .apsim_report_blocks(cfg)) {
      variables <- block[["variables"]] %||% block[["columns"]]
      variables <- if (is.null(names(variables))) unlist(variables) else names(variables)
      for (variable in as.character(variables)) known[[variable]] <- variable
    }
  } else if (!identical(platform, "dssat")) return(NULL)
  for (inverse in list(vm$sc_inv, vm$ts_inv)) {
    for (model in names(inverse)) known[[model]] <- as.character(inverse[[model]])
  }
  for (own in c(names(vm$sc), names(vm$ts))) known[[own]] <- own
  unlist(known) %||% character(0)
}

#' Calibration objectives and their shares, as a named vector summing to 1.
#'
#' `objective.targets` is a mapping such as `{LAI: 0.5, biomass: 0.5}` or a list
#' (equal shares). A variable goes by its own or its model name in
#' `engine.timeseries_outputs` / `scalar_outputs`; APSIM report variables work too.
#' Empty when no targets are set: `objective.weighting` then decides. Mirrors
#' objective.py:objective_targets.
#' @export
objective_targets <- function(cfg) {
  objective <- .cfg_get(cfg, "objective", list())
  raw <- as.list(.cfg_get(objective, "targets", list()))
  if (!length(raw)) return(numeric(0))
  if (is.null(names(raw))) raw <- setNames(rep(list(1), length(raw)), vapply(raw, as.character, character(1)))
  if (length(.cfg_get(objective, "weights", list())))
    stop("objective.targets and objective.weights both set the balance between variables; keep one of them.")
  weighting <- tolower(as.character(.cfg_get(objective, "weighting", "unified")))
  if (!weighting %in% c("unified", "user"))
    stop("objective.targets sets the balance between variables, so it cannot be combined with ",
         "objective.weighting: ", weighting, ".")
  known <- .output_names(cfg)
  shares <- numeric(0)
  for (i in seq_along(raw)) {
    name <- names(raw)[i]; share <- raw[[i]]
    own <- if (is.null(known)) name else unname(known[name])
    if (is.na(own)) stop("objective.targets: '", name, "' is not a configured output. Available: ",
                         paste(sort(names(known)), collapse = ", "), ".")
    if (own %in% names(shares)) stop("objective.targets names '", own, "' more than once.")
    if (!is.numeric(share) || length(share) != 1L || !is.finite(share) || share <= 0)
      stop("objective.targets.", name, " must be a number above 0 (got ", format(share), ").")
    shares[own] <- as.numeric(share)
  }
  shares / sum(shares)
}

# Shares of the targets that have observations, rescaled to sum to 1.
.present_shares <- function(resid, shares) {
  observed <- as.character(resid$user_var)[!is.na(resid$weight) & resid$weight > 0]
  present <- shares[names(shares) %in% observed]
  present / sum(present)
}

# Keep the target variables and give each its share of the total row weight. Without
# this, a variable observed on many days would outweigh one observed rarely. Mirrors
# objective.py:_apply_targets.
.apply_targets <- function(resid, cfg) {
  shares <- objective_targets(cfg)
  if (!length(shares) || nrow(resid) == 0) return(resid)
  resid <- resid[as.character(resid$user_var) %in% names(shares), , drop = FALSE]
  rownames(resid) <- NULL
  if (nrow(resid) == 0) return(resid)
  variable <- as.character(resid$user_var)
  weight <- ifelse(!is.na(resid$weight) & resid$weight > 0, resid$weight, 0)
  own_total <- stats::ave(weight, variable, FUN = sum)
  share <- unname(.present_shares(resid, shares)[variable]); share[is.na(share)] <- 0
  resid$weight <- weight * share * sum(weight) / ifelse(own_total > 0, own_total, 1)
  resid
}

# Whether `score` is linear in the error (RMSE) and not a mean or sum of squares.
.score_is_rmse <- function(cfg) {
  objective <- .cfg_get(cfg, "objective", list())
  weighting <- tolower(as.character(.cfg_get(objective, "weighting", "unified")))
  if (weighting == "sigma") return(FALSE)
  default <- if (length(.cfg_get(objective, "targets", list())) || weighting == "user") "rmse" else "mse"
  tolower(as.character(.cfg_get(objective, "score_metric", default))) %in%
    c("rmse", "root_mean_square", "root_mean_squared_error")
}

.PHENOLOGY_DATE_TO_DAP <- c(
  EDAT = "EDAP", EDATE = "EDAP", ADAT = "ADAP", MDAT = "MDAP",
  HDAT = "HDAP", R8 = "R8AP"
)
.PHENOLOGY_DAP_OUTPUTS <- c("EDAP", "ADAP", "MDAP", "HDAP", "R8AP")

#' DSSAT variables present in observations but NOT scorable.
#' Mirrors objective.py:unmatched_variables.
#' @export
unmatched_variables <- function(obs_table, cfg) {
  if (is.null(obs_table) || nrow(obs_table) == 0 || !"variable" %in% names(obs_table)) {
    return(character(0))
  }
  present <- unique(as.character(obs_table$variable[!is.na(obs_table$variable)]))
  if (!identical(model_platform(cfg), "dssat")) {
    available <- .output_names(cfg)
    return(if (is.null(available)) character(0) else sort(setdiff(present, names(available))))
  }
  vm <- variable_maps(cfg)
  known <- unique(c(unlist(vm$ts, use.names = FALSE), unlist(vm$sc, use.names = FALSE)))
  if ("kind" %in% names(obs_table)) {   # end-of-season rows may carry the variable's own name
    seasonal <- obs_table$variable[obs_table$kind %in% c("scalar", "phenology")]
    known <- c(known, intersect(names(vm$sc), as.character(seasonal)))
  }
  mapped <- present[present %in% names(.PHENOLOGY_DATE_TO_DAP) &
                      unname(.PHENOLOGY_DATE_TO_DAP[present]) %in% known]
  sort(setdiff(present, c(known, mapped)))
}

#' RMSE / nRMSE% / MBE / Willmott d / modelling efficiency EF / R2 + n.
#' Mirrors objective.py:metrics exactly.
#' @export
metrics <- function(obs, sim) {
  obs <- as.numeric(obs); sim <- as.numeric(sim)
  ok <- is.finite(obs) & is.finite(sim)
  o <- obs[ok]; s <- sim[ok]
  n <- length(o)
  base <- list(n = n, RMSE = NA_real_, nRMSE_pct = NA_real_, MBE = NA_real_,
               d = NA_real_, EF = NA_real_, R2 = NA_real_)
  if (n == 0) return(base)
  rmse <- sqrt(mean((s - o)^2))
  ob <- mean(o)
  base$RMSE <- rmse
  base$nRMSE_pct <- if (ob != 0) 100 * rmse / ob else NA_real_
  base$MBE <- mean(s - o)
  d_den <- sum((abs(s - ob) + abs(o - ob))^2)
  base$d <- if (d_den > 0) 1 - sum((s - o)^2) / d_den else NA_real_
  o_var <- sum((o - ob)^2)
  base$EF <- if (o_var > 0) 1 - sum((o - s)^2) / o_var else NA_real_
  if (n > 1 && sd(o) > 0 && sd(s) > 0) base$R2 <- cor(o, s)^2
  base
}

# Smallest allowed observation error: objective.error_model.<variable>.min.
.obj_error_floor <- function(user_var, cfg) {
  floor <- cfg$objective$error_model[[user_var]][["min"]]
  if (is.null(floor)) 0 else as.numeric(floor)
}

# A percentage of a zero observation is no error at all, so that row decides the
# score. Warns once per session and variable. Mirrors _warn_vanishing_sigma.
.sigma_warned <- new.env(parent = emptyenv())
.warn_vanishing_sigma <- function(resid) {
  names <- sort(unique(as.character(resid$user_var[which(resid$obs == 0 & resid$sigma <= 1e-6)])))
  names <- names[!vapply(names, exists, logical(1), envir = .sigma_warned, inherits = FALSE)]
  if (!length(names)) return(invisible())
  for (name in names) assign(name, TRUE, envir = .sigma_warned)
  warning("Zero observations of ", paste(names, collapse = ", "), " have practically no error and will ",
          "dominate the score. Set objective.error_model.<variable>.min (in the variable's own unit), or ",
          "list the variable in objective.ignore_zero_observations.", call. = FALSE)
}

.obj_sigma <- function(user_var, obs_value, cfg) {
  em <- if (!is.null(cfg$objective$error_model)) cfg$objective$error_model else list()
  spec <- em[[user_var]]
  if (is.null(spec)) {
    sigma <- max(abs(0.10 * obs_value), 1e-6)   # default: 10% relative
  } else {
    type <- if (!is.null(spec$type)) as.character(spec$type) else "relative"
    value <- if (is.null(spec$value) && type == "relative") 0.10 else as.numeric(spec$value)
    sigma <- if (type == "relative") max(abs(value * obs_value), 1e-6) else value
    sigma <- max(sigma, .obj_error_floor(user_var, cfg))
  }
  disc_cfg <- if (!is.null(cfg$objective$model_discrepancy)) cfg$objective$model_discrepancy else list()
  disc <- as.numeric(.cfg_get(disc_cfg, "default", .cfg_get(disc_cfg, "value", 0.0)))
  variables <- .cfg_get(disc_cfg, "variables", list())
  relative <- .cfg_get(disc_cfg, "relative", list())
  if (!is.null(variables[[user_var]])) disc <- as.numeric(variables[[user_var]])
  if (!is.null(relative[[user_var]])) disc <- max(disc, abs(as.numeric(relative[[user_var]]) * obs_value))
  if (is.finite(disc) && disc > 0) sigma <- sqrt(sigma^2 + disc^2)
  max(as.numeric(sigma), 1e-12)
}

.standardized_loss <- function(z, cfg) {
  lcfg <- .cfg_get(.cfg_get(cfg, "objective", list()), "likelihood", list(type = "gaussian"))
  if (is.character(lcfg)) {
    kind <- tolower(lcfg)
    lcfg <- list()
  } else {
    kind <- tolower(as.character(.cfg_get(lcfg, "type", "gaussian")))
  }
  z <- as.numeric(z)
  if (kind %in% c("student_t", "student-t", "t")) {
    nu <- max(as.numeric(.cfg_get(lcfg, "df", .cfg_get(lcfg, "nu", 4.0))), 1.01)
    return((nu + 1.0) * log1p((z^2) / nu))
  }
  if (kind == "huber") {
    delta <- max(as.numeric(.cfg_get(lcfg, "delta", 1.5)), 1e-9)
    az <- abs(z)
    return(ifelse(az <= delta, z^2, 2.0 * delta * az - delta^2))
  }
  z^2
}

# Loss of every residual row under the configured likelihood; rows without a
# simulated value get at least the standardized penalty. Shared by score() and the
# SMC filter. Mirrors objective.py:pointwise_loss.
.pointwise_loss <- function(resid, cfg) {
  loss <- .standardized_loss(resid$resid / resid$sigma, cfg)
  missing <- if ("missing_simulation" %in% names(resid)) resid$missing_simulation %in% TRUE else rep(FALSE, nrow(resid))
  if (any(missing)) {
    penalty <- as.numeric(.cfg_get(.cfg_get(cfg, "objective", list()), "missing_simulation_standardized_penalty", 1000))
    loss[missing] <- pmax(loss[missing], penalty^2)
  }
  loss
}

.group_loss <- function(group, cfg) {
  loss <- as.numeric(group$`_loss`)
  weights <- if ("weight" %in% names(group)) as.numeric(group$weight) else rep(1.0, length(loss))
  valid <- is.finite(loss) & is.finite(weights) & weights > 0
  mean_loss <- if (any(valid)) weighted.mean(loss[valid], weights[valid]) else mean(loss)
  metric <- tolower(as.character(.cfg_get(.cfg_get(cfg, "objective", list()),
                                           "score_metric", "mse")))
  if (metric %in% c("rmse", "root_mean_square", "root_mean_squared_error")) {
    return(sqrt(max(mean_loss, 0.0)))
  }
  mean_loss
}

.drop_configured_zero_observations <- function(resid, cfg) {
  ocfg <- .cfg_get(cfg, "objective", list())
  raw <- .cfg_get(ocfg, "ignore_zero_observations",
                  .cfg_get(ocfg, "drop_zero_observations", list()))
  if (is.null(raw) || length(raw) == 0) return(resid)
  drop_all <- isTRUE(raw)
  atol <- 1e-12
  variables <- character(0)
  if (is.list(raw) && !is.null(names(raw))) {
    atol <- as.numeric(.cfg_get(raw, "atol", .cfg_get(raw, "tolerance", atol)))
    variables <- as.character(unlist(.cfg_get(raw, "variables",
                                               .cfg_get(raw, "user_vars",
                                                        .cfg_get(raw, "dssat_vars", list())))))
  } else if (!is.logical(raw)) {
    variables <- as.character(unlist(raw))
  }
  zero <- is.finite(resid$obs) & abs(as.numeric(resid$obs)) <= atol
  keep <- if (drop_all) {
    !zero
  } else {
    variable_match <- as.character(resid$user_var) %in% variables |
      as.character(resid$dssat) %in% variables
    !(zero & variable_match)
  }
  resid[keep, , drop = FALSE]
}

.planting_date_from_plantgro <- function(pg, treatment) {
  if (is.null(pg) || nrow(pg) == 0 || !all(c("date", "DAP", "treatment") %in% names(pg))) {
    return(as.Date(NA))
  }
  trt <- suppressWarnings(as.integer(pg$treatment))
  sub <- pg[!is.na(trt) & trt == as.integer(treatment), , drop = FALSE]
  if (nrow(sub) == 0) return(as.Date(NA))
  dates <- suppressWarnings(as.Date(sub$date))
  dap <- suppressWarnings(as.numeric(sub$DAP))
  ok <- !is.na(dates) & is.finite(dap)
  if (!any(ok)) return(as.Date(NA))
  (dates[ok] - dap[ok])[1]
}

.scalar_observation_mapping <- function(obs_var, sc_map, sc_inv) {
  obs_var <- as.character(obs_var)
  if (!is.null(sc_map[[obs_var]])) {
    return(list(user_var = obs_var, dssat_var = as.character(sc_map[[obs_var]])))
  }
  mapped <- unname(.PHENOLOGY_DATE_TO_DAP[obs_var])
  if (length(mapped) && !is.na(mapped) && !is.null(sc_inv[[mapped]])) {
    return(list(user_var = as.character(sc_inv[[mapped]]), dssat_var = mapped))
  }
  if (!is.null(sc_inv[[obs_var]])) {
    return(list(user_var = as.character(sc_inv[[obs_var]]), dssat_var = obs_var))
  }
  list(user_var = obs_var, dssat_var = obs_var)
}

.observed_scalar_value <- function(row, dssat_var, pg) {
  if (as.character(row$kind) == "phenology" && dssat_var %in% .PHENOLOGY_DAP_OUTPUTS) {
    date <- suppressWarnings(as.Date(row$date))
    planted <- .planting_date_from_plantgro(pg, as.integer(row$treatment))
    if (!is.na(date) && !is.na(planted)) return(as.numeric(date - planted))
  }
  as.numeric(row$value)
}

# Missing is the safe default after the last simulated date: carrying the final model
# state forward can bias late observations toward agreement. Mirrors objective.py.
.timeseries_sim_value <- function(pg, treatment, date, col, after_simulation_policy = "missing") {
  if (is.null(pg) || nrow(pg) == 0 || !all(c("treatment", "date", col) %in% names(pg))) {
    return(NA_real_)
  }
  trt <- suppressWarnings(as.integer(pg$treatment))
  sub <- pg[!is.na(trt) & trt == as.integer(treatment), , drop = FALSE]
  if (nrow(sub) == 0) return(NA_real_)
  dates <- suppressWarnings(as.Date(sub$date))
  target <- suppressWarnings(as.Date(date))
  exact <- which(!is.na(dates) & dates == target)
  if (length(exact)) return(suppressWarnings(as.numeric(sub[[col]][exact[1]])))
  valid_dates <- which(!is.na(dates))
  if (identical(after_simulation_policy, "carry_forward") &&
      length(valid_dates) && !is.na(target) && target > max(dates[valid_dates])) {
    last <- valid_dates[which.max(dates[valid_dates])]
    return(suppressWarnings(as.numeric(sub[[col]][last])))
  }
  NA_real_
}

# Offset added to an observation whose simulated value is missing.
.missing_penalty <- function(cfg)
  as.numeric(.cfg_get(.cfg_get(cfg, "objective", list()), "missing_simulation_penalty", 1000.0))

.DEFAULT_AUTOCORR_DAYS <- 14.0  # VERIFY: study-specific decorrelation time

#' Parse objective.obs_autocorr: TRUE, list(rho=...) or list(correlation_days=...).
#' Mirrors objective.py:_autocorr_settings.
.autocorr_settings <- function(cfg) {
  raw <- .cfg_get(.cfg_get(cfg, "objective", list()), "obs_autocorr", FALSE)
  if (isTRUE(raw)) {
    warning("objective.obs_autocorr: true uses a placeholder decorrelation time of ",
            .DEFAULT_AUTOCORR_DAYS, " days. Set obs_autocorr: {correlation_days: N} from your own data.",
            call. = FALSE)
    return(list(correlation_days = .DEFAULT_AUTOCORR_DAYS))
  }
  if (is.null(raw) || isFALSE(raw) || length(raw) == 0) return(NULL)
  if (!is.list(raw)) stop("objective.obs_autocorr must be TRUE/FALSE or a mapping", call. = FALSE)
  if (isFALSE(raw$enabled)) return(NULL)
  if (!is.null(raw$rho)) {
    rho <- as.numeric(raw$rho)
    if (!is.finite(rho) || rho < 0 || rho >= 1)
      stop("objective.obs_autocorr.rho must be in [0, 1)", call. = FALSE)
    return(list(rho = rho))
  }
  days <- as.numeric(if (!is.null(raw$correlation_days)) raw$correlation_days else .DEFAULT_AUTOCORR_DAYS)
  if (!is.finite(days) || days <= 0)
    stop("objective.obs_autocorr.correlation_days must be positive", call. = FALSE)
  list(correlation_days = days)
}

.series_rho <- function(dates, settings) {
  if (!is.null(settings$rho)) return(as.numeric(settings$rho))
  d <- sort(as.numeric(as.Date(dates[!is.na(dates)])))
  gaps <- diff(d)
  gaps <- gaps[gaps > 0]
  if (!length(gaps)) return(0.0)
  exp(-stats::median(gaps) / settings$correlation_days)
}

#' Down-weight dense time-series for serial correlation (obs_autocorr).
#' Mirrors objective.py:_downweight_autocorr. rho depends only on observation
#' dates and configuration, never on a candidate's residuals or the observed
#' trajectory, so every candidate is scored with the same weights.
.downweight_autocorr <- function(df, cfg = list(objective = list(obs_autocorr = TRUE))) {
  settings <- .autocorr_settings(cfg)
  if (is.null(settings)) return(df)
  ts <- df[df$kind == "timeseries", , drop = FALSE]
  if (nrow(ts) == 0) return(df)
  key <- paste(ts$exp_id, ts$user_var, ts$treatment, sep = "\r")
  for (k in unique(key)) {
    idx <- which(key == k)
    g <- ts[idx, , drop = FALSE]
    if (nrow(g) < 3) next
    rho <- min(max(.series_rho(g$date, settings), 0.0), 0.99)
    factor <- (1.0 - rho) / (1.0 + rho)
    rows <- rownames(g)
    df[rows, "weight"] <- df[rows, "weight"] * factor
  }
  df
}

#' Goodness-of-fit metrics on real simulations only; rows with a missing
#' simulation carry a synthetic penalty value and are counted in n_missing.
#' Mirrors objective.py:_metrics_by.
.metrics_real <- function(g) {
  missing <- if ("missing_simulation" %in% names(g)) as.logical(g$missing_simulation) else rep(FALSE, nrow(g))
  missing[is.na(missing)] <- FALSE
  m <- metrics(g$obs[!missing], g$sim[!missing])
  m$n_missing <- sum(missing)
  m
}

#' Assemble the residual table (one row per matched observation).
#' Mirrors objective.py:build_residuals. `results` is a named list of
#' per-experiment result objects each carrying `$evaluate` and `$plantgro`
#' data.frames.
#' @export
build_residuals <- function(results, obs_table, cfg) {
  .apply_targets(.matched_residuals(results, obs_table, cfg), cfg)
}

.matched_residuals <- function(results, obs_table, cfg) {
  if (.has_simulated(results)) return(.adapter_residuals(results, obs_table, cfg))
  adapter <- .model_adapter(cfg)
  if (!is.null(adapter)) return(adapter$residuals(results, obs_table, cfg))
  vm <- variable_maps(cfg)
  ts_inv <- vm$ts_inv; sc_inv <- vm$sc_inv; sc_map <- vm$sc
  rows <- list()
  add <- function(r) rows[[length(rows) + 1L]] <<- r
  pheno <- .PHENOLOGY_DAP_OUTPUTS
  # One vote per target: the key leaves out `kind`, which readers may label
  # differently for the same measurement (HDAT, R8).
  scalar_key <- function(exp, treatment, user_var) paste(exp, as.integer(treatment), user_var, sep = "\r")
  seen_scalar <- character(0)
  # Targets in the central table take precedence over Evaluate.OUT, so corrected or
  # fused observations are not silently replaced by FileA measurements.
  configured_scalar <- character(0)
  if (!is.null(obs_table) && nrow(obs_table) > 0) {
    central <- obs_table[obs_table$kind %in% c("scalar", "phenology"), , drop = FALSE]
    for (j in seq_len(nrow(central))) {
      mapping <- .scalar_observation_mapping(central$variable[j], sc_map, sc_inv)
      if (!is.null(sc_inv[[mapping$dssat_var]]))
        configured_scalar <- c(configured_scalar, scalar_key(central$exp_id[j], central$treatment[j], mapping$user_var))
    }
  }
  # A table handed over in the config (in-season recalibration, nowcast) is the
  # complete set of known observations. Evaluate.OUT still carries the
  # end-of-season FileA values, which would leak the future into the fit.
  table_is_complete <- is.data.frame(.cfg_get(cfg, "source", list())[["table"]])

  # scalars / phenology from Evaluate.OUT
  for (exp in names(results)) {
    ev <- results[[exp]]$evaluate
    if (is.null(ev) || nrow(ev) == 0) next
    for (i in seq_len(nrow(ev))) {
      r <- ev[i, ]
      base_var <- r$variable
      if (!base_var %in% names(sc_inv)) next
      key <- scalar_key(exp, r$treatment, sc_inv[[base_var]])
      if (table_is_complete || key %in% configured_scalar) next
      sim <- r$sim; meas <- r$meas
      if (is.na(sim) || is.na(meas)) {
        if (!is.na(meas) && is.na(sim)) {
          penalty_sim <- meas + .missing_penalty(cfg)
          kind <- if (base_var %in% pheno) "phenology" else "scalar"
          add(data.frame(exp_id = exp, treatment = as.integer(r$treatment),
                         user_var = sc_inv[[base_var]], dssat = base_var, kind = kind,
                         date = as.Date(NA), obs = as.numeric(meas),
                         sim = as.numeric(penalty_sim), missing_simulation = TRUE,
                         stringsAsFactors = FALSE))
          seen_scalar <- c(seen_scalar, key)
        }
        next
      }
      kind <- if (base_var %in% pheno) "phenology" else "scalar"
      add(data.frame(exp_id = exp, treatment = as.integer(r$treatment),
                     user_var = sc_inv[[base_var]], dssat = base_var, kind = kind,
                     date = as.Date(NA), obs = as.numeric(meas), sim = as.numeric(sim),
                     missing_simulation = FALSE, stringsAsFactors = FALSE))
      seen_scalar <- c(seen_scalar, key)
    }
  }

  # CSV / fused scalar observations matched to Evaluate.OUT simulated values.
  if (!is.null(obs_table) && nrow(obs_table) > 0) {
    scalar_obs <- obs_table[obs_table$kind %in% c("scalar", "phenology"), , drop = FALSE]
    for (exp in names(results)) {
      ev <- results[[exp]]$evaluate
      if (is.null(ev)) ev <- data.frame()
      o <- scalar_obs[scalar_obs$exp_id == exp, , drop = FALSE]
      if (nrow(o) == 0) next
      pg <- results[[exp]]$plantgro
      computed <- lapply(seq_len(nrow(o)), function(j) {
        rr <- o[j, , drop = FALSE]
        mapping <- .scalar_observation_mapping(rr$variable, sc_map, sc_inv)
        data.frame(
          treatment = as.integer(rr$treatment),
          variable = mapping$user_var,
          dssat = mapping$dssat_var,
          kind = as.character(rr$kind),
          value = .observed_scalar_value(rr, mapping$dssat_var, pg),
          stringsAsFactors = FALSE
        )
      })
      computed <- do.call(rbind, computed)
      computed <- computed[is.finite(computed$value), , drop = FALSE]
      if (nrow(computed) == 0) next
      agg <- aggregate(value ~ treatment + variable + dssat, data = computed, FUN = mean)
      agg$kind <- computed$kind[match(paste(agg$treatment, agg$variable, agg$dssat),
                                      paste(computed$treatment, computed$variable, computed$dssat))]
      for (i in seq_len(nrow(agg))) {
        r <- agg[i, ]
        user_var <- as.character(r$variable)
        dssat_var <- as.character(r$dssat)
        obs_value <- as.numeric(r$value)
        if (is.na(obs_value) || is.null(sc_inv[[dssat_var]])) next
        key <- scalar_key(exp, r$treatment, user_var)
        if (key %in% seen_scalar) next
        sub <- if (nrow(ev) && all(c("treatment", "variable", "sim") %in% names(ev))) {
          ev[ev$treatment == r$treatment & ev$variable == dssat_var, , drop = FALSE]
        } else data.frame()
        missing_simulation <- nrow(sub) == 0 || is.na(sub$sim[1])
        sim_value <- if (missing_simulation) obs_value + .missing_penalty(cfg) else as.numeric(sub$sim[1])
        add(data.frame(exp_id = exp, treatment = as.integer(r$treatment),
                       user_var = user_var, dssat = dssat_var, kind = r$kind,
                       date = as.Date(NA), obs = obs_value, sim = sim_value,
                       missing_simulation = missing_simulation, stringsAsFactors = FALSE))
        seen_scalar <- c(seen_scalar, key)
      }
    }
  }

  # time-series from PlantGro matched to FileT/CSV obs
  if (!is.null(obs_table) && nrow(obs_table) > 0) {
    ts_obs <- obs_table[obs_table$kind == "timeseries", , drop = FALSE]
    late_series_policy <- tolower(as.character(.cfg_get(
      .cfg_get(cfg, "objective", list()), "timeseries_after_simulation_policy", "missing")))
    for (exp in names(results)) {
      pg <- results[[exp]]$plantgro
      o <- ts_obs[ts_obs$exp_id == exp, , drop = FALSE]
      if (nrow(o) == 0) next
      agg <- aggregate(value ~ treatment + date + variable, data = o, FUN = mean)
      for (i in seq_len(nrow(agg))) {
        r <- agg[i, ]
        col <- r$variable
        # PlantGro may contain many columns that are intentionally outside this
        # calibration. Only variables explicitly mapped by the active config are
        # scorable, matching the Python objective contract.
        if (!col %in% names(ts_inv)) next
        simv <- if (!is.null(pg) && nrow(pg) && col %in% names(pg)) {
          .timeseries_sim_value(pg, r$treatment, r$date, col,
                                after_simulation_policy = late_series_policy)
        } else NA_real_
        missing_simulation <- is.na(simv)
        if (missing_simulation) simv <- as.numeric(r$value) + .missing_penalty(cfg)
        uv <- ts_inv[[col]]
        add(data.frame(exp_id = exp, treatment = as.integer(r$treatment),
                       user_var = uv, dssat = col, kind = "timeseries",
                       date = r$date, obs = as.numeric(r$value), sim = as.numeric(simv),
                       missing_simulation = missing_simulation, stringsAsFactors = FALSE))
      }
    }
  }

  if (length(rows) == 0) return(data.frame())
  df <- do.call(rbind, rows)
  rownames(df) <- seq_len(nrow(df))
  df <- .drop_configured_zero_observations(df, cfg)
  if (nrow(df) == 0) return(df)

  wts <- if (!is.null(cfg$objective$weights)) cfg$objective$weights else list()
  configured_weight <- function(v) {
    if (!is.null(wts[[v]])) as.numeric(wts[[v]]) else 1.0
  }
  lookup_key <- function(exp_id, treatment, variable, date) {
    date_part <- if (length(date) && !is.na(date)) as.character(as.Date(date)) else ""
    paste(as.character(exp_id), as.integer(treatment), as.character(variable),
          date_part, sep = "\r")
  }
  # Observation adapters may provide row-level sigma/quality weights. As in
  # Python, those values override objective defaults; missing values fall back
  # to the configured error model and per-variable weight.
  if (!is.null(obs_table) && nrow(obs_table) > 0 && "sigma" %in% names(obs_table)) {
    lookup <- new.env(hash = TRUE, parent = emptyenv())
    for (i in seq_len(nrow(obs_table))) {
      r <- obs_table[i, , drop = FALSE]
      obs_var <- as.character(r$variable)
      wt <- if ("weight" %in% names(r)) suppressWarnings(as.numeric(r$weight)) else NA_real_
      key_date <- r$date
      if (as.character(r$kind) %in% c("scalar", "phenology")) {
        obs_var <- .scalar_observation_mapping(obs_var, sc_map, sc_inv)$dssat_var
        # 1.0 is what the readers fill in, not a choice made for this event.
        if (!is.na(r$date) && isTRUE(wt == 1.0)) wt <- NA_real_
        # Residual rows of end-of-season targets are undated, also for dated events.
        key_date <- as.Date(NA)
      }
      key <- lookup_key(r$exp_id, r$treatment, obs_var, key_date)
      old <- if (exists(key, envir = lookup, inherits = FALSE)) get(key, envir = lookup) else NULL
      assign(key, list(sigma = c(old$sigma, suppressWarnings(as.numeric(r$sigma))),
                       weight = c(old$weight, wt)), envir = lookup)
    }
    # Replicates were averaged above, so their errors combine as the error of a mean.
    for (key in ls(lookup, all.names = TRUE)) {
      v <- get(key, envir = lookup); finite <- v$weight[is.finite(v$weight)]
      assign(key, list(
        sigma = if (all(is.finite(v$sigma))) sqrt(sum(v$sigma^2)) / length(v$sigma) else NA_real_,
        weight = if (length(finite)) mean(finite) else NA_real_), envir = lookup)
    }
    params <- lapply(seq_len(nrow(df)), function(i) {
      r <- df[i, , drop = FALSE]
      key <- lookup_key(r$exp_id, r$treatment, r$dssat, r$date)
      val <- if (exists(key, envir = lookup, inherits = FALSE)) get(key, envir = lookup) else NULL
      sigma <- if (!is.null(val) && length(val$sigma) && !is.na(val$sigma)) {
        max(val$sigma, .obj_error_floor(as.character(r$user_var), cfg))
      } else .obj_sigma(r$user_var, r$obs, cfg)
      weight <- if (!is.null(val) && length(val$weight) && !is.na(val$weight)) {
        val$weight
      } else configured_weight(as.character(r$user_var))
      c(sigma = as.numeric(sigma), weight = as.numeric(weight))
    })
    params <- do.call(rbind, params)
    df$sigma <- params[, "sigma"]
    df$weight <- params[, "weight"]
  } else {
    df$sigma <- mapply(function(uv, ov) .obj_sigma(uv, ov, cfg), df$user_var, df$obs)
    df$weight <- vapply(df$user_var, configured_weight, numeric(1))
  }

  df$resid <- df$sim - df$obs
  if (!is.null(.autocorr_settings(cfg))) df <- .downweight_autocorr(df, cfg)
  df
}

#' Score a set of per-experiment spawn results against observations.
#' Returns a list with `score` (minimise), `loglik` (maximise), `residuals`,
#' `per_var`, `per_exp_var`. Mirrors objective.py:score.
#' @export
score <- function(results, obs_table, cfg) {
  resid <- build_residuals(results, obs_table, cfg)
  if (nrow(resid) == 0) {
    return(structure(list(score = Inf, loglik = -Inf, residuals = resid,
                          per_var = list(), per_exp_var = data.frame()),
                     class = "objective_result"))
  }
  .warn_vanishing_sigma(resid)
  weighting <- if (!is.null(cfg$objective$weighting)) cfg$objective$weighting else "unified"
  wts <- if (!is.null(cfg$objective$weights)) cfg$objective$weights else list()
  w <- function(uv) if (!is.null(wts[[uv]])) as.numeric(wts[[uv]]) else 1.0

  resid$`_loss` <- .pointwise_loss(resid, cfg)
  failed <- any(vapply(results, function(r) identical(r$status, "error"), logical(1)))
  missing <- if ("missing_simulation" %in% names(resid)) resid$missing_simulation else rep(FALSE, nrow(resid))
  policy <- tolower(as.character(.cfg_get(.cfg_get(cfg, "objective", list()),
                                          "missing_simulation_policy", "penalize")))
  if (failed || (any(missing) && identical(policy, "reject"))) {
    return(structure(list(score = Inf, loglik = -Inf, residuals = resid,
                         per_var = lapply(split(resid, resid$user_var), .metrics_real),
                         per_exp_var = data.frame()), class = "objective_result"))
  }
  loglik <- -0.5 * sum(resid$`_loss` * resid$weight)

  by_var <- split(resid, resid$user_var)
  targets <- objective_targets(cfg)
  if (length(targets)) {
    # Share x normalised RMSE, summed; score_metric: mse uses squared errors.
    if (is.null(cfg$objective$score_metric)) cfg$objective$score_metric <- "rmse"
    shares <- .present_shares(resid, targets)
    sc <- if (length(shares)) sum(vapply(names(shares), function(uv)
      shares[[uv]] * .group_loss(by_var[[uv]], cfg), numeric(1))) else Inf
  } else if (weighting == "sigma") {
    sc <- sum(resid$`_loss` * resid$weight)
  } else if (weighting == "user") {
    # Normalised RMSE x weights; an explicit score_metric still wins. Mirrors objective.py.
    if (is.null(cfg$objective$score_metric)) cfg$objective$score_metric <- "rmse"
    sc <- 0.0
    for (uv in names(by_var)) {
      g <- by_var[[uv]]
      sc <- sc + w(uv) * .group_loss(g, cfg)
    }
  } else if (weighting == "count_scale") {
    per <- vapply(names(by_var), function(uv) {
      g <- by_var[[uv]]; w(uv) * .group_loss(g, cfg)
    }, numeric(1))
    sc <- if (length(per)) mean(per) else Inf
  } else if (weighting == "site_variable") {
    by_exp_var <- split(resid, list(resid$exp_id, resid$user_var), drop = TRUE)
    per <- vapply(by_exp_var, function(g) {
      w(as.character(g$user_var[1])) * .group_loss(g, cfg)
    }, numeric(1))
    sc <- if (length(per)) mean(per) else Inf
  } else {  # "unified" (default) and "agmip_wls"
    sc <- 0.0
    for (uv in names(by_var)) {
      g <- by_var[[uv]]
      sc <- sc + w(uv) * .group_loss(g, cfg)
    }
  }

  # max_bias_penalty shapes the optimiser score only; it is deliberately not
  # added to loglik, so Bayesian engines ignore it (mirrors objective.py).
  penalty_cfg <- .cfg_get(.cfg_get(cfg, "objective", list()),
                          "max_bias_penalty", list())
  if (length(penalty_cfg)) {
    variable <- as.character(.cfg_get(penalty_cfg, "variable", "anthesis"))
    lambda <- as.numeric(.cfg_get(penalty_cfg, "lambda",
                                  .cfg_get(penalty_cfg, "weight", 0.0)))
    g <- resid[as.character(resid$user_var) == variable, , drop = FALSE]
    if (is.finite(lambda) && lambda > 0 && nrow(g)) {
      max_abs <- max(abs(as.numeric(g$resid)), na.rm = TRUE)
      tolerance <- as.numeric(.cfg_get(penalty_cfg, "tolerance",
                                       .cfg_get(penalty_cfg, "target", 0.0)))
      sigma <- max(as.numeric(.cfg_get(penalty_cfg, "sigma", 1.0)), 1e-12)
      power <- as.numeric(.cfg_get(penalty_cfg, "power", 2.0))
      excess <- max(0.0, max_abs - tolerance)
      sc <- sc + lambda * (excess / sigma)^power
    }
  }

  per_var <- lapply(by_var, .metrics_real)
  pev_rows <- list()
  by_ev <- split(resid, list(resid$exp_id, resid$user_var), drop = TRUE)
  for (nm in names(by_ev)) {
    g <- by_ev[[nm]]
    m <- .metrics_real(g)
    pev_rows[[length(pev_rows) + 1L]] <- cbind(
      data.frame(exp_id = g$exp_id[1], user_var = g$user_var[1], stringsAsFactors = FALSE),
      as.data.frame(m)
    )
  }
  pev <- if (length(pev_rows)) do.call(rbind, pev_rows) else data.frame()

  structure(list(score = as.numeric(sc), loglik = as.numeric(loglik),
                 residuals = resid, per_var = per_var, per_exp_var = pev),
            class = "objective_result")
}

# Stable adapter helper for the shared observation error model.
adapter_sigma <- function(variable, value, cfg) .obj_sigma(variable, value, cfg)
