.python_path <- function(python=getOption("cropmodel.python",
    Sys.getenv("CROPMODEL_PYTHON", unset=find_python() %||% Sys.which(if (.Platform$OS.type == "windows") "python" else "python3")))) {
  resolved <- if (file.exists(python)) file.path(normalizePath(dirname(python), mustWork=TRUE), basename(python)) else Sys.which(python)
  python <- unname(resolved)
  if (!nzchar(python)) stop("Set options(cropmodel.python='/path/to/python')")
  python
}

data_request <- function(action, args, python=NULL) {
  python <- if (is.null(python)) .python_path() else .python_path(python)
  input <- tempfile(fileext=".json"); output <- tempfile(fileext=".json"); log <- tempfile()
  on.exit(unlink(c(input, output, log)), add=TRUE)
  jsonlite::write_json(list(action=action, args=args), input, auto_unbox=TRUE, null="null", digits=NA)
  status <- system2(python, c("-m", "cropmodel_data.rpc", shQuote(input), shQuote(output)), stdout=log, stderr=log)
  if (status != 0L || !file.exists(output)) stop(paste(readLines(log, warn=FALSE), collapse="\n"))
  decode <- function(x) {
    if (is.list(x) && identical(names(x), "__nonfinite__"))
      return(switch(x[[1]], inf=Inf, "-inf"=-Inf, nan=NaN))
    if (is.list(x)) return(lapply(x, decode))
    x
  }
  decode(jsonlite::read_json(output, simplifyVector=FALSE))
}

# Optional author backends are shared with Python, including native euptf2 in R.
predict_soil_hydraulics <- function(df, method="rosetta", dul_kpa=33, condition_on_retention=FALSE)
  .data_request("predict_soil_hydraulics", list(df=df, method=method, dul_kpa=dul_kpa,
                                             condition_on_retention=condition_on_retention))

fill_soil_hydraulics <- function(df, method="rosetta", policy="strict")
  .data_request("fill_soil_hydraulics", list(df=df, method=method, policy=policy))

`%||%` <- function(x,y) if (is.null(x)) y else x
.data_request <- function(name, args) {
  for (key in intersect(c("df", "weather", "soil"), names(args))) {
    if (is.data.frame(args[[key]])) {
      args[[paste0(key, "_provenance")]] <- attr(args[[key]], "provenance") %||% list()
      args[[key]] <- jsonlite::fromJSON(jsonlite::toJSON(args[[key]], dataframe="rows", Date="ISO8601", digits=NA), simplifyVector=FALSE)
    }
  }
  result <- data_request("data", list(name=name, arguments=args))
  if (is.list(result) && !is.null(result$records)) {
    frame <- jsonlite::fromJSON(jsonlite::toJSON(result$records, auto_unbox=TRUE, digits=NA))
    if (!length(result$records)) {
      frame <- as.data.frame(setNames(lapply(result$columns, function(k) {
        dtype <- result$dtypes[[k]]
        if (grepl("^(float|int|uint)", dtype)) numeric() else if (dtype == "bool") logical() else character()
      }), unlist(result$columns)), stringsAsFactors=FALSE)
    }
    if ("date" %in% names(frame)) frame$date <- as.Date(frame$date)
    attr(frame, "provenance") <- result$provenance
    return(frame)
  }
  result
}
read_dssat_weather <- function(path) .data_request("read_dssat_weather", list(path=path))
read_dssat_soil <- function(path, soil_id=NULL) .data_request("read_dssat_soil", list(path=path, soil_id=soil_id))
weather_to_met <- function(path, destination, latitude, longitude, tav=NULL, amp=NULL)
  .data_request("weather_to_met", list(path=path, destination=destination, latitude=latitude, longitude=longitude, tav=tav, amp=amp))
nasa_power <- function(latitude, longitude, start, end, cache_dir, ...)
  .data_request("nasa_power", c(list(latitude=latitude, longitude=longitude, start=start, end=end, cache_dir=cache_dir), list(...)))
soilgrids <- function(latitude, longitude, cache_dir, ...)
  .data_request("soilgrids", c(list(latitude=latitude, longitude=longitude, cache_dir=cache_dir), list(...)))
stage_apsim_inputs <- function(template_dir, entrypoint, weather, soil, output_dir, ...) {
  .data_request("stage_apsim_inputs", c(list(template_dir=template_dir, entrypoint=entrypoint,
      weather=weather, soil=soil, output_dir=output_dir), list(...)))
}

read_soil_csv <- function(path) .data_request("read_soil_csv", list(path=path))
validate_weather <- function(df) .data_request("validate_weather", list(df=df))
validate_soil <- function(df) .data_request("validate_soil", list(df=df))
write_met <- function(df, path, latitude, longitude, ...) .data_request("write_met", c(list(df=df, path=path, latitude=latitude, longitude=longitude), list(...)))
write_wth <- function(df, path, latitude, longitude, ...) .data_request("write_wth", c(list(df=df, path=path, latitude=latitude, longitude=longitude), list(...)))
apsim_physical <- function(df) .data_request("apsim_physical", list(df=df))
dssat_soil_layers <- function(df) .data_request("dssat_soil_layers", list(df=df))
