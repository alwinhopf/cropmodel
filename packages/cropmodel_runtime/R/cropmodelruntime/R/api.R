# Shared DSSAT/APSIM/DayCent API. Python owns execution; jsonlite is the R bridge dependency.
# Existing native DSSAT functions and signatures remain unchanged.
cropmodel_request <- function(action, args, python=getOption("cropmodel.python",
    Sys.getenv("CROPMODEL_PYTHON", unset=Sys.which(if (.Platform$OS.type == "windows") "python" else "python3")))) {
  resolved <- if (file.exists(python)) file.path(normalizePath(dirname(python), mustWork=TRUE), basename(python)) else Sys.which(python)
  python <- unname(resolved)
  if (!nzchar(python)) stop("Set options(cropmodel.python='/path/to/python')")
  input <- tempfile(fileext=".json"); output <- tempfile(fileext=".json"); log <- tempfile()
  on.exit(unlink(c(input, output, log)), add=TRUE)
  jsonlite::write_json(list(action=action, args=args), input, auto_unbox=TRUE, null="null", digits=NA)
  status <- system2(python, c("-m", "cropmodel_runtime.rpc", shQuote(input), shQuote(output)), stdout=log, stderr=log)
  if (status != 0L || !file.exists(output)) stop(paste(readLines(log, warn=FALSE), collapse="\n"))
  decode <- function(x) {
    if (is.list(x) && identical(names(x), "__nonfinite__"))
      return(switch(x[[1]], inf=Inf, "-inf"=-Inf, nan=NaN))
    if (is.list(x)) return(lapply(x, decode))
    x
  }
  decode(jsonlite::read_json(output, simplifyVector=FALSE))
}

RunSpec <- function(model, task_id, template_dir, entrypoint, command, mappings,
                    parameters=list(), theta=list(), options=list(), runtime_files=character(),
                    metadata=list(), timeout=300) {
  object <- function(x) {if (!length(x)) structure(list(), names=character()) else x}
  list(model=model, task_id=task_id, template_dir=normalizePath(template_dir), entrypoint=entrypoint,
       command=I(command), mappings=unname(mappings), parameters=unname(parameters),
       theta=object(theta), options=object(options), runtime_files=I(runtime_files),
       metadata=object(metadata), timeout=timeout)
}
run <- function(spec, cache_dir) cropmodel_request("run", list(spec=spec, cache_dir=cache_dir))
run_grid <- function(specs, cache_dir, workers=1L)
  cropmodel_request("run_grid", list(specs=unname(specs), cache_dir=cache_dir, workers=workers))
