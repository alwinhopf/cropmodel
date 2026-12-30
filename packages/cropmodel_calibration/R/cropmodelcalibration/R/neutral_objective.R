# TRUE when a result carries a table of another model's simulations. spawn_result()
# gives DSSAT results an empty one, so its presence says nothing. Mirrors
# neutral_objective.py:_has_simulated.
.has_simulated <- function(results) {
  any(vapply(results, function(x) is.data.frame(x$simulated) && nrow(x$simulated) > 0, logical(1)))
}

.adapter_mapping <- function(variable, kind, cfg) {
  eng <- .cfg_get(cfg, "engine", list())
  mapping <- if (identical(kind, "timeseries")) {
    .cfg_get(eng, "timeseries_outputs", list())
  } else {
    .cfg_get(eng, "scalar_outputs", list())
  }
  mapping <- mapping %||% list()
  inv <- if (length(mapping) > 0) setNames(as.list(names(mapping)), unlist(mapping, use.names = FALSE)) else list()
  name <- as.character(variable)
  if (!is.null(mapping[[name]])) {
    return(list(user_var = name, simulated_var = as.character(mapping[[name]])))
  }
  if (!is.null(inv[[name]])) {
    return(list(user_var = as.character(inv[[name]]), simulated_var = name))
  }
  list(user_var = name, simulated_var = name)
}

.adapter_residuals <- function(results, obs_table, cfg) {
  empty_df <- data.frame(
    exp_id = character(), treatment = integer(), user_var = character(),
    dssat = character(), kind = character(), date = as.Date(character()),
    obs = numeric(), sim = numeric(), missing_simulation = logical(),
    sigma = numeric(), weight = numeric(), resid = numeric(),
    stringsAsFactors = FALSE
  )
  if (is.null(obs_table)) return(empty_df)
  if (inherits(obs_table, "observations")) obs_table <- obs_table$table
  if (!is.data.frame(obs_table) || nrow(obs_table) == 0) return(empty_df)

  objective <- .cfg_get(cfg, "objective", list())
  weights <- .cfg_get(objective, "weights", list())
  missing_penalty <- as.numeric(.cfg_get(objective, "missing_simulation_penalty", 1000.0))

  rows <- list()
  for (i in seq_len(nrow(obs_table))) {
    obs_row <- obs_table[i, , drop = FALSE]
    kind <- tolower(as.character(obs_row$kind %||% "timeseries"))
    mapping <- .adapter_mapping(obs_row$variable, kind, cfg)
    user_var <- mapping$user_var
    simulated_var <- mapping$simulated_var
    exp_id <- as.character(obs_row$exp_id)
    treatment <- if ("treatment" %in% names(obs_row) && !is.na(obs_row$treatment)) as.integer(obs_row$treatment) else 1L
    raw_date <- if ("date" %in% names(obs_row)) obs_row$date else NA
    date_val <- suppressWarnings(as.Date(raw_date))

    result <- results[[exp_id]]
    simulated <- if (!is.null(result)) result$simulated else NULL
    sim_value <- NA_real_
    if (!is.null(simulated) && is.data.frame(simulated) && nrow(simulated) > 0) {
      match_exp <- as.character(simulated$exp_id) == exp_id
      match_trt <- suppressWarnings(as.integer(simulated$treatment)) == treatment
      match_var <- as.character(simulated$variable) == simulated_var
      sub <- simulated[match_exp & match_trt & match_var, , drop = FALSE]
      if (nrow(sub) > 0) {
        if (identical(kind, "timeseries") && !is.na(date_val)) {
          sub <- sub[as.character(sub$kind) == "timeseries", , drop = FALSE]
          sim_dates <- suppressWarnings(as.Date(sub$date))
          exact <- sub[!is.na(sim_dates) & sim_dates == date_val, , drop = FALSE]
          policy <- .cfg_get(objective, "timeseries_after_simulation_policy", "missing")
          if (!nrow(exact) && identical(policy, "carry_forward") && any(!is.na(sim_dates)) && date_val > max(sim_dates, na.rm=TRUE)) {
            exact <- sub[which.max(sim_dates), , drop=FALSE]
          }
          sub <- exact
        } else if (!identical(kind, "timeseries")) {
          sub <- sub[as.character(sub$kind) %in% c(kind, "scalar", "phenology"), , drop = FALSE]
          if (identical(kind, "scalar") && !is.na(date_val) && "date" %in% names(sub)) {
            sim_dates <- suppressWarnings(as.Date(sub$date))
            sub <- sub[!is.na(sim_dates) & sim_dates == date_val, , drop=FALSE]
          }
        }
        if (nrow(sub) > 1) stop("Ambiguous simulation identity: ", exp_id, "/", treatment, "/", simulated_var, "/", date_val)
        if (nrow(sub) > 0) {
          if ("unit" %in% names(obs_row) && "unit" %in% names(sub) &&
              !is.na(obs_row$unit) && nzchar(obs_row$unit) &&
              !is.na(sub$unit[1]) && nzchar(sub$unit[1]) && obs_row$unit != sub$unit[1]) {
            stop("Unit mismatch for ", user_var, ": convert units using report scale/offset before scoring")
          }
          val <- suppressWarnings(as.numeric(sub$value[1]))
          if (is.finite(val)) sim_value <- val
        }
      }
    }
    obs_value <- as.numeric(obs_row$value)
    missing <- !is.finite(sim_value)
    if (missing) {
      sim_value <- obs_value + missing_penalty
    }
    raw_sigma <- if ("sigma" %in% names(obs_row)) suppressWarnings(as.numeric(obs_row$sigma)) else NA_real_
    sigma <- if (!is.na(raw_sigma) && raw_sigma > 0) max(raw_sigma, .obj_error_floor(user_var, cfg)) else cropmodelcalibration::adapter_sigma(user_var, obs_value, cfg)
    raw_weight <- if ("weight" %in% names(obs_row)) suppressWarnings(as.numeric(obs_row$weight)) else NA_real_
    weight <- if (!is.na(raw_weight)) raw_weight else as.numeric(weights[[user_var]] %||% 1.0)
    resid_val <- sim_value - obs_value

    rows[[length(rows) + 1L]] <- data.frame(
      exp_id = exp_id, treatment = treatment, user_var = user_var,
      dssat = simulated_var, kind = kind,
      date = date_val,
      obs = obs_value, sim = sim_value, missing_simulation = missing,
      sigma = sigma, weight = weight, resid = resid_val,
      stringsAsFactors = FALSE
    )
  }
  if (length(rows) == 0) return(empty_df)
  do.call(rbind, rows)
}

