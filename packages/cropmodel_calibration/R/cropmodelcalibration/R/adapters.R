# Optional adapters reuse the shared execution, calibration and scoring engine.
model_platform <- function(cfg) {
  value <- gsub("-", "_", tolower(as.character(.cfg_get(
    .cfg_get(cfg, "model", list()), "platform", .cfg_get(cfg, "platform", "dssat")))))
  aliases <- c(dssat_csm = "dssat", apsim = "apsim_ng", apsimx = "apsim_ng",
               apsim_next_generation = "apsim_ng", apsim_nextgen = "apsim_ng")
  if (value %in% names(aliases)) unname(aliases[[value]]) else value
}

 .model_adapter <- function(cfg) {
  platform <- model_platform(cfg)
  if (identical(platform, "dssat")) return(NULL)
  get_model_adapter(platform)
}

# Stable helper for model adapters; keep parameter scope handling in one place.
effective_parameters <- function(theta, param_specs, exp_id, cultivars = NULL) {
  .effective_theta(theta, param_specs, exp_id, cultivars)
}

# Model-neutral adapter registry and APSIM Next Generation implementation.
# The DSSAT adapter remains the established spawn.R path; both emit the same
# tidy simulated table consumed by objective.R.

.apsim_config <- function(cfg) {
  block <- .cfg_get(cfg, "apsim", NULL)
  if (is.null(block)) block <- .cfg_get(.cfg_get(cfg, "model", list()), "apsim", list())
  block %||% list()
}

#' Resolve the APSIM Next Generation command-line executable.
#' @export
resolve_apsim_executable <- function(cfg) {
  block <- .apsim_config(cfg)
  if (!is.null(block$command)) {
    command <- unlist(block$command, use.names=FALSE)
    if (!is.character(command) || !length(command) || anyNA(command) || any(!nzchar(command)))
      stop("apsim.command must be a nonempty list of strings")
    path <- path.expand(command[1])
    if (!grepl("^(/|[A-Za-z]:[/\\\\])", path) || !file.exists(path))
      stop("apsim.command[0] must be an absolute executable path")
    return(file.path(normalizePath(dirname(path), mustWork=TRUE), basename(path)))
  }
  configured <- .cfg_get(block, "executable",
                         .cfg_get(.cfg_get(cfg, "model", list()), "executable", ""))
  if (!nzchar(as.character(configured))) {
    configured <- Sys.getenv("CROPMODELCAL_APSIM_EXE",
                             unset = Sys.getenv("APSIM_MODELS_EXE", unset = ""))
  }
  candidates <- character(0)
  if (nzchar(as.character(configured))) candidates <- c(candidates, path.expand(configured))
  for (name in c("Models", "Models.exe")) {
    found <- Sys.which(name)
    if (nzchar(found)) candidates <- c(candidates, found)
  }
  app_candidates <- c(
    Sys.glob("/Applications/APSIM*.app/Contents/Resources/bin/Models"),
    Sys.glob("/Applications/APSIM*.app/Contents/MacOS/Models"),
    Sys.glob("/Applications/APSIM*.app/Contents/Resources/bin/Models.exe")
  )
  candidates <- c(candidates, app_candidates)
  existing <- candidates[file.exists(candidates)]
  if (!length(existing)) {
    stop("APSIM executable not found. Set apsim.executable or CROPMODELCAL_APSIM_EXE.")
  }
  normalizePath(existing[[1]], mustWork = TRUE)
}

.apsim_experiment_record <- function(cfg, exp_id) {
  records <- .cfg_get(.apsim_config(cfg), "experiments", list())
  rec <- records[[as.character(exp_id)]]
  if (is.character(rec) && length(rec) == 1L) rec <- list(file = rec)
  if (is.null(rec) || !is.list(rec) || is.null(rec$file)) {
    stop(sprintf("APSIM experiment '%s' needs apsim.experiments.%s.file.", exp_id, exp_id))
  }
  rec
}

.apsim_launch_command <- function(cfg, executable) {
  command <- unlist(.apsim_config(cfg)$command, use.names=FALSE)
  c(executable, if (length(command) > 1L) command[-1] else character())
}

.apsim_command_files <- function(cfg, executable) {
  args <- .apsim_launch_command(cfg, executable)[-1]
  files <- args[file.exists(args) & !dir.exists(args)]
  setNames(lapply(files, function(p) digest::digest(file=p, algo="sha256")), files)
}

.resolve_model_path <- function(cfg, value) {
  path <- path.expand(as.character(value))
  if (!grepl("^(/|[A-Za-z]:[/\\\\])", path)) {
    config_path <- .cfg_get(cfg, "_config_path", "")
    base <- if (nzchar(config_path)) dirname(config_path) else getwd()
    path <- file.path(base, path)
  }
  normalizePath(path, mustWork = FALSE)
}

.format_apsim_value <- function(value, spec) {
  value_type <- tolower(as.character(.cfg_get(spec, "apsim_type", .cfg_get(spec, "type", "number"))))
  if (value_type %in% c("bool", "boolean")) {
    text <- tolower(as.character(value))
    if (length(text) == 1L && text %in% c("true", "1", "1.0")) return("true")
    if (length(text) == 1L && text %in% c("false", "0", "0.0")) return("false")
    stop("APSIM boolean values must be true/false or 0/1.")
  }
  if (value_type %in% c("int", "integer")) {
    number <- suppressWarnings(as.numeric(value))
    if (length(number) != 1L || !is.finite(number)) stop("APSIM integer parameter must be finite")
    return(format(round(number), scientific = FALSE, trim = TRUE))
  }
  if (value_type %in% c("str", "string", "date")) {
    text <- as.character(value)
    if (grepl("[\r\n]", text)) stop("APSIM command values cannot contain newlines.")
    return(text)
  }
  number <- as.numeric(value)
  if (length(number) != 1L || !is.finite(number)) stop("APSIM numeric values must be finite.")
  format(number, digits = 15, scientific = FALSE, trim = TRUE)
}

.apsim_overrides <- function(cfg, exp_id) {
  common <- .cfg_get(.apsim_config(cfg), "overrides", list()) %||% list()
  local <- .cfg_get(.apsim_experiment_record(cfg, exp_id), "overrides", list()) %||% list()
  if (!is.list(common) || (length(common) && is.null(names(common))) ||
      !is.list(local) || (length(local) && is.null(names(local)))) {
    stop("APSIM overrides must map model paths to values.")
  }
  # Match Python's per-target replacement (do not retain a common operation).
  common[names(local)] <- local
  common
}

.render_apsim_override <- function(target, raw) {
  spec <- list(); value <- raw
  if (is.list(raw)) {
    if (is.null(raw$value)) stop(sprintf("APSIM override '%s' needs a value.", target))
    value <- raw$value; spec <- raw
    if (!is.null(spec$type) && is.null(spec$apsim_type)) spec$apsim_type <- spec$type
  } else {
    spec$apsim_type <- if (is.logical(value)) "boolean" else if (is.numeric(value)) "number" else "string"
  }
  operation <- tolower(as.character(.cfg_get(spec, "operation",
                                               .cfg_get(spec, "apsim_operation", "set"))))
  operator <- c(set = "=", append = "+=", remove = "-=")[[operation]]
  if (is.null(operator)) stop(sprintf("Unsupported APSIM override operation '%s'.", operation))
  target <- as.character(target)
  if (!nzchar(target) || grepl("[\r\n]", target)) {
    stop("APSIM override paths must be non-empty single-line strings.")
  }
  paste0(target, operator, .format_apsim_value(value, spec))
}

.apsim_command_path <- function(path) {
  text <- as.character(path)
  # R's tempdir() can contain a double slash on macOS. APSIM command language
  # treats // as a comment marker, so canonicalise POSIX separators here.
  if (.Platform$OS.type != "windows") text <- gsub("/+", "/", text)
  text
}

#' Render APSIM command language for one parameter candidate.
#' @export
render_apsim_commands <- function(source_file, candidate_file, theta, param_specs, exp_id,
                                  overrides = list()) {
  effective <- effective_parameters(theta, param_specs, exp_id, NULL)
  lines <- sprintf("load %s", .apsim_command_path(source_file))
  if (length(overrides)) {
    lines <- c(lines, vapply(names(overrides), function(target)
      .render_apsim_override(target, overrides[[target]]), character(1)))
  }
  applied <- character(0)
  for (spec in param_specs) {
    name <- spec$name
    base <- .cfg_get(spec, "base_name", name)
    value <- effective[[name]]
    if (is.null(value)) value <- effective[[base]]
    if (is.null(value)) next
    target <- .cfg_get(spec, "apsim_path", .cfg_get(spec, "target", NULL))
    if (is.null(target)) next
    operation <- tolower(as.character(.cfg_get(spec, "apsim_operation", "set")))
    operator <- c(set = "=", append = "+=", remove = "-=")[[operation]]
    if (is.null(operator)) stop(sprintf("Unsupported apsim_operation '%s'.", operation))
    lines <- c(lines, paste0(target, operator, .format_apsim_value(value, spec)))
    applied <- c(applied, name)
  }
  requested <- vapply(param_specs, function(spec) {
    isTRUE(spec$active) && !is.null(effective[[spec$name]])
  }, logical(1))
  missing <- vapply(param_specs[requested], `[[`, character(1), "name")
  missing <- setdiff(missing, applied)
  if (length(missing)) {
    stop("Active APSIM parameters have no apsim_path/target: ", paste(missing, collapse = ", "))
  }
  paste(c(lines, sprintf("save %s", .apsim_command_path(candidate_file)), "run", ""), collapse = "\n")
}

.apsim_report_blocks <- function(cfg) {
  reports <- .cfg_get(.apsim_config(cfg), "reports", list())
  if (is.list(reports) && is.null(names(reports))) return(reports)
  out <- list()
  for (kind in c("timeseries", "scalar", "phenology")) {
    raw <- reports[[kind]]
    if (is.null(raw)) next
    blocks <- if (is.list(raw) && is.null(names(raw))) raw else list(raw)
    for (block in blocks) {
      block$kind <- .cfg_get(block, "kind", kind)
      out[[length(out) + 1L]] <- block
    }
  }
  out
}

.read_apsim_report <- function(run_dir, candidate_stem, table) {
  # APSIM CSV exports round report values; retain database precision when available.
  read_database <- function(database) {
    connection <- DBI::dbConnect(RSQLite::SQLite(), database)
    on.exit(DBI::dbDisconnect(connection))
    if (table %in% DBI::dbListTables(connection)) DBI::dbReadTable(connection, table) else NULL
  }
  databases <- unique(c(file.path(run_dir, paste0(candidate_stem, ".db")), Sys.glob(file.path(run_dir, "*.db"))))
  for (database in databases[file.exists(databases)]) {
    result <- tryCatch(read_database(database), error=function(e) NULL)
    if (!is.null(result)) return(result)
  }
  candidates <- unique(c(file.path(run_dir, sprintf("%s.%s.csv", candidate_stem, table)),
                         file.path(run_dir, sprintf("%s.csv", table)),
                         Sys.glob(file.path(run_dir, sprintf("*.%s.csv", table)))))
  candidates <- candidates[file.exists(candidates) & file.info(candidates)$size > 0]
  if (length(candidates)) return(utils::read.csv(candidates[[1]], check.names=FALSE, stringsAsFactors=FALSE))
  stop(sprintf("APSIM report table '%s' was not exported.", table))
}

#' Parse configured APSIM SQLite reports or fallback CSV files to the neutral simulation schema.
#' @export
parse_apsim_reports <- function(run_dir, candidate_stem, cfg, exp_id, units = NULL) {
  rows <- list(); outputs <- list()
  default_treatment <- as.integer((units %||% 1L)[[1]])
  engine <- .cfg_get(cfg, "engine", list())
  by_kind <- list(
    timeseries = unname(unlist(.cfg_get(engine, "timeseries_outputs", list()))),
    scalar = unname(unlist(.cfg_get(engine, "scalar_outputs", list()))),
    phenology = unname(unlist(.cfg_get(engine, "scalar_outputs", list())))
  )
  for (block in .apsim_report_blocks(cfg)) {
    table <- as.character(.cfg_get(block, "table", .cfg_get(block, "name", "Report")))
    kind <- tolower(as.character(.cfg_get(block, "kind", "timeseries")))
    frame <- .read_apsim_report(run_dir, candidate_stem, table)
    outputs[[table]] <- frame
    date_col <- as.character(.cfg_get(block, "date_column", "Date"))
    treatment_col <- .cfg_get(block, "treatment_column", NULL)
    variables <- .cfg_get(block, "variables", .cfg_get(block, "columns", NULL))
    if (is.null(variables)) variables <- by_kind[[kind]] %||% character(0)
    if (is.list(variables) && !is.null(names(variables))) {
      variable_columns <- unlist(variables)
    } else {
      variable_columns <- setNames(as.character(unlist(variables)), as.character(unlist(variables)))
    }
    if (kind %in% c("scalar", "phenology") && identical(.cfg_get(block, "row", "last"), "last")) {
      frame <- if (!is.null(treatment_col) && treatment_col %in% names(frame)) {
        frame[!duplicated(frame[[treatment_col]], fromLast = TRUE), , drop = FALSE]
      } else utils::tail(frame, 1)
    }
    for (i in seq_len(nrow(frame))) {
      treatment <- default_treatment
      if (!is.null(treatment_col) && treatment_col %in% names(frame)) {
        parsed <- suppressWarnings(as.integer(frame[[treatment_col]][i]))
        if (!is.na(parsed)) treatment <- parsed
      }
      date <- as.Date(NA)
      if (date_col %in% names(frame)) date <- as.Date(frame[[date_col]][i])
      for (variable in names(variable_columns)) {
        column <- as.character(variable_columns[[variable]])
        if (!(column %in% names(frame))) next
        value <- suppressWarnings(as.numeric(frame[[column]][i]))
        if (!is.finite(value)) next
        scale <- as.numeric(.cfg_get(.cfg_get(block, "scale", list()), variable, 1.0))
        offset <- as.numeric(.cfg_get(.cfg_get(block, "offset", list()), variable, 0.0))
        if (!is.finite(value * scale + offset)) stop("Nonfinite converted APSIM report value: ", variable)
        unit <- as.character(.cfg_get(.cfg_get(block, "units", list()), variable, ""))
        rows[[length(rows) + 1L]] <- data.frame(
          exp_id = as.character(exp_id), treatment = treatment,
          variable = variable, kind = kind,
          date = if (kind == "timeseries") date else as.Date(NA),
          value = value * scale + offset, unit = unit,
          stringsAsFactors = FALSE
        )
      }
    }
  }
  simulated <- if (length(rows)) do.call(rbind, rows) else data.frame(
    exp_id = character(), treatment = integer(), variable = character(),
    kind = character(), date = as.Date(character()), value = numeric(), unit = character()
  )
  list(simulated = simulated, outputs = outputs)
}


.apsim_inputs <- function(cfg, exp_id) {
  source <- .resolve_model_path(cfg, .apsim_experiment_record(cfg, exp_id)$file)
  files <- character()
  add <- function(value, required = TRUE) {
    if (!is.character(value) || length(value) != 1L || !nzchar(value)) return(invisible(NULL))
    path <- if (grepl("^(/|[A-Za-z]:)", value)) value else file.path(dirname(source), value)
    if (!file.exists(path)) {
      if (required) stop("APSIM input file not found: ", path)
      return(invisible(NULL))
    }
    files <<- unique(c(files, normalizePath(path, mustWork = TRUE)))
  }
  visit <- function(node) {
    if (!is.list(node)) return(invisible(NULL))
    for (i in seq_along(node)) {
      key <- if (is.null(names(node))) "" else names(node)[i]
      if (tolower(key) %in% c("filename", "fullfilename")) add(node[[i]], required = FALSE) else visit(node[[i]])
    }
  }
  visit(jsonlite::fromJSON(source, simplifyVector = FALSE))
  overrides <- .apsim_overrides(cfg, exp_id)
  for (key in names(overrides)) if (endsWith(tolower(key), "filename")) {
    value <- overrides[[key]]
    add(if (is.list(value)) value$value else value)
  }
  for (value in .apsim_experiment_record(cfg, exp_id)$input_files) add(value)
  setNames(lapply(files, function(path) digest::digest(file = path, algo = "sha256")), files)
}

.apsim_fingerprint <- function(cfg) {
  setup <- .setup_apsim_adapter(cfg)
  env <- environment(.apsim_inputs)
  nms <- sort(ls(env, all.names = TRUE))
  functions <- nms[vapply(nms, function(n) is.function(get(n, env)), logical(1))]
  list(platform = "apsim_ng", reports = .apsim_report_blocks(cfg),
       executable = digest::digest(file = setup$executable, algo = "sha256"),
       command = .apsim_launch_command(cfg, setup$executable),
       command_files = .apsim_command_files(cfg, setup$executable),
       implementation = lapply(functions, function(n) {
         fn <- get(n, env)
         digest::digest(list(deparse(formals(fn)), deparse(body(fn))), algo = "sha256")
       }),
       experiments = setNames(lapply(setup$experiments, function(exp) {
         source <- .resolve_model_path(cfg, .apsim_experiment_record(cfg, exp)$file)
         list(source = digest::digest(file = source, algo = "sha256"),
              inputs = .apsim_inputs(cfg, exp), overrides = .apsim_overrides(cfg, exp))
       }), setup$experiments))
}

.apsim_complete <- function(simulated, cfg, units) {
  if (!nrow(simulated)) return(FALSE)
  for (block in .apsim_report_blocks(cfg)) {
    kind <- block$kind %||% "timeseries"
    variables <- block$variables %||% block$columns
    if (is.null(variables)) variables <- unname(unlist(if (kind == "timeseries")
      cfg$engine$timeseries_outputs else cfg$engine$scalar_outputs))
    if (!is.null(names(variables))) variables <- names(variables)
    for (unit in units %||% 1L) for (variable in variables) {
      if (!any(simulated$treatment == unit & simulated$kind == kind & simulated$variable == variable)) return(FALSE)
    }
  }
  TRUE
}

#' Materialize and run one APSIM Next Generation candidate.
#' @export
spawn_and_run_apsim <- function(theta, exp_id, cfg, crop, param_specs, run_root,
                                treatments = NULL, exe, timeout = 600) {
  rec <- .apsim_experiment_record(cfg, exp_id)
  source_file <- .resolve_model_path(cfg, rec$file)
  if (!file.exists(source_file)) {
    return(spawn_result("error", run_root, theta,
                        message = sprintf("APSIM source file not found: %s", source_file)))
  }
  effective <- effective_parameters(theta, param_specs, exp_id, NULL)
  provenance <- list(schema = 2L, inputs = .apsim_inputs(cfg, exp_id),
                     implementation = .apsim_fingerprint(cfg), units = treatments, platform = "apsim_ng", source = source_file,
                     source_md5 = unname(tools::md5sum(source_file)), executable = exe,
                     experiment = as.character(exp_id), parameter_specs = param_specs,
                     effective_theta = effective, reports = .apsim_report_blocks(cfg),
                     overrides = .apsim_overrides(cfg, exp_id))
  provenance_hash <- substr(digest::digest(provenance, algo = "sha256"), 1, 12)
  run_dir <- file.path(run_root, as.character(exp_id),
                       sprintf("s_%s_%s", theta_hash(theta), provenance_hash))
  dir.create(run_dir, recursive = TRUE, showWarnings = FALSE)
  run_dir <- normalizePath(run_dir, mustWork = TRUE)
  lock <- filelock::lock(paste0(run_dir, ".lock"), timeout = timeout * 1000)
  if (is.null(lock)) stop("Timed out waiting for APSIM run lock.")
  on.exit(filelock::unlock(lock), add = TRUE)
  candidate <- file.path(run_dir, "candidate.apsimx")
  command_file <- file.path(run_dir, "commands.txt")
  manifest <- file.path(run_dir, "spawn_manifest.json")
  if (isTRUE(.cfg_get(cfg$calibrator, "cache_spawns", TRUE)) && file.exists(manifest)) {
    cached <- try(parse_apsim_reports(run_dir, "candidate", cfg, exp_id, treatments), silent = TRUE)
    if (!inherits(cached, "try-error") && .apsim_complete(cached$simulated, cfg, treatments)) {
      return(spawn_result("cached", run_dir, theta, outputs = cached$outputs,
                          simulated = cached$simulated, effective_theta = effective))
    }
  }
  unlink(list.files(run_dir, full.names = TRUE), recursive = TRUE)
  # Compare with forward slashes on both sides: Windows paths can carry either.
  base <- paste0(normalizePath(dirname(source_file), winslash = "/", mustWork = TRUE), "/")
  for (input in names(provenance$inputs)) {
    input <- normalizePath(input, winslash = "/", mustWork = TRUE)
    if (startsWith(input, base)) {
      destination <- file.path(run_dir, substring(input, nchar(base) + 1L))
      dir.create(dirname(destination), recursive = TRUE, showWarnings = FALSE)
      if (!file.copy(input, destination, overwrite = TRUE)) stop("Could not stage APSIM input: ", input)
    }
  }
  copied <- file.copy(source_file, candidate, overwrite = TRUE, copy.date = TRUE)
  if (!isTRUE(copied)) {
    return(spawn_result("error", run_dir, theta,
                        message = "APSIM candidate template copy failed.",
                        effective_theta = effective))
  }
  command_text <- try(render_apsim_commands(candidate, candidate, theta, param_specs,
                                             exp_id, .apsim_overrides(cfg, exp_id)), silent = TRUE)
  if (inherits(command_text, "try-error")) {
    return(spawn_result("error", run_dir, theta,
                        message = paste("APSIM command generation failed:", command_text),
                        effective_theta = effective))
  }
  writeLines(command_text, command_file, useBytes = TRUE)
  stdout_path <- file.path(run_dir, "apsim_stdout.log")
  stderr_path <- file.path(run_dir, "apsim_stderr.log")
  completed <- tryCatch(processx::run(exe,
      c(.apsim_launch_command(cfg, exe)[-1], "--apply", command_file, "--csv", "--single-threaded"), wd=run_dir,
      timeout=timeout, cleanup_tree=TRUE, error_on_status=FALSE), error=function(e) e)
  writeLines(completed$stdout %||% "", stdout_path)
  writeLines(completed$stderr %||% "", stderr_path)
  if (inherits(completed, "error") || completed$status != 0L) {
    detail <- if (inherits(completed, "error")) conditionMessage(completed) else paste(completed$stderr, completed$stdout)
    return(spawn_result("error", run_dir, theta,
                        message = paste("APSIM execution failed:", detail),
                        effective_theta = effective))
  }
  parsed <- try(parse_apsim_reports(run_dir, "candidate", cfg, exp_id, treatments), silent = TRUE)
  if (inherits(parsed, "try-error") || !.apsim_complete(parsed$simulated, cfg, treatments)) {
    return(spawn_result("error", run_dir, theta,
                        message = paste("APSIM output parsing failed:", parsed),
                        effective_theta = effective))
  }
  temporary <- paste0(manifest, ".tmp")
  jsonlite::write_json(provenance, temporary, auto_unbox = TRUE, pretty = TRUE)
  if (!file.rename(temporary, manifest)) stop("Could not publish APSIM cache manifest.")
  spawn_result("success", run_dir, theta, outputs = parsed$outputs,
               simulated = parsed$simulated, effective_theta = effective)
}

.setup_apsim_adapter <- function(cfg) {
  executable <- resolve_apsim_executable(cfg)
  experiments <- as.character(unlist(.cfg_get(cfg, "experiments", list())))
  if (!length(experiments)) experiments <- names(.cfg_get(.apsim_config(cfg), "experiments", list()))
  if (!length(experiments)) stop("At least one APSIM experiment must be configured.")
  for (exp in experiments) .apsim_experiment_record(cfg, exp)
  source <- .cfg_get(cfg, "source", list())
  if (!is.null(source$table)) {
    obs <- observations(source$table)
  } else if (length(.cfg_get(cfg, "observation_sources", list()))) {
    obs <- observations_from_sources(cfg, experiments)
  } else {
    observation_path <- .cfg_get(source, "observations", "")
    if (!nzchar(observation_path) || identical(observation_path, "dssat")) {
      stop("APSIM requires source.observations as tidy CSV or source.table.")
    }
    obs <- observations_from_csv(.resolve_model_path(cfg, observation_path))
  }
  units <- setNames(lapply(experiments, function(exp) {
    as.integer(unlist(.cfg_get(.apsim_experiment_record(cfg, exp), "units", list(1L))))
  }), experiments)
  list(model = list(platform = "apsim_ng", apsim = .apsim_config(cfg)),
       executable = executable, observations = obs, experiments = experiments,
       units = units)
}


get_model_adapter <- function(platform) {
  if (!identical(platform, "apsim_ng")) stop("Unsupported model platform: ", platform)
  list(setup = .setup_apsim_adapter, run = spawn_and_run_apsim,
       residuals = .adapter_residuals, fingerprint = .apsim_fingerprint)
}
