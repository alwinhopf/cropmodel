# Shared package configuration helpers.

.cropmodeldata_config_cache <- new.env(parent = emptyenv())

.cropmodeldata_config_candidates <- function() {
  candidates <- c(
    system.file("config.yml", package = "cropmodeldata"),
    file.path(getwd(), "config.yml"),
    file.path(getwd(), "config.yaml"),
    Sys.getenv("DSSATUTILS_CONFIG", unset = "")
  )
  unique(candidates[nzchar(candidates)])
}

.cropmodeldata_deep_merge <- function(base, override) {
  if (!is.list(base)) base <- list()
  if (!is.list(override)) return(base)
  for (name in names(override)) {
    if (is.list(base[[name]]) && is.list(override[[name]])) {
      base[[name]] <- .cropmodeldata_deep_merge(base[[name]], override[[name]])
    } else {
      base[[name]] <- override[[name]]
    }
  }
  base
}

# YAML 1.1 reads a bare `n` or `y` as a logical, so `yaml::read_yaml()` turns the key
# `n:` into `FALSE` and the setting is lost. PyYAML keeps both as text; match it.
.cropmodeldata_read_yaml <- function(path) {
  keep_letter <- function(letter, value) function(x) if (tolower(x) == letter) x else value
  yaml::read_yaml(path, handlers = list(
    "bool#yes" = keep_letter("y", TRUE), "bool#no" = keep_letter("n", FALSE)))
}

.cropmodeldata_load_config <- function(refresh = FALSE) {
  if (!refresh && exists("config", envir = .cropmodeldata_config_cache, inherits = FALSE)) {
    return(get("config", envir = .cropmodeldata_config_cache))
  }
  cfg <- list()
  for (candidate in .cropmodeldata_config_candidates()) {
    if (!file.exists(candidate)) next
    if (requireNamespace("yaml", quietly = TRUE)) {
      next_cfg <- .cropmodeldata_read_yaml(candidate)
      if (is.null(next_cfg)) next_cfg <- list()
      cfg <- .cropmodeldata_deep_merge(cfg, next_cfg)
      next
    }
    warning("Package 'yaml' is not installed; cropmodeldata config.yml was not loaded.")
    break
  }
  assign("config", cfg, envir = .cropmodeldata_config_cache)
  cfg
}

.cropmodeldata_config_get <- function(path, default = NULL, refresh = FALSE) {
  cfg <- .cropmodeldata_load_config(refresh = refresh)
  value <- cfg
  for (part in strsplit(path, ".", fixed = TRUE)[[1]]) {
    if (!is.list(value) || is.null(value[[part]])) return(default)
    value <- value[[part]]
  }
  if (is.null(value)) default else value
}

.cropmodeldata_config_bool <- function(path, default = FALSE) {
  value <- .cropmodeldata_config_get(path, default)
  if (is.logical(value)) return(isTRUE(value))
  if (is.numeric(value)) return(!is.na(value) && value != 0)
  if (is.character(value)) return(tolower(value) %in% c("true", "t", "yes", "y", "1"))
  isTRUE(default)
}

.cropmodeldata_config_number <- function(path, default) {
  value <- suppressWarnings(as.numeric(.cropmodeldata_config_get(path, default)))
  if (is.na(value)) default else value
}
