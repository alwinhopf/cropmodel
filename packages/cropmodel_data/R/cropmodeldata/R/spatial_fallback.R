# Native twin of the optional land-mask-constrained provider wrapper.
fallback_policy_key <- function(config) {
  if (!isTRUE(config$input_fallback_enabled)) return("")
  get <- function(key,default) if(is.null(config[[key]])) default else config[[key]]
  mode <- as.character(get("input_fallback_mode","nearest_valid_land"))
  if(!mode %in% c("nearest_valid","nearest_valid_land")) stop("input_fallback_mode must be nearest_valid or nearest_valid_land")
  policy <- list(version="land-v1",land_mask=gsub("\\\\","/",get("input_fallback_land_mask","")),
    max_distance_m=format(as.numeric(get("input_fallback_max_distance_m",500)),scientific=FALSE,trim=TRUE),
    max_candidates=as.character(as.integer(get("input_fallback_max_candidates",10000))),
    within_cell=if(isTRUE(get("input_fallback_within_cell",TRUE))) "true" else "false",
    cell_crs=as.character(get("input_fallback_cell_crs","EPSG:5070")),
    land_values=as.list(format(sort(as.numeric(unlist(get("input_fallback_land_values",list())))),scientific=FALSE,trim=TRUE)))
  if(mode=="nearest_valid") {
    policy$version <- "valid-v1";policy$land_mask <- "";policy$land_values <- list()
    policy$search_step_m <- format(as.numeric(get("input_fallback_search_step_m",50)),scientific=FALSE,trim=TRUE)
  }
  fraction <- as.numeric(get("input_fallback_resolution_fraction",0))
  if(!is.finite(fraction) || fraction<0 || fraction>0.5) stop("Fallback resolution fraction must be between 0 and 0.5")
  if(fraction>0) {
    policy$radius_version <- "relative-v1"
    policy$resolution_fraction <- sprintf("%g",fraction)
    policy$resolution_m <- sprintf("%g",as.numeric(get("input_fallback_resolution_m",get("grid_spacing_meters",0))))
  }
  paste0("f",substr(digest::digest(as.character(jsonlite::toJSON(policy,auto_unbox=TRUE)),algo="sha256",serialize=FALSE),1,8))
}

provider_outcomes <- function(output_dir) {
  path <- file.path(output_dir, "download_outcomes.log")
  out <- list()
  if (file.exists(path)) for (line in readLines(path, warn = FALSE)) {
    value <- tryCatch(jsonlite::fromJSON(line), error = function(e) NULL)
    if (!is.null(value$point_id)) out[[as.character(value$point_id)]] <- value
  }
  out
}

record_provider_outcome <- function(output_dir, point_id, status, reason = "") {
  dir.create(output_dir, recursive = TRUE, showWarnings = FALSE)
  cat(as.character(jsonlite::toJSON(list(point_id = as.character(point_id), status = status,
                                      reason = as.character(reason)), auto_unbox = TRUE)), "\n",
      file = file.path(output_dir, "download_outcomes.log"), append = TRUE, sep = "")
}

classify_provider_error <- function(error) {
  text <- if (inherits(error, "condition")) conditionMessage(error) else as.character(error)
  if (grepl("connection|connect to|timeout|timed out|resolve host|429|50[234]|unreachable", text, ignore.case = TRUE)) return("retryable")
  if (grepl("outside .*?(spatial coverage|grid|extent)|outside (coverage|bounds)|no usable soil data for any point \\(all coordinates returned null\\)|no usable POLARIS data for any point|no soil|no layers|missing soil predictor|no.?data|fully masked|all.*?masked", text, ignore.case = TRUE)) return("no_data")
  "retryable"
}

nearest_land_candidates <- function(longitude, latitude, land_mask, land_values,
                                    max_distance_m = 500, cell_size_m = NULL,
                                    cell_crs = "EPSG:5070", cell_center = NULL,
                                    max_candidates = 10000L) {
  if (!length(land_mask) || !nzchar(land_mask) || !length(land_values))
    stop("Spatial fallback requires an explicit land mask and land class values")
  if (!is.finite(max_distance_m) || max_distance_m <= 0 || !is.finite(max_candidates) ||
      max_candidates < 1 || max_candidates > 10000)
    stop("Fallback radius must be positive and finite; candidate limit must be 1..10000")
  r <- terra::rast(land_mask)[[1]]
  if (!nzchar(terra::crs(r))) stop("Fallback land mask has no CRS")
  origin <- sf::st_as_sf(data.frame(x = longitude, y = latitude), coords = c("x", "y"), crs = 4326)
  # Local equidistant CRS bounds the search in metres at any latitude.
  local_crs <- sprintf("+proj=aeqd +lat_0=%.10f +lon_0=%.10f +datum=WGS84 +units=m", latitude, longitude)
  box <- sf::st_buffer(sf::st_transform(origin, local_crs), max_distance_m * 1.01)
  box <- sf::st_transform(box, terra::crs(r))
  extent <- terra::ext(terra::vect(box))
  if (!is.null(cell_size_m)) {
    if (!is.finite(cell_size_m) || cell_size_m <= 0) stop("Fallback cell size must be positive and finite")
    if (is.null(cell_center)) cell_center <- c(longitude, latitude)
    centre_pt <- sf::st_as_sf(data.frame(x = cell_center[1], y = cell_center[2]), coords = c("x", "y"), crs = 4326)
    cxy <- sf::st_coordinates(sf::st_transform(centre_pt, cell_crs))
    cx0 <- as.numeric(cxy[1, 1])
    cy0 <- as.numeric(cxy[1, 2])
    half <- cell_size_m / 2
    cell_poly <- sf::st_as_sfc(sf::st_bbox(c(xmin = cx0 - half, ymin = cy0 - half,
                                             xmax = cx0 + half, ymax = cy0 + half),
                                           crs = sf::st_crs(cell_crs)))
    cell_box <- sf::st_transform(cell_poly, terra::crs(r))
    extent <- terra::intersect(extent, terra::ext(terra::vect(cell_box)))
    if (is.null(extent)) return(data.frame(longitude = numeric(), latitude = numeric(), distance_m = numeric()))
  }
  clipped <- tryCatch(terra::crop(r, extent, snap = "out"), error = function(e) NULL)
  empty <- data.frame(longitude = numeric(), latitude = numeric(), distance_m = numeric())
  if (is.null(clipped)) return(empty)
  if (terra::ncell(clipped) > 1000000) {
    if (is.null(cell_size_m)) stop("Fallback mask window too large; use a coarser mask or smaller radius")
    fact <- ceiling(sqrt(terra::ncell(clipped) / 1000000))
    target <- terra::rast(clipped)
    terra::res(target) <- terra::res(clipped) * fact
    clipped <- terra::resample(clipped, target, method = "near")
  }
  cells <- which(terra::values(clipped, mat = FALSE) %in% land_values)
  if (!length(cells)) return(empty)
  xy <- terra::xyFromCell(clipped, cells)
  pts <- sf::st_as_sf(data.frame(x = xy[,1], y = xy[,2]), coords = c("x", "y"), crs = terra::crs(r))
  wgs <- sf::st_transform(pts, 4326)
  coords <- sf::st_coordinates(wgs)
  # Equidistant projected distance is the geodesic radial distance.
  metric <- sf::st_coordinates(sf::st_transform(wgs, local_crs))
  distances <- sqrt(rowSums(metric^2))
  keep <- is.finite(distances) & distances <= max_distance_m + 1e-6 & distances > 1e-6
  if (!is.null(cell_size_m)) {
    if (!is.finite(cell_size_m) || cell_size_m <= 0) stop("Fallback cell size must be positive and finite")
    if (is.null(cell_center)) cell_center <- c(longitude, latitude)
    centre <- sf::st_as_sf(data.frame(x = cell_center[1], y = cell_center[2]), coords = c("x", "y"), crs = 4326)
    centre_xy <- sf::st_coordinates(sf::st_transform(centre, cell_crs))
    cell_xy <- sf::st_coordinates(sf::st_transform(wgs, cell_crs))
    keep <- keep & abs(cell_xy[,1] - centre_xy[1,1]) <= cell_size_m/2 &
      abs(cell_xy[,2] - centre_xy[1,2]) <= cell_size_m/2
  }
  ans <- data.frame(longitude = coords[keep,1], latitude = coords[keep,2], distance_m = distances[keep])
  ans <- ans[order(ans$distance_m, ans$latitude, ans$longitude), , drop = FALSE]
  head(ans, max_candidates)
}

nearest_input_candidates <- function(longitude,latitude,max_distance_m=500,
                                     search_step_m=50,cell_size_m=NULL,
                                     cell_crs="EPSG:5070",cell_center=NULL,max_candidates=10000L,adaptive=FALSE) {
  if(!is.finite(max_distance_m) || max_distance_m<=0 || !is.finite(max_candidates) || max_candidates<1 || max_candidates>10000)
    stop("Fallback radius must be positive and finite; candidate limit must be 1..10000")
  if(!is.finite(search_step_m) || search_step_m<=0) stop("Fallback search step must be positive and finite")
  lower <- 0; step <- search_step_m; chunks <- list()
  while(lower < max_distance_m) {
    upper <- if(adaptive) min(max_distance_m,step*20) else max_distance_m
    n <- floor(upper/step)
    if((2*n+1)^2>1000000) stop("Fallback search window too large; increase search step or reduce radius")
    g <- expand.grid(x=(-n:n)*step,y=(-n:n)*step)
    d <- sqrt(g$x^2+g$y^2)
    chunks[[length(chunks)+1L]] <- g[d>lower & d<=upper+1e-6,,drop=FALSE]
    lower <- upper;step <- step*2
  }
  grid <- do.call(rbind,chunks);distances <- sqrt(grid$x^2+grid$y^2)
  empty <- data.frame(longitude=numeric(),latitude=numeric(),distance_m=numeric())
  if(!nrow(grid)) return(empty)
  local_crs <- sprintf("+proj=aeqd +lat_0=%.10f +lon_0=%.10f +datum=WGS84 +units=m",latitude,longitude)
  wgs <- sf::st_transform(sf::st_as_sf(grid,coords=c("x","y"),crs=local_crs),4326)
  xy <- sf::st_coordinates(wgs);keep<-rep(TRUE,nrow(grid))
  if(!is.null(cell_size_m)) {
    if(!is.finite(cell_size_m) || cell_size_m<=0) stop("Fallback cell size must be positive and finite")
    if(is.null(cell_center)) cell_center<-c(longitude,latitude)
    centre <- sf::st_as_sf(data.frame(x=cell_center[1],y=cell_center[2]),coords=c("x","y"),crs=4326)
    centre_xy <- sf::st_coordinates(sf::st_transform(centre,cell_crs))
    cell_xy <- sf::st_coordinates(sf::st_transform(wgs,cell_crs))
    keep <- abs(cell_xy[,1]-centre_xy[1,1])<=cell_size_m/2 & abs(cell_xy[,2]-centre_xy[1,2])<=cell_size_m/2
  }
  ans <- data.frame(longitude=xy[keep,1],latitude=xy[keep,2],distance_m=distances[keep])
  head(ans[order(ans$distance_m,ans$latitude,ans$longitude),,drop=FALSE],max_candidates)
}

spatial_fallback_provider <- function(processor, options = list()) {
  # Freeze loop expressions before returning the closure.
  force(processor)
  settings <- options
  force(settings)
  function(...) {
    args <- list(...)
    if (!isTRUE(settings$enabled) && !isTRUE(settings$record_provenance)) return(do.call(processor, args))
    # Bind evaluated arguments, independent of the wrapper's sys.call() head.
    # Placeholders avoid evaluating user data again (including language objects).
    placeholders <- lapply(seq_along(args),function(i) as.name(paste0(".fallback_arg_",i)))
    names(placeholders) <- names(args)
    matched <- match.call(definition=processor,call=as.call(c(list(quote(processor)),placeholders)),expand.dots=TRUE)
    values <- lapply(as.list(matched)[-1],function(value) args[[as.integer(sub("^.fallback_arg_","",as.character(value)))]])
    for (key in setdiff(names(formals(processor)), names(values))) {
      # Inspect the one-element pairlist before accessing a missing formal.
      if(key == "..." || identical(formals(processor)[key],setNames(alist(value=),key))) next
      values[[key]] <- eval(formals(processor)[[key]],envir=list2env(values,parent=environment(processor)))
    }
    point_key <- intersect(c("shapefile", "gridfile", "grid_points"), names(values))[1]
    output_key <- intersect(c("output_dir", "output_sol_dir", "output_dir_individual"), names(values))[1]
    if (is.na(point_key) || is.na(output_key) || !output_key %in% names(values)) stop("Unsupported provider point/output contract")
    mode <- if(is.null(settings$mode)) "nearest_valid_land" else settings$mode
    if(!mode %in% c("nearest_valid","nearest_valid_land")) stop("Fallback mode must be nearest_valid or nearest_valid_land")
    if(isTRUE(settings$enabled) && mode=="nearest_valid_land" && (!length(settings$land_mask) || !nzchar(settings$land_mask) || !length(settings$land_values)))
      stop("Enable land fallback only with an explicit land mask and land class values")
    grid <- values[[point_key]]; output <- values[[output_key]]
    if(!is.character(output) || length(output)!=1L || is.na(output) || !nzchar(output)) stop("Provider output directory must be one non-empty path")
    id_col <- values$id_col; soil <- output_key != "output_dir"
    extension <- if (soil) ".SOL" else ".WTH"
    allow_inv <- isTRUE(settings$allow_temperature_inversion)
    valid <- function(path) {
      if (soil) is.null(soil_file_issue(path)) else is_wth_valid(path,
        start_year = values$start_year, end_year = values$end_year,
        required_columns = c("SRAD", "TMAX", "TMIN", "RAIN"),
        allow_temperature_inversion = allow_inv)
    }
    cached_before <- setNames(vapply(as.character(grid[[id_col]]),function(id) valid(file.path(output,paste0(id,extension))),logical(1)),as.character(grid[[id_col]]))
    logs <- if (is.character(output) && length(output) == 1L && dir.exists(output)) list.files(output, pattern="\\.log$", full.names=TRUE) else character(0)
    offsets <- setNames(lapply(logs,function(path) length(readLines(path,warn=FALSE))),logs)
    service_failure <- function(directory, previous=list()) {
      if (!is.character(directory) || length(directory) != 1L || !dir.exists(directory)) return("")
      for (path in list.files(directory,pattern="\\.log$",full.names=TRUE)) {
        lines <- readLines(path,warn=FALSE); start <- previous[[path]]
        if (is.null(start) || start > length(lines)) start <- 0L
        text <- paste(tail(lines,max(0,length(lines)-start)),collapse="\n")
        if (grepl("connection|connectivity|unreachable|timeout|timed out|resolve host|\\b(429|50[234]|401|403)\\b.{0,20}(HTTP|Error|status)|HTTP[^\\n]{0,30}\\b(429|50[234]|401|403)\\b|authentication|credentials|API.?key|unauthori[sz]ed|forbidden|licen[cs]e|TIFFFillStrip|IReadBlock|ReadEncodedStrip",text,ignore.case=TRUE)) return(text)
      }
      ""
    }
    for(pid in as.character(grid[[id_col]])) record_provider_outcome(output,pid,"attempting")
    result <- tryCatch(do.call(processor, args), error = function(e) {
      if (classify_provider_error(e) != "no_data") stop(e)
      NULL
    })
    if (!soil && is.function(settings$repair)) settings$repair(output, as.character(grid[[id_col]]))
    outcomes <- provider_outcomes(output)
    failure <- service_failure(output, offsets)
    wgs <- if (inherits(grid, "sf")) sf::st_transform(grid, 4326) else grid
    for (i in seq_len(nrow(grid))) {
      pid <- as.character(grid[[id_col]][i]); target <- file.path(output, paste0(pid, extension))
      if (inherits(wgs, "sf")) requested <- sf::st_coordinates(wgs[i,])[1,] else
        requested <- c(wgs[[if(is.null(values$lon_col)) values$long_col else values$lon_col]][i], wgs[[values$lat_col]][i])
      provenance <- function(status,sampled=NULL,distance=NULL,fallback=NULL,reason="") {
        write_sampling_record(output,pid,extension,provider=if(is.null(settings$provider_name)) "point_provider" else settings$provider_name,
          requested=requested,sampled=sampled,distance=distance,fallback=fallback,status=status,reason=reason,
          cell_id=if("cell_id" %in% names(wgs)) as.character(wgs$cell_id[i]) else pid,
          sampling_method=if("samp_meth" %in% names(wgs)) as.character(wgs$samp_meth[i]) else NULL)
      }
      if (valid(target)) {
        if(is.null(read_sampling_record(output,pid,extension))) {
          if(cached_before[[pid]]) provenance("cached_unknown") else provenance("success",requested,0,FALSE)
        }
        record_provider_outcome(output, pid, "success"); next
      }
      provenance("missing",reason="No complete valid input")
      if (nzchar(failure) && !isTRUE(outcomes[[pid]]$status %in% c("no_data", "outside_coverage"))) { record_provider_outcome(output, pid, "retryable",failure); provenance("retryable",reason=failure); next }
      if (identical(outcomes[[pid]]$status, "retryable")) { provenance("retryable",reason=outcomes[[pid]]$reason); next }
      if (inherits(wgs, "sf")) xy <- sf::st_coordinates(wgs[i,])[1,] else
        xy <- c(wgs[[if(is.null(values$lon_col)) values$long_col else values$lon_col]][i], wgs[[values$lat_col]][i])
      if(!isTRUE(settings$enabled)) next
      centre <- if (all(c("orig_lon", "orig_lat") %in% names(wgs))) c(wgs$orig_lon[i], wgs$orig_lat[i]) else xy
      fraction <- if(is.null(settings$resolution_fraction)) 0 else as.numeric(settings$resolution_fraction)
      resolution <- if(is.null(settings$resolution_m)) 0 else as.numeric(settings$resolution_m)
      if(!is.finite(fraction) || fraction<0 || fraction>0.5 || !is.finite(resolution) || resolution<0) stop("Invalid fallback resolution or fraction")
      radius <- if(fraction>0 && resolution>0) fraction*resolution else if(is.null(settings$max_distance_m)) 500 else settings$max_distance_m
      within_cell <- isTRUE(if (is.null(settings$within_cell)) TRUE else settings$within_cell)
      cell_size <- settings$cell_size_m
      if (is.null(cell_size) && within_cell) {
        if (resolution > 0) {
          cell_size <- resolution
        } else if ("SAMP_M" %in% names(wgs) && is.finite(suppressWarnings(as.numeric(wgs$SAMP_M[i]))) && as.numeric(wgs$SAMP_M[i]) > 0) {
          cell_size <- as.numeric(wgs$SAMP_M[i])
        }
      }
      common <- list(longitude=xy[1],latitude=xy[2],
        max_distance_m=radius,
        cell_size_m=cell_size,cell_crs=if(is.null(settings$cell_crs)) "EPSG:5070" else settings$cell_crs,
        cell_center=centre,max_candidates=if(is.null(settings$max_candidates)) 10000L else settings$max_candidates)
      candidates <- if(mode=="nearest_valid_land") do.call(nearest_land_candidates,c(common,list(land_mask=settings$land_mask,land_values=settings$land_values))) else
        do.call(nearest_input_candidates,c(common,list(search_step_m=if(is.null(settings$search_step_m)) 50 else settings$search_step_m,adaptive=fraction>0)))
      candidates <- constrain_sampling_candidates(candidates,pid,settings)
      for (j in seq_len(nrow(candidates))) {
        lon <- candidates$longitude[j]; lat <- candidates$latitude[j]
        trial <- grid[i,,drop=FALSE]
        if (inherits(trial, "sf")) {
          geom <- sf::st_sfc(sf::st_point(c(lon, lat)), crs = 4326)
          sf::st_geometry(trial) <- sf::st_transform(geom, sf::st_crs(grid))
        }
        for (key in intersect(unique(c(values$lon_col, values$long_col, "LONG", "longitude", "lon")), names(trial))) trial[[key]] <- lon
        for (key in intersect(unique(c(values$lat_col, "LAT", "latitude", "lat")), names(trial))) trial[[key]] <- lat
        dir.create(output, recursive = TRUE, showWarnings = FALSE)
        stage <- tempfile(".fallback-", tmpdir = output); dir.create(stage)
        call <- values; call[[point_key]] <- trial; call[[output_key]] <- stage
        mapping_keys <- intersect(c("soilfile_csv_path", "output_csv_path", "soilfile_csv", "output_dir_csv"), names(call))
        for (key in mapping_keys) call[[key]] <- file.path(stage, "mapping.csv")
        if ("log_file" %in% names(call)) call$log_file <- file.path(stage, "errors.log")
        for (key in intersect(c("n_cores", "cores"), names(call))) call[[key]] <- 1L
        error <- tryCatch({do.call(processor, call); NULL}, error = function(e) e)
        if (!is.null(error) && classify_provider_error(error) != "no_data") {
          record_provider_outcome(output, pid, "retryable", conditionMessage(error)); unlink(stage, recursive = TRUE); break
        }
        if (!soil && is.function(settings$repair)) settings$repair(stage, pid)
        sampled <- file.path(stage, paste0(pid, extension))
        if (!valid(sampled)) {
          trial_outcome <- provider_outcomes(stage)[[pid]]
          failure <- service_failure(stage)
          unlink(stage, recursive = TRUE)
          if (nzchar(failure)) { record_provider_outcome(output,pid,"retryable",failure); break }
          if (identical(trial_outcome$status, "retryable")) {
            record_provider_outcome(output, pid, "retryable", trial_outcome$reason); break
          }
          next
        }
        for (key in mapping_keys) if (file.exists(call[[key]])) {
          mapped <- read.csv(call[[key]], colClasses = setNames(rep("character",length(unique(c(id_col,"ID")))),unique(c(id_col,"ID"))))
          mapping_id <- if (id_col %in% names(mapped)) id_col else "ID"
          destination <- values[[key]]
          if (file.exists(destination)) {
            previous <- read.csv(destination, colClasses = setNames(rep("character",length(unique(c(id_col,"ID")))),unique(c(id_col,"ID"))))
            previous <- previous[as.character(previous[[mapping_id]]) != pid,,drop=FALSE]
            mapped <- dplyr::bind_rows(previous, mapped)
          }
          tmp <- tempfile(".mapping-", tmpdir = dirname(destination))
          write.csv(mapped, tmp, row.names = FALSE)
          if (!file.rename(tmp, destination)) stop("Could not publish fallback mapping")
        }
        if (!file.rename(sampled, target)) stop("Could not publish fallback input")
        provenance("success",c(lon,lat),candidates$distance_m[j],TRUE,"missing_or_invalid_input")
        text <- sprintf("[sampling fallback] point %s: (%.7f,%.7f) -> (%.7f,%.7f); %.2f m; complete valid input",
                        pid, xy[2], xy[1], lat, lon, candidates$distance_m[j])
        message(text)
        if (length(settings$log_file) && nzchar(settings$log_file)) {
          dir.create(dirname(settings$log_file), recursive = TRUE, showWarnings = FALSE)
          cat(text, "\n", file = settings$log_file, append = TRUE)
        }
        record_provider_outcome(output, pid, "success")
        unlink(stage, recursive = TRUE); break
      }
      if(!valid(target)) {
        outcome<-provider_outcomes(output)[[pid]]
        status_out <- if(identical(outcome$status,"retryable")) "retryable" else "unresolved"
        reason_out <- if(is.null(outcome$reason)||!nzchar(outcome$reason)) "No tested eligible candidate produced a complete valid input" else outcome$reason
        if (identical(status_out, "unresolved") && isTRUE(outcome$status %in% c("no_data", "outside_coverage"))) {
          record_provider_outcome(output, pid, "outside_coverage", reason_out)
        }
        provenance(status_out, reason=reason_out)
      }
    }
    invisible(result)
  }
}


repair_fallback_weather <- function(directory, ids, config = list()) {
  get <- function(k, default) if (is.null(config[[k]])) default else config[[k]]
  common <- list(weather_dir=directory, ids=ids,
    max_gap_days=get("weather_repair_max_gap_days",3),
    window_days=get("weather_repair_window_days",2))
  if (isTRUE(config$repair_weather_missing_values))
    do.call(repair_weather_missing_values, c(common, list(variables=unlist(get("weather_repair_variables", c("SRAD","TMAX","TMIN","RAIN","TDEW","RH2M","WIND"))))))
  if (isTRUE(config$repair_weather_date_gaps)) do.call(repair_weather_date_gaps, common)
  if (isTRUE(config$repair_weather_temperature_inversions))
    do.call(repair_weather_temperature_inversions, c(common, list(method=get("weather_repair_inversion_method","neighbor"), max_inversion_c=get("weather_repair_max_inversion_c",2))))
}
