# Configuration loading: environment > YAML > built-in default.
#
# R twin of python/cropmodelcalibration/config.py. A run is described by one YAML
# file (see config_hemp.yaml). This module loads it, merges defaults, applies a
# handful of environment overrides, and offers small helpers to enumerate the
# *active* parameters and resolve paths.
#
# Design choice (shared with Python): the config is kept as plain nested lists
# (not bespoke S4/R6 classes) so it round-trips to YAML/JSON unchanged and the
# manifest of a run is just the list.
#
# Seeded from DSSAT_Calibration/config.R (dc_load_config / dc_validate_config).

# Minimal built-in defaults; the YAML supplies the rest. Mirrors DEFAULTS in
# config.py key-for-key so that deleting a YAML key reproduces built-in
# behaviour identically in both languages.
.dssatcal_defaults <- function() {
  list(
    calibrator = list(
      name = "run",
      seed = 42L,
      workdir = "results/_workdir",
      results_dir = "results",
      figures_dir = "figures",
      dssat_exe = "",
      dssat_dir = "C:/DSSAT48",
      num_cores = 0L,
      cache_spawns = TRUE,
      cache_evaluations = TRUE,
      evaluation_cache_dir = "",
      evaluation_cache_salt = "",
      keep_run_dirs = FALSE
    ),
    method = list(
      preset = "C",
      sample = list(engine = "lhs", n = 200L),
      validation = list(scheme = "none")
    ),
    objective = list(weighting = "unified", weights = list(), error_model = list(),
                     likelihood = list(type = "gaussian"),
                     model_discrepancy = list(),
                     ignore_zero_observations = list()),
    parameters = list(),
    crops = list(),
    experiments = list(),
    execution = list(backend = "native"),
    templates = list(template_dir = ""),
    gating = list(cultivar = "free", ecotype = "gated", species = "blocked"),
    management_options = list(use_source_planting_date = FALSE),
    weather = list(provider = "file", gap_fill = "none", horizon = 0L,
                   cache_dir = "weather_cache"),
    soil = list(provider = "file", source = "ssurgo", cache_dir = "soil_cache"),
    forecast = list(active = FALSE, variables = list("LAID"), n_ensemble = 30L,
                    curve_weighting = "none", curve_weight_power = 2, end = "weather",
                    anchor_continuity = TRUE, decay_days = 21L),
    diagnostics = list(active = FALSE),
    observation_sources = list(),
    fusion = list(conflict_resolution = "keep_all", source_priority = list()),
    assimilation = list(
      active = FALSE,
      mode = "recalibration",
      allow_uncoupled = FALSE,
      recalibration = list(
        engine = "glue",
        recal_sample_size = 100L,
        warm_start = TRUE,
        update_frequency = "on_observation"
      ),
      enkf = list(n_ensemble = 50L, inflation = 1.05,
                  state_variables = list("LAID", "CWAD")),
      forcing = list(min_confidence = 0.8, smoothing = TRUE)
    ),
    sparse = list(
      delta_from_analog = list(active = FALSE),
      hierarchical_priors = list(active = FALSE),
      trait_priors = list(active = FALSE),
      identifiability_gate = list(active = FALSE),
      observation_design = list(active = FALSE)
    )
  )
}

# Environment overrides: ENV name -> c(section, key)
.dssatcal_env_overrides <- list(
  DSSATCAL_DSSAT_EXE   = c("calibrator", "dssat_exe"),
  DSSATCAL_DSSAT_DIR   = c("calibrator", "dssat_dir"),
  DSSATCAL_NUM_CORES   = c("calibrator", "num_cores"),
  DSSATCAL_WORKDIR     = c("calibrator", "workdir"),
  DSSATCAL_RESULTS_DIR = c("calibrator", "results_dir"),
  DSSATCAL_HEMP_DIR    = c("source", "hemp_dir"),
  DSSAT_TEMPLATE_DIR   = c("templates", "template_dir")
)

# Recursive deep-merge of named lists; `over` wins on scalars, dicts merge.
# Mirrors config.py:_deep_merge.
.deep_merge <- function(base, over) {
  out <- base
  for (k in names(over)) {
    v <- over[[k]]
    if (is.list(v) && !is.null(out[[k]]) && is.list(out[[k]]) &&
        !is.null(names(v)) && !is.null(names(out[[k]]))) {
      out[[k]] <- .deep_merge(out[[k]], v)
    } else {
      out[[k]] <- v
    }
  }
  out
}

# YAML 1.1 reads a bare `n` or `y` as a logical, so `yaml::read_yaml()` turns the key
# `n:` into `FALSE` and the setting is lost. PyYAML keeps both as text; match it.
.read_config_yaml <- function(path) {
  keep_letter <- function(letter, value) function(x) if (tolower(x) == letter) x else value
  yaml::read_yaml(path, handlers = list(
    "bool#yes" = keep_letter("y", TRUE), "bool#no" = keep_letter("n", FALSE)))
}

#' Load a config YAML, merge defaults, apply env overrides, and validate.
#'
#' @param path Path to a YAML configuration file.
#' @param validate Logical; run [validate_config()] before returning (default
#'   TRUE). Set FALSE to load a config that is still being assembled.
#' @return A nested list (the merged config), with `_config_path` recorded.
#' @export
load_config <- function(path, validate = TRUE) {
  user <- .read_config_yaml(path)
  if (is.null(user)) user <- list()
  cfg <- .deep_merge(.dssatcal_defaults(), user)

  for (env in names(.dssatcal_env_overrides)) {
    sk <- .dssatcal_env_overrides[[env]]
    val <- Sys.getenv(env, unset = "")
    if (nzchar(val)) {
      sec <- sk[1]; key <- sk[2]
      if (is.null(cfg[[sec]])) cfg[[sec]] <- list()
      cfg[[sec]][[key]] <- if (key == "num_cores") as.integer(val) else val
    }
  }

  cfg[["_config_path"]] <- normalizePath(path, mustWork = FALSE)
  if (validate) validate_config(cfg)
  cfg
}

# Keys each section understands ("(top)" is the top level, "parameters.*" one
# parameter). Used only to catch misspellings; keep in step with CONFIG_KEYS in
# config.py (tests/test_review_fixes.py compares the two).
.CONFIG_KEYS <- list(
  `(top)` = "apsim assimilation calibration_treatments calibration_treatments_by_experiment
    calibrator crops cross_validation diagnostics engine execution experiments
    filex_overrides forecast fusion gating management_options metadata method model
    objective observation_sources parameter_defaults parameters platform runtime
    soil source sparse templates weather",
  `calibrator` = "batch_size cache_evaluations cache_spawns calibration_treatments_by_experiment
    dssat_dir dssat_exe eval_cache_dir evaluation_cache_dir evaluation_cache_salt
    figures_dir keep_run_dirs name num_cores results_dir seed spawn_timeout
    wls_probe_n workdir",
  `method` = "bayesian multiobjective optimizer preset sample select sensitivity staged
    staging surrogate validation",
  `method.sample` = "active engine include_start n",
  `method.validation` = "k scheme",
  `method.bayesian` = "adapt_interval batch_size behavioural_quantile burn_in chain_update engine ensemble_size eps
    ess_frac implausibility implausibility_cutoff iterations kernel_floor
    kernel_scale min_accept move_kernel mutation_scale n n_chains n_generations
    n_init n_iter n_particles n_per_wave n_steps n_walkers oversample pad_frac
    proposal_scale refocus_quantile sampler snooker target_accept thin
    threshold_quantile waves xi",
  `method.optimizer` = "active engine eval_batch_size maxiter popsize restarts tol",
  `method.multiobjective` = "engine n_gen pop_size variables",
  `method.sensitivity` = "active auto_activate engine keep levels n_base rel_threshold trajectories",
  `method.select` = "active engine maxiter optimizer restarts",
  `method.surrogate` = "active engine model n_candidates n_train top_k",
  `method.staged` = "active stages",
  `method.staging` = "freeze_groups freeze_params",
  `objective` = "drop_zero_observations error_model ignore_zero_observations likelihood
    max_bias_penalty missing_simulation_penalty missing_simulation_policy
    missing_simulation_standardized_penalty model_discrepancy obs_autocorr
    score_metric targets timeseries_after_simulation_policy weighting weights",
  `objective.likelihood` = "delta df nu type",
  `objective.max_bias_penalty` = "lambda power sigma target tolerance variable weight",
  `objective.model_discrepancy` = "default relative value variables",
  `execution` = "backend",
  `gating` = "cultivar ecotype species",
  `forecast` = "active anchor_continuity curve_weight_power curve_weighting decay_days end
    n_ensemble treatment variables",
  `diagnostics` = "active keep_all_objectives",
  `fusion` = "conflict_resolution source_priority",
  `assimilation` = "active allow_uncoupled enkf forcing mode recalibration",
  `assimilation.recalibration` = "engine recal_sample_size update_frequency warm_start",
  `cross_validation` = "enabled final_model final_theta k overfit_threshold report seed strategy",
  `parameters.*` = "active apsim_operation apsim_path apsim_type base_name cultivar cultivar_anchors
    cultivar_codes cultivars daily_average description dssat exp_id field
    filex_field filex_section fixed fixed_cultivars group max max_by_cultivar
    maxs_by_cultivar min min_by_cultivar mins_by_cultivar name note notes op
    operation pooling prior reference role scope section series soil sources
    spe_index spe_key stage start start_by_cultivar start_by_experiment
    starts_by_cultivar step target token_index type unit units",
  `parameters.*.prior` = "center dist mean mode mu sd"
)

# Edits between two words; swapping two neighbouring letters counts as one.
.edit_distance <- function(a, b) {
  a <- strsplit(a, "")[[1]]; b <- strsplit(b, "")[[1]]
  m <- matrix(0, length(a) + 1L, length(b) + 1L)
  m[, 1] <- seq_len(nrow(m)) - 1; m[1, ] <- seq_len(ncol(m)) - 1
  for (i in seq_along(a)) for (j in seq_along(b)) {
    best <- min(m[i, j + 1L] + 1, m[i + 1L, j] + 1, m[i, j] + (a[i] != b[j]))
    if (i > 1L && j > 1L && a[i] == b[j - 1L] && a[i - 1L] == b[j])
      best <- min(best, m[i - 1L, j - 1L] + 1)
    m[i + 1L, j + 1L] <- best
  }
  m[nrow(m), ncol(m)]
}

# Mirrors config.py:_misspelled_keys. A near miss would silently leave the
# default in force, so it is an error; other unknown keys may be annotations.
.misspelled_keys <- function(cfg) {
  errors <- character(0); unknown <- character(0)
  check <- function(block, section, label) {
    if (!is.list(block) || is.null(names(block))) return(invisible())
    known <- sort(strsplit(trimws(.CONFIG_KEYS[[section]]), "\\s+")[[1]])
    for (key in names(block)) {
      if (!nzchar(key) || key %in% known || startsWith(key, "_")) next
      path <- if (nzchar(label)) paste0(label, ".", key) else key
      d <- vapply(known, function(k) .edit_distance(tolower(key), k), numeric(1))
      if (nchar(key) >= 3L && min(d) <= (if (nchar(key) >= 8L) 2 else 1)) {
        errors <<- c(errors, sprintf("unknown key '%s'; did you mean '%s'?", path, known[which.min(d)]))
      } else unknown <<- c(unknown, path)
    }
  }
  check(cfg, "(top)", "")
  for (section in names(.CONFIG_KEYS)) {
    if (section == "(top)" || startsWith(section, "parameters.")) next
    block <- cfg
    for (part in strsplit(section, ".", fixed = TRUE)[[1]])
      block <- if (is.list(block)) block[[part]] else NULL
    check(block, section, section)
  }
  for (group in names(cfg$parameters)) {
    params <- cfg$parameters[[group]]
    if (!is.list(params)) next
    for (name in names(params)) {
      label <- paste("parameters", group, name, sep = ".")
      check(params[[name]], "parameters.*", label)
      if (is.list(params[[name]])) check(params[[name]][["prior"]], "parameters.*.prior", paste0(label, ".prior"))
    }
  }
  list(errors = errors, unknown = unknown)
}

#' Validate a merged config, stopping with ALL problems listed.
#'
#' R twin of config.py:validate_config. Catches unknown engine/preset/weighting
#' vocabulary, inverted or non-numeric parameter bounds, start values outside
#' their bounds, unknown prior distributions, and an empty active-parameter set.
#' Returns `cfg` invisibly on success.
#' @export
validate_config <- function(cfg) {
  # Allowed vocabularies — mirror config.py. Kept local so sourcing all R/ files
  # into one environment can't clash with engine constants (e.g. orchestrator's
  # `.PRESETS` stage map).
  PRESETS            <- c("A", "B", "C", "D", "CUSTOM")
  WEIGHTING_MODES    <- c("unified", "sigma", "user", "count_scale",
                          "site_variable", "agmip_wls")
  CV_SCHEMES         <- c("none", "loeo", "year", "site", "random")
  PRIOR_DISTS        <- c("uniform", "normal", "lognormal", "triangular")
  GATING_LEVELS      <- c("free", "gated", "blocked")
  EXECUTION_BACKENDS <- c("native", "cropmodel_runtime")
  ASSIMILATION_MODES <- c("recalibration", "enkf", "forcing")
  BAYES_ENGINES      <- c("glue", "smc_pf", "mcmc", "dream", "es_mda", "bayesopt",
                          "abc_smc", "history", "none", "")
  OPTIMIZER_ENGINES  <- c("nelder_mead", "neldermead", "nm", "diffevo", "de",
                          "cmaes", "cma_es", "cma", "none", "")
  PARAMETER_SCOPES   <- c("global", "shared", "pooled", "pool",
                          "experiment", "experiments", "per_experiment", "per-experiment",
                          "experiment_specific", "experiment-specific", "local",
                          "cultivar", "cultivars", "per_cultivar", "per-cultivar",
                          "cultivar_specific", "cultivar-specific")

  spelling <- .misspelled_keys(cfg)
  errors <- spelling$errors
  if (length(spelling$unknown)) {
    warning("Configuration keys that nothing reads: ", paste(spelling$unknown, collapse = ", "), call. = FALSE)
  }
  is_num <- function(x) is.numeric(x) && length(x) == 1L

  preset <- toupper(as.character(.cfg_get(cfg$method, "preset", "C")))
  if (!preset %in% PRESETS)
    errors <- c(errors, sprintf("method.preset '%s' is not one of %s.",
                                preset, paste(PRESETS, collapse = ", ")))

  scheme <- tolower(as.character(.cfg_get(.cfg_get(cfg$method, "validation", list()), "scheme", "none")))
  if (!scheme %in% CV_SCHEMES)
    errors <- c(errors, sprintf("method.validation.scheme '%s' is not one of %s.",
                                scheme, paste(CV_SCHEMES, collapse = ", ")))

  weighting <- tolower(as.character(.cfg_get(cfg$objective, "weighting", "unified")))
  if (!weighting %in% WEIGHTING_MODES)
    errors <- c(errors, sprintf("objective.weighting '%s' is not one of %s.",
                                weighting, paste(WEIGHTING_MODES, collapse = ", ")))
  missing_policy <- tolower(as.character(.cfg_get(cfg$objective, "missing_simulation_policy", "penalize")))
  if (!missing_policy %in% c("penalize", "reject"))
    errors <- c(errors, sprintf("objective.missing_simulation_policy '%s' is not one of penalize, reject.",
                                missing_policy))
  late_policy <- tolower(as.character(.cfg_get(cfg$objective, "timeseries_after_simulation_policy", "missing")))
  if (!late_policy %in% c("carry_forward", "missing"))
    errors <- c(errors, sprintf("objective.timeseries_after_simulation_policy '%s' is not one of carry_forward, missing.",
                                late_policy))

  staged <- isTRUE(.cfg_get(.cfg_get(cfg$method, "staged", list()), "active", FALSE))
  errors <- c(errors, tryCatch(if (length(objective_targets(cfg)) && staged) .TARGETS_WITH_STAGES,
                               error = conditionMessage))

  fcfg <- .cfg_get(cfg, "forecast", list())
  curve_weighting <- tolower(as.character(.cfg_get(fcfg, "curve_weighting", "none")))
  if (!curve_weighting %in% .CURVE_WEIGHTINGS)
    errors <- c(errors, sprintf("forecast.curve_weighting '%s' is not one of %s.",
                                curve_weighting, paste(.CURVE_WEIGHTINGS, collapse = ", ")))
  power <- .cfg_get(fcfg, "curve_weight_power", 2)
  if (!is_num(power) || !(power > 0))
    errors <- c(errors, sprintf("forecast.curve_weight_power must be a number above 0 (got %s).", format(power)))
  errors <- c(errors, tryCatch({ forecast_end(cfg, "2000-01-01"); NULL }, error = conditionMessage))

  backend <- tolower(as.character(.cfg_get(cfg$execution, "backend", "native")))
  if (!backend %in% EXECUTION_BACKENDS)
    errors <- c(errors, sprintf("execution.backend '%s' is not one of %s.",
                                backend, paste(EXECUTION_BACKENDS, collapse = ", ")))

  mode <- tolower(as.character(.cfg_get(cfg$assimilation, "mode", "recalibration")))
  if (!mode %in% ASSIMILATION_MODES)
    errors <- c(errors, sprintf("assimilation.mode '%s' is not one of %s.",
                                mode, paste(ASSIMILATION_MODES, collapse = ", ")))

  be <- tolower(as.character(.cfg_get(.cfg_get(cfg$method, "bayesian", list()), "engine", "glue")))
  if (!be %in% BAYES_ENGINES)
    errors <- c(errors, sprintf("method.bayesian.engine '%s' is not one of %s.",
                                be, paste(setdiff(BAYES_ENGINES, ""), collapse = ", ")))
  oe <- tolower(as.character(.cfg_get(.cfg_get(cfg$method, "optimizer", list()), "engine", "none")))
  if (!oe %in% OPTIMIZER_ENGINES)
    errors <- c(errors, sprintf("method.optimizer.engine '%s' is not one of %s.",
                                oe, paste(setdiff(OPTIMIZER_ENGINES, ""), collapse = ", ")))

  for (lvl in c("cultivar", "ecotype", "species")) {
    g <- tolower(as.character(.cfg_get(cfg$gating, lvl, "free")))
    if (!g %in% GATING_LEVELS)
      errors <- c(errors, sprintf("gating.%s '%s' is not one of %s.",
                                  lvl, g, paste(GATING_LEVELS, collapse = ", ")))
  }

  cores <- .cfg_get(cfg$calibrator, "num_cores", 0L)
  if (!(is_num(cores) && cores >= 0))
    errors <- c(errors, sprintf("calibrator.num_cores must be an integer >= 0 (got %s).",
                                format(cores)))

  n_active <- 0L
  params_block <- cfg$parameters
  if (!is.null(params_block)) {
    for (group in names(params_block)) {
      params <- params_block[[group]]
      if (!is.list(params) || is.null(names(params))) next
      for (name in names(params)) {
        spec <- params[[name]]
        tag <- sprintf("parameters.%s.%s", group, name)
        if (!is.list(spec)) {
          errors <- c(errors, sprintf("%s must be a mapping.", tag)); next
        }
        lo <- spec$min; hi <- spec$max
        if (!is_num(lo) || !is_num(hi)) {
          errors <- c(errors, sprintf("%s: min/max must both be numeric.", tag))
        } else if (lo >= hi) {
          errors <- c(errors, sprintf("%s: min (%s) must be < max (%s).",
                                      tag, format(lo), format(hi)))
        }
        start <- spec$start
        if (!is.null(start) && is_num(start) && is_num(lo) && is_num(hi) &&
            !(lo <= start && start <= hi))
          errors <- c(errors, sprintf("%s: start (%s) is outside [min=%s, max=%s].",
                                      tag, format(start), format(lo), format(hi)))
        prior <- spec$prior
        if (is.list(prior)) {
          dist <- tolower(as.character(.cfg_get(prior, "dist", "uniform")))
          if (!dist %in% PRIOR_DISTS)
            errors <- c(errors, sprintf("%s: prior.dist '%s' is not one of %s.",
                                        tag, dist, paste(PRIOR_DISTS, collapse = ", ")))
        }
        scope <- tolower(as.character(.cfg_get(spec, "scope", .cfg_get(spec, "pooling", "global"))))
        if (!scope %in% PARAMETER_SCOPES) {
          errors <- c(errors, sprintf("%s: scope '%s' is not one of %s.",
                                      tag, scope, paste(PARAMETER_SCOPES, collapse = ", ")))
        }
        if (scope %in% c("experiment", "experiments", "per_experiment", "per-experiment",
                         "experiment_specific", "experiment-specific", "local") &&
            length(.cfg_get(cfg, "experiments", list())) == 0) {
          errors <- c(errors, sprintf("%s: scope '%s' requires at least one configured experiment.",
                                      tag, scope))
        }
        if (isTRUE(spec$active)) n_active <- n_active + 1L
      }
    }
  }
  if (n_active == 0L)
    errors <- c(errors, paste0("No active parameters: at least one parameter must ",
                               "have `active: true` to calibrate."))

  if (length(errors)) {
    stop(sprintf("Invalid configuration (%d problem%s):\n  - %s",
                 length(errors), if (length(errors) != 1L) "s" else "",
                 paste(errors, collapse = "\n  - ")), call. = FALSE)
  }
  invisible(cfg)
}

#' Flatten the `parameters` block to the list of ACTIVE parameter specs.
#'
#' Each returned spec carries `group`, `name`, `min`, `max`, `start`, plus any
#' extra keys (`prior`, `role`, `type`, `dssat`, ...). Mirrors
#' config.py:active_parameters.
#' @export
active_parameters <- function(cfg) {
  out <- list()
  params_block <- cfg$parameters
  if (is.null(params_block)) return(out)
  for (group in names(params_block)) {
    params <- params_block[[group]]
    if (!is.list(params) || is.null(names(params))) next
    for (name in names(params)) {
      spec <- params[[name]]
      if (!is.list(spec) || !isTRUE(spec$active)) next
      rec <- c(list(group = group, name = name), spec)
      out[[length(out) + 1L]] <- rec
    }
  }
  out
}

#' Flatten specs marked `fixed: true` but not active.
#' Mirrors config.py:fixed_parameters.
#' @export
fixed_parameters <- function(cfg) {
  out <- list()
  params_block <- cfg$parameters
  if (is.null(params_block)) return(out)
  for (group in names(params_block)) {
    params <- params_block[[group]]
    if (!is.list(params) || is.null(names(params))) next
    for (name in names(params)) {
      spec <- params[[name]]
      if (!is.list(spec) || isTRUE(spec$active) || !isTRUE(spec$fixed)) next
      out[[length(out) + 1L]] <- c(list(group = group, name = name, active = FALSE), spec)
    }
  }
  out
}

# Hold one previously active parameter at its start value. `active = FALSE` alone
# would drop it from the run, which then falls back to the genotype/template file.
# Mirrors config.py:freeze_parameter.
.freeze_parameter <- function(spec) {
  spec[["active"]] <- FALSE
  spec[["fixed"]] <- TRUE
  also_fixed <- unlist(spec[["fixed_cultivars"]])
  spec[["fixed_cultivars"]] <- NULL
  if (length(also_fixed) && length(spec[["cultivars"]])) {
    spec[["cultivars"]] <- as.list(unique(c(unlist(spec[["cultivars"]]), also_fixed)))
  }
  spec
}

#' Every declared parameter (active or not). Mirrors config.py:all_parameters.
#' @export
all_parameters <- function(cfg) {
  out <- list()
  params_block <- cfg$parameters
  if (is.null(params_block)) return(out)
  for (group in names(params_block)) {
    params <- params_block[[group]]
    if (!is.list(params) || is.null(names(params))) next
    for (name in names(params)) {
      spec <- params[[name]]
      if (is.list(spec)) {
        out[[length(out) + 1L]] <- c(list(group = group, name = name), spec)
      }
    }
  }
  out
}

#' Return the crop block matching a 2-letter DSSAT code (first crop if one).
#' Mirrors config.py:crop_for.
#' @export
crop_for <- function(cfg, code) {
  crops <- cfg$crops
  if (is.null(crops) || length(crops) == 0) return(list())
  for (c in crops) {
    if (!is.null(c$code) && c$code == code) return(c)
  }
  crops[[1]]
}

# Find a sibling DSSAT48 install without assuming Windows paths.
.workspace_dssat_root <- function() {
  cwd <- normalizePath(getwd(), winslash = "/", mustWork = FALSE)
  ancestors <- cwd
  for (i in seq_len(6L)) ancestors <- c(ancestors, dirname(tail(ancestors, 1)))
  candidates <- unique(file.path(ancestors, "DSSAT48"))
  hit <- candidates[dir.exists(candidates)]
  if (length(hit)) hit[1] else NULL
}

#' Resolve the DSSAT installation root. Mirrors config.py:resolve_dssat_root.
#' @export
resolve_dssat_root <- function(cfg) {
  configured <- as.character(.cfg_get(cfg$calibrator, "dssat_dir", ""))
  if (nzchar(configured) && dir.exists(configured)) return(configured)
  normalized <- tolower(sub("/+$", "", gsub("\\\\", "/", configured)))
  cross_platform <- !nzchar(configured) || identical(normalized, "c:/dssat48") ||
    (.Platform$OS.type != "windows" && grepl("^[A-Za-z]:[/\\\\]", configured))
  discovered <- if (cross_platform) .workspace_dssat_root() else NULL
  if (!is.null(discovered)) discovered else if (nzchar(configured)) configured else "C:/DSSAT48"
}

#' Resolve the DSSAT executable path. Mirrors config.py:resolve_exe.
#'
#' A discoverable native executable takes precedence over a foreign-platform
#' configured path. If discovery finds nothing, the configured path (including
#' a custom executable name) is retained for faithful validation diagnostics.
#' @export
resolve_exe <- function(cfg) {
  exe <- as.character(.cfg_get(cfg$calibrator, "dssat_exe", ""))
  if (nzchar(exe) && file.exists(exe)) return(exe)
  cross_platform <- !nzchar(exe) ||
    (.Platform$OS.type != "windows" && grepl("^[A-Za-z]:[/\\\\]", exe))
  if (nzchar(exe) && !cross_platform) return(exe)
  root <- resolve_dssat_root(cfg)
  # The Rust version (dssat-csm) counts when the folder has no Fortran version.
  candidates <- file.path(root, c("dscsm048", "DSCSM048.EXE", "dscsm048.exe", "dssat-csm", "dssat-csm.exe"))
  hit <- candidates[file.exists(candidates)]
  if (length(hit)) return(hit[1])
  if (nzchar(exe)) exe else candidates[1]
}

#' Resolve the DSSAT48 install layout used by every spawn.
#' Mirrors config.py:resolve_dssat_paths.
#' @export
resolve_dssat_paths <- function(cfg) {
  root <- resolve_dssat_root(cfg)
  list(
    root = root,
    exe = resolve_exe(cfg),
    genotype = file.path(root, "Genotype"),
    weather = file.path(root, "Weather"),
    soil = file.path(root, "Soil")
  )
}

# Templates owned and installed by cropmodelruntime.
.workspace_template_dir <- function() {
  system.file("templates", package = "cropmodelruntime")
}

#' Resolve the shared `dssat_templates` directory.
#'
#' Precedence: DSSAT_TEMPLATE_DIR / templates.template_dir / top-level
#' template_dir / the installed cropmodelruntime templates folder. Returns NULL
#' when none configured/discoverable unless `required = TRUE`. Mirrors
#' config.py:resolve_template_dir.
#' @export
resolve_template_dir <- function(cfg = NULL, required = FALSE) {
  if (is.null(cfg)) cfg <- list()
  configured <- Sys.getenv("DSSAT_TEMPLATE_DIR", unset = "")
  if (!nzchar(configured)) {
    configured <- if (!is.null(cfg$templates$template_dir)) cfg$templates$template_dir else ""
  }
  if (!nzchar(configured) && !is.null(cfg$template_dir)) configured <- cfg$template_dir
  if (nzchar(configured)) return(configured)

  default <- .workspace_template_dir()
  if (dir.exists(default)) return(default)
  if (required) {
    stop("Shared DSSAT template directory not found. Set DSSAT_TEMPLATE_DIR ",
         "or templates.template_dir.")
  }
  NULL
}
