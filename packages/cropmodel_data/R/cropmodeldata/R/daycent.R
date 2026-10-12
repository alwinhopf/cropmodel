# Revision 491 uses the shared Python implementation through the data bridge.
validate_daycent_weather <- function(df, driver=0L, full_years=TRUE)
  .data_request("validate_daycent_weather", list(df=df, driver=driver, full_years=full_years))
write_daycent_weather <- function(df, path, driver=0L, full_years=TRUE)
  .data_request("write_daycent_weather", list(df=df, path=path, driver=driver, full_years=full_years))
read_daycent_weather <- function(path, driver=0L, full_years=TRUE)
  .data_request("read_daycent_weather", list(path=path, driver=driver, full_years=full_years))
validate_daycent_soil <- function(df) .data_request("validate_daycent_soil", list(df=df))
write_daycent_soil <- function(df, path) .data_request("write_daycent_soil", list(df=df, path=path))
read_daycent_soil <- function(path) .data_request("read_daycent_soil", list(path=path))
refine_daycent_soil <- function(df, boundaries_mm)
  .data_request("refine_daycent_soil", list(df=df, boundaries_mm=I(boundaries_mm)))
daycent_soil_from_profile <- function(df, properties=NULL, soc_to_organic_matter_factor=NULL)
  .data_request("daycent_soil_from_profile", list(df=df, properties=properties,
    soc_to_organic_matter_factor=soc_to_organic_matter_factor))
update_daycent_site <- function(path, weather, latitude, longitude, values=NULL,
                               longitude_convention="east_positive")
  .data_request("update_daycent_site", list(path=path, weather=weather, latitude=latitude,
    longitude=longitude, values=values, longitude_convention=longitude_convention))
stage_daycent_inputs <- function(template_dir, output_dir, weather, soil, site_file,
                                latitude, longitude, ...)
  .data_request("stage_daycent_inputs", c(list(template_dir=template_dir, output_dir=output_dir,
    weather=weather, soil=soil, site_file=site_file, latitude=latitude, longitude=longitude), list(...)))
