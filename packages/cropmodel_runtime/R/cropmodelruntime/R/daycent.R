write_daycent_schedule <- function(header_template, path, start_year, end_year, site_file,
                                  weather_file, events, ...)
  cropmodel_request("write_daycent_schedule", c(list(header_template=header_template, path=path,
    start_year=start_year, end_year=end_year, site_file=site_file, weather_file=weather_file,
    events=unname(events)), list(...)))
daycent_mapping <- function(variable, table, column, source_unit, kind, ...)
  cropmodel_request("daycent_mapping", c(list(variable=variable, table=table, column=column,
    source_unit=source_unit, kind=kind), list(...)))
read_daycent_report <- function(path) {
  result <- cropmodel_request("read_daycent_report", list(path=path))
  frame <- jsonlite::fromJSON(jsonlite::toJSON(result, auto_unbox=TRUE))
  if ("date" %in% names(frame)) frame$date <- as.Date(frame$date)
  frame
}
clone_daycent_crop <- function(path, source, destination, description)
  cropmodel_request("clone_daycent_crop", list(path=path, source=source, destination=destination,
                                            description=description))
run_daycent_study <- function(config) cropmodel_request("run_daycent_study", list(config=config))
prepare_daycent_study <- function(config) cropmodel_request("prepare_daycent_study", list(config=config))
execute_daycent_manifest <- function(path, workers=NULL)
  cropmodel_request("execute_daycent_manifest", list(path=path, workers=workers))
