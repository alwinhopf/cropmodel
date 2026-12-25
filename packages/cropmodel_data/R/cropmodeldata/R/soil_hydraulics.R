# Shared hydraulic policy. Saxton & Rawls: doi:10.2136/sssaj2005.0117.
# Legacy floors are compatibility assumptions, not solver requirements.
soil_hydraulic_number <- function(x) {
  if (is.null(x) || !length(x)) return(NA_real_)
  value <- suppressWarnings(as.numeric(as.character(x))[1])
  if (!is.finite(value) || value %in% c(-99, -999, -9999)) NA_real_ else value
}

soil_hydraulic_policy <- function(policy = NULL) {
  if (is.null(policy)) policy <- .cropmodeldata_config_get("soil.hydraulics.policy", "legacy")
  if (!policy %in% c("legacy", "strict")) stop("soil.hydraulics.policy must be legacy or strict")
  policy
}

soil_predictor <- function(value, default, name) {
  value <- soil_hydraulic_number(value)
  if (is.finite(value)) return(value)
  if (.cropmodeldata_config_get("soil.hydraulics.missing_predictors", "error") != "legacy")
    stop("Missing soil predictor ", name, "; supply data or explicitly enable legacy input defaults")
  warning("Legacy soil assumption: ", name, "=", default, "; not an observation")
  as.numeric(default)
}

soil_water_fraction <- function(value, units = "fraction", basis = "whole_soil", coarse_fragments_pct = 0, bulk_density = NULL) {
  if (!units %in% c("fraction", "percent", "cm3/dm3", "gravimetric_percent")) stop("Unsupported hydraulic units: ", units)
  if (!basis %in% c("whole_soil", "fine_earth")) stop("Unknown hydraulic volume basis: ", basis)
  value <- soil_hydraulic_number(value)
  if (!is.finite(value)) return(NA_real_)
  if (units == "gravimetric_percent") {
    bd <- soil_hydraulic_number(bulk_density)
    if (!is.finite(bd) || bd <= 0 || bd > 3) stop("Gravimetric retention requires compatible positive bulk density")
    value <- value / 100 * bd
  } else value <- value / c(fraction = 1, percent = 100, `cm3/dm3` = 1000)[[units]]
  if (value < 0 || value > 1) stop("Water content outside [0,1] after unit conversion")
  if (basis == "fine_earth") {
    cf <- soil_hydraulic_number(coarse_fragments_pct)
    if (!is.finite(cf) || cf < 0 || cf >= 100) stop("Fine-earth conversion requires coarse-fragment volume percent in [0,100)")
    value <- value * (1 - cf/100)
  }
  value
}

soil_vg_theta <- function(suction_kpa, theta_r, theta_s, alpha, n, alpha_units = "kPa^-1") {
  if (!alpha_units %in% c("kPa^-1", "cm^-1")) stop("Declare alpha_units as kPa^-1 or cm^-1")
  x <- vapply(list(suction_kpa, theta_r, theta_s, alpha, n), soil_hydraulic_number, numeric(1))
  if (any(!is.finite(x)) || x[1] < 0 || x[2] < 0 || x[2] >= x[3] || x[3] > 1 || x[4] <= 0 || x[5] <= 1) return(NA_real_)
  head <- x[1] * if (alpha_units == "kPa^-1") 1 else 100000/(1000*9.80665)
  z <- if (head == 0) -Inf else x[5] * (log(x[4]) + log(head))
  softplus <- max(0, z) + log1p(exp(-abs(z)))
  x[2] + (x[3]-x[2]) * exp(-(1-1/x[5])*softplus)
}

soil_saxton_rawls <- function(sand_pct, clay_pct, om_pct, policy = NULL, coefficient = "published") {
  x <- vapply(list(sand_pct, clay_pct, om_pct), soil_hydraulic_number, numeric(1))
  if (any(!is.finite(x)) || any(x < 0 | x > 100) || sum(x[1:2]) > 100.000001)
    stop("Saxton-Rawls requires finite valid sand, clay and OM percent")
  if (!coefficient %in% c("published", "alderman_legacy")) stop("Unknown Saxton-Rawls coefficient variant")
  policy <- soil_hydraulic_policy(policy)
  S <- x[1]/100; C <- x[2]/100; OM <- x[3]
  if (OM > 8 || x[2] > 60) warning("Saxton-Rawls outside development domain (OM>8% or clay>60%); validate locally")
  t15 <- -.024*S + .487*C + .006*OM + .005*S*OM - .013*C*OM + .068*S*C + .031
  ll <- 1.14*t15 - .02
  coef <- if (coefficient == "published") -.027 else -.013
  t33 <- -.251*S + .195*C + .011*OM + .006*S*OM + coef*C*OM + .452*S*C + .299
  dul <- t33 + 1.283*t33*t33 - .374*t33 - .015
  ts <- .278*S + .034*C + .022*OM - .018*S*OM - .027*C*OM - .584*S*C + .078
  if (policy == "legacy") { ll <- max(ll, .02); dul <- max(dul, ll+.04) }
  list(SLLL = ll, SDUL = dul, SSAT = dul + 1.636*ts - .107 - .097*S + .043)
}

# Pore volume fraction 1 - BD/2.65 (the particle density DSSAT uses), or NA
# without a usable density.
soil_pore_space <- function(bulk_density) {
  density <- soil_hydraulic_number(bulk_density)
  if (is.finite(density) && density > 0 && density < 2.65) 1 - density/2.65 else NA_real_
}

# Limit Saxton-Rawls estimates to the pore space of the layer's own density.
# The regression assumes a soil at its normal density. In a denser layer,
# saturation is 1 - BD/2.65 and the 33-kPa content falls by 0.2 of the change in
# saturation (Saxton & Rawls 2006, density adjustment). Estimates are never
# raised, and an unknown density leaves them unchanged.
soil_density_limited <- function(estimates, bulk_density) {
  pores <- soil_pore_space(bulk_density)
  excess <- estimates$SSAT - pores
  if (is.na(excess) || excess <= 0) return(estimates)
  estimates$SDUL <- estimates$SDUL - .2*excess
  estimates$SSAT <- pores
  estimates
}

soil_validate_limits <- function(values) {
  v <- vapply(values[c("SLLL", "SDUL", "SSAT")], soil_hydraulic_number, numeric(1))
  if (any(!is.finite(v)) || !(0 < v[1] && v[1] < v[2] && v[2] < v[3] && v[3] <= 1))
    stop("Unresolved/conflicting soil hydraulics: require 0 < SLLL < SDUL < SSAT <= 1")
  invisible(values)
}

soil_adjust_limits <- function(values, policy = NULL, ll_floor = .02, sat_gap = .04) {
  out <- lapply(values[c("SLLL", "SDUL", "SSAT")], soil_hydraulic_number)
  if (any(!is.finite(unlist(out)))) stop("Missing hydraulic limits cannot be repaired by numerical floors")
  if (soil_hydraulic_policy(policy) == "legacy") {
    out$SLLL <- max(out$SLLL, ll_floor)
    out$SDUL <- max(out$SDUL, out$SLLL + .04)
    out$SSAT <- max(out$SSAT, out$SDUL + sat_gap)
  }
  soil_validate_limits(out)
  out
}

soil_curve_limits <- function(theta_r, theta_s, alpha, n, sand = NULL, clay = NULL, om_pct = NULL, policy = NULL) {
  raw <- list(SLLL = soil_vg_theta(1500, theta_r, theta_s, alpha, n), SDUL = soil_vg_theta(33, theta_r, theta_s, alpha, n), SSAT = soil_hydraulic_number(theta_s))
  methods <- as.list(setNames(rep("POLARIS_van_genuchten", 3), names(raw)))
  if (any(!is.finite(unlist(raw)))) {
    est <- soil_saxton_rawls(sand, clay, om_pct, policy = "strict")
    for (field in names(raw)) if (!is.finite(raw[[field]])) { raw[[field]] <- est[[field]]; methods[[field]] <- "saxton_rawls_2006" }
  }
  out <- soil_adjust_limits(raw, policy)
  record <- list(schema = 1, policy = soil_hydraulic_policy(policy), methods = methods, raw_limits = raw, adjusted_limits = out,
    alpha_units = "kPa^-1", dul_kpa = 33, ll_kpa = 1500, basis = "source_native", head_convention = "rho1000_g9.80665")
  out$hydraulic_provenance <- as.character(jsonlite::toJSON(record, auto_unbox = TRUE, digits = 16, na = "null"))
  out
}

soil_resolve_layer <- function(row, policy = NULL, supplied_units = "fraction", supplied_basis = "whole_soil") {
  policy <- soil_hydraulic_policy(policy)
  ptf <- row$ptf_method
  if (is.null(ptf)) ptf <- .cropmodeldata_config_get("soil.hydraulics.ptf", "saxton_rawls")
  if (is.na(ptf)) ptf <- "saxton_rawls"
  if (!ptf %in% c("saxton_rawls", "rosetta", "euptfv2")) stop("Unknown soil.hydraulics.ptf")
  if (ptf != "saxton_rawls") {
    if (is.null(row$hydraulic_units)) row$hydraulic_units <- supplied_units
    if (is.null(row$hydraulic_basis)) row$hydraulic_basis <- supplied_basis
    result <- fill_soil_hydraulics(as.data.frame(row), method=ptf, policy=policy)
    return(as.list(result[1, c("SLLL", "SDUL", "SSAT", "hydraulic_provenance")]))
  }
  pick <- function(key, default) {
    value <- row[[key]]
    if (is.null(value) || !length(value) || is.na(value)) default else value
  }
  cf <- if ("cfvo" %in% names(row)) row$cfvo else 0
  dul_kpa <- soil_hydraulic_number(if ("dul_kpa" %in% names(row)) row$dul_kpa else 33)
  if (!is.finite(dul_kpa) || !dul_kpa %in% c(10, 33)) stop("dul_kpa must be explicitly 10 or 33")
  fields <- c("SLLL", "SDUL", "SSAT"); out <- records <- list()
  for (field in fields) {
    value <- soil_hydraulic_number(row[[field]])
    units <- pick(paste0(field, "_units"), pick("hydraulic_units", supplied_units))
    basis <- pick(paste0(field, "_basis"), pick("hydraulic_basis", supplied_basis))
    out[[field]] <- soil_water_fraction(value, units, basis, cf, row$bdod)
    records[[field]] <- list(method = "supplied", input_method = pick(paste0(field,"_method"),pick("hydraulic_method","unspecified")), input_value = value, units = units, input_basis = basis)
  }
  for (field in c("SLLL", "SDUL")) {
    prop <- if (field == "SLLL") "wv1500" else if (dul_kpa == 10) "wv0010" else "wv0033"
    if (!is.finite(out[[field]]) && is.finite(soil_hydraulic_number(row[[prop]]))) {
      basis <- pick("retention_basis", "unknown")
      if (!basis %in% c("fine_earth", "whole_soil")) stop("Mapped retention requires explicit retention_basis")
      out[[field]] <- soil_water_fraction(row[[prop]], "cm3/dm3", basis, cf)
      records[[field]] <- list(method = "SoilGrids_mapped", property = prop, input_value = soil_hydraulic_number(row[[prop]]), units = "cm3/dm3", input_basis = basis)
    }
  }
  missing <- fields[!vapply(out, is.finite, logical(1))]
  if (length(missing)) {
    if ("SDUL" %in% missing && dul_kpa != 33) stop("Saxton-Rawls supplies 33-kPa DUL, not 10-kPa DUL")
    om <- soil_hydraulic_number(row$soc_pct) * 1.724
    raw <- soil_saxton_rawls(row$sand, row$clay, om, policy = "strict")
    normal <- if (policy == "legacy") soil_saxton_rawls(row$sand, row$clay, om, policy = policy) else raw
    # A supplied saturation already states the pore space, so leave SDUL alone then.
    est <- if ("SSAT" %in% missing) soil_density_limited(normal, row$bdod) else normal
    for (field in missing) {
      out[[field]] <- soil_water_fraction(est[[field]], "fraction", "fine_earth", cf)
      records[[field]] <- list(method = "saxton_rawls_2006", coefficient = "published", input_basis = "fine_earth",
        raw_estimate = raw[[field]], policy_estimate = est[[field]], sand_pct = soil_hydraulic_number(row$sand),
        clay_pct = soil_hydraulic_number(row$clay), om_pct = om, oc_to_om = 1.724,
        outside_domain = om > 8 || soil_hydraulic_number(row$clay) > 60 ||
          (is.finite(soil_hydraulic_number(row$bdod)) && (soil_hydraulic_number(row$bdod) < 1 || soil_hydraulic_number(row$bdod) > 1.8)), coarse_fragments_pct = soil_hydraulic_number(cf))
    }
    if (est$SSAT < normal$SSAT) {
      if (policy == "legacy") {
        # Supplied field capacity can reach the pore space. Keep the library's
        # 0.04 gaps then, but never exceed the plain estimate.
        if ("SDUL" %in% missing) out$SDUL <- max(out$SDUL, out$SLLL + .04)
        out$SSAT <- min(soil_water_fraction(normal$SSAT, "fraction", "fine_earth", cf), max(out$SSAT, out$SDUL + .04))
      }
      records$SSAT$bulk_density <- soil_hydraulic_number(row$bdod)
      records$SSAT$pore_space <- est$SSAT
    }
  }
  soil_validate_limits(out)
  for (field in fields) { records[[field]]$value <- out[[field]]; records[[field]]$output_basis <- "whole_soil" }
  assumptions <- list("nonporous coarse fragments")
  if (!"cfvo" %in% names(row)) assumptions <- c(assumptions,list("coarse-fragment volume not supplied: assumed zero"))
  records <- c(records, list(schema = 1, policy = policy, dul_kpa = dul_kpa, ll_kpa = 1500,
    head_convention = "rho1000_g9.80665", assumptions = assumptions))
  out$hydraulic_provenance <- as.character(jsonlite::toJSON(records, auto_unbox = TRUE, na = "null", digits = 16))
  out
}

soil_resolve_frame <- function(df, policy = NULL) {
  methods <- if ("ptf_method" %in% names(df)) as.character(df$ptf_method) else
    rep(.cropmodeldata_config_get("soil.hydraulics.ptf", "saxton_rawls"),nrow(df))
  methods[is.na(methods)] <- "saxton_rawls"
  if (any(methods != "saxton_rawls")) {
    df$ptf_method <- methods
    return(fill_soil_hydraulics(df,method=NULL,policy=soil_hydraulic_policy(policy)))
  }
  results <- lapply(seq_len(nrow(df)), function(i) {
    row <- as.list(df[i, , drop = FALSE])
    tryCatch(soil_resolve_layer(row, policy), error=function(e) {
      fields <- intersect(c("sand","clay","soc_pct","cfvo"),names(row))
      missing <- fields[!vapply(row[fields],function(v) is.finite(soil_hydraulic_number(v)),logical(1))]
      detail <- paste(sprintf("%s at %g cm",missing,soil_hydraulic_number(row$depth_bottom)),collapse=", ")
      stop(if (nzchar(detail)) paste0(detail,": ") else "",conditionMessage(e),call.=FALSE)
    })
  })
  for (field in c("SLLL", "SDUL", "SSAT")) df[[field]] <- vapply(results, `[[`, numeric(1), field)
  df$hydraulic_provenance <- vapply(results, `[[`, character(1), "hydraulic_provenance")
  df
}

soil_retention_mean <- function(values, weights) {
  relevant <- is.finite(weights) & weights > 0
  good <- is.finite(values) & values > 0 & values <= 100
  if (!any(relevant) || !all(good[relevant])) return(NA_real_)
  sum(values[relevant]*weights[relevant])/sum(weights[relevant])
}

soil_usda_hydraulics <- function(df) {
  rows <- lapply(seq_len(nrow(df)), function(i) {
    row <- df[i, , drop = FALSE]
    for (field in c("sand_pct", "clay_pct", "om_pct", "bulk_density")) {
      default <- c(sand_pct=40,clay_pct=20,om_pct=1,bulk_density=1.4)[[field]]
      row[[field]] <- soil_predictor(row[[field]], default, field)
    }
    tenth <- soil_hydraulic_number(row$wtenthbar_r)
    third <- soil_hydraulic_number(row$wthirdbar_r)
    coarse <- is_coarse_texture(row$sand_pct,100-row$sand_pct-row$clay_pct,row$clay_pct)
    use_tenth <- coarse && is.finite(tenth)
    result <- soil_resolve_layer(list(sand=row$sand_pct, clay=row$clay_pct, soc_pct=row$om_pct/1.724, bdod=row$bulk_density,
      SLLL=soil_hydraulic_number(row$wfifteenbar_r)/100,
      SSAT=soil_hydraulic_number(row$wsatiated_r)/100, SSAT_method="NRCS_wsatiated_r",
      SDUL=if (use_tenth) tenth/100 else third/100, dul_kpa=if (use_tenth) 10 else 33))
    for (field in names(result)) row[[field]] <- result[[field]]
    row$silt_pct <- 100-row$sand_pct-row$clay_pct
    theta33 <- row$SDUL
    if (use_tenth) theta33 <- if (is.finite(third)) third/100 else
      soil_saxton_rawls(row$sand_pct,row$clay_pct,row$om_pct)$SDUL
    row$SSKS <- .saxton_rawls_ssks(row$SSAT,theta33,row$SLLL,bulk_density=row$bulk_density)
    row
  })
  do.call(rbind, rows)
}

soil_supplied_frame <- function(df, source, policy = NULL) {
  for (i in seq_len(nrow(df))) {
    raw <- lapply(df[i, c("SLLL", "SDUL", "SSAT"), drop = FALSE], soil_hydraulic_number)
    adjusted <- soil_adjust_limits(raw, policy, ll_floor = 0)
    for (field in names(adjusted)) df[[field]][i] <- adjusted[[field]]
    record <- list(schema = 1, source = source, method = "supplied_hydraulic_rasters",
      policy = soil_hydraulic_policy(policy), raw_limits = raw, adjusted_limits = adjusted,
      dul_source = if ("dul_source" %in% names(df)) df$dul_source[i] else "unspecified",
      basis = "source_native", assumptions = list("BD=(1-SAT)*2.65 g/cm3", "nonporous coarse fragments unavailable"))
    df$hydraulic_provenance[i] <- as.character(jsonlite::toJSON(record, auto_unbox = TRUE, digits = 16, na = "null"))
  }
  df
}

soil_alderman_limits <- function(raw, estimates, dul_kpa = 33, policy = NULL) {
  fields <- c("SLLL","SDUL","SSAT"); selected <- methods <- list()
  for (field in fields) {
    observed <- soil_hydraulic_number(raw[[field]])
    selected[[field]] <- if (is.finite(observed)) observed else soil_hydraulic_number(estimates[[field]])
    methods[[field]] <- if (is.finite(observed)) "source_retention_or_density" else "saxton_rawls_alderman_legacy"
  }
  adjusted <- selected
  if (soil_hydraulic_policy(policy) == "legacy") {
    adjusted <- lapply(adjusted, function(v) if (is.finite(v)) min(.95, max(.001, v)) else v)
    if (is.finite(adjusted$SLLL)) adjusted$SLLL <- min(.94, adjusted$SLLL)
    if (is.finite(adjusted$SDUL)) adjusted$SDUL <- min(.98, adjusted$SDUL)
  }
  adjusted <- soil_adjust_limits(adjusted, policy, sat_gap = .02)
  record <- list(schema=1,policy=soil_hydraulic_policy(policy),coefficient="alderman_legacy",clay_om_theta33=-.013,
    oc_to_om=1.72,raw_limits=selected,adjusted_limits=adjusted,methods=methods,dul_kpa=dul_kpa,ll_kpa=1500,basis="whole_soil",
    assumptions=list("nonporous coarse fragments","mineral particle density 2.65 g/cm3 when absent"))
  adjusted$hydraulic_provenance <- as.character(jsonlite::toJSON(record,auto_unbox=TRUE,digits=16,na="null"))
  adjusted
}

soil_alderman_fallback_hydraulics <- function(df) {
  for (i in seq_len(nrow(df))) {
    row <- df[i,,drop=FALSE]
    bd <- soil_predictor(row$bulk_density,1.4,"bulk_density")
    soc <- soil_predictor(row$om_pct,0,"om_pct")/1.724
    estimates <- list(SLLL=soil_ptf_saxton_slll(row$silt_pct,row$clay_pct,soc,bd,0),
      SDUL=soil_ptf_saxton_sdul(row$silt_pct,row$clay_pct,soc,bd,0),
      SSAT=soil_ptf_saxton_ssat(row$silt_pct,row$clay_pct,soc,bd,0))
    result <- soil_alderman_limits(list(),estimates)
    for (field in names(result)) df[[field]][i] <- result[[field]]
    df$bulk_density[i] <- bd; df$om_pct[i] <- soc*1.724
  }
  df
}

soil_alderman_frame <- function(df) {
  df$conductivity_theta33 <- rep(NA_real_, nrow(df))
  for (i in seq_len(nrow(df))) {
    row <- df[i,,drop=FALSE]
    raw <- setNames(lapply(c("SLLL_raw","SDUL_raw","SSAT_raw"),function(k) row[[k]]),c("SLLL","SDUL","SSAT"))
    est <- setNames(lapply(c("SLLL_ptf","SDUL_ptf","SSAT_ptf"),function(k) if (row$bedrock) NA_real_ else row[[k]]),names(raw))
    use_tenth <- isTRUE(is_coarse_texture(row$sandtotal_r,row$silttotal_r,row$claytotal_r)) && is.finite(soil_hydraulic_number(row$wtenthbar_r))
    result <- soil_alderman_limits(raw,est,if (use_tenth) 10 else 33)
    third <- soil_hydraulic_number(row$wthirdbar_r)
    df$conductivity_theta33[i] <- if (use_tenth) {
      if (is.finite(third)) third/100 else row$SDUL_ptf
    } else result$SDUL
    for (field in names(result)) df[[field]][i] <- result[[field]]
  }
  df
}

soil_write_hydraulic_provenance <- function(df, sol_path, source) {
  rows <- lapply(seq_len(nrow(df)), function(i) {
    row <- df[i, , drop = FALSE]
    record <- if ("hydraulic_provenance" %in% names(row) && !is.na(row$hydraulic_provenance))
      jsonlite::fromJSON(row$hydraulic_provenance, simplifyVector = FALSE) else list(method = "source_adapter", source = source)
    record$depth_bottom_cm <- soil_hydraulic_number(if ("depth_bottom" %in% names(row)) row$depth_bottom else row$SLB)
    record$pre_serialization_limits <- lapply(row[c("SLLL", "SDUL", "SSAT")], soil_hydraulic_number)
    record$written_limits <- lapply(record$pre_serialization_limits,function(v) as.numeric(sprintf("%.3f",v)))
    if (source %in% c("isdasoil","lucas")) {
      record$depth_extrapolation <- if (source == "isdasoil") "below 50 cm" else "below 20 cm"
      record$coarse_fragment_assumption <- "zero; no fragment observations in this adapter"
    }
    if (source == "lucas") record$density_method <- "(1-SAT)*2.65, clipped to 0.9-1.8 g/cm3"
    record
  })
  payload <- list(schema = 1, source = source, sol_sha256 = digest::digest(file = sol_path, algo = "sha256", serialize = FALSE), layers = rows)
  weather_atomic_write(jsonlite::toJSON(payload, auto_unbox = TRUE, na = "null", pretty = TRUE, digits = 16), paste0(sol_path, ".hydraulics.json"))
}

# Saxton & Rawls (2006), equations 19/22, with rock VOLUME fraction.
soil_saxton_conductivity <- function(theta_s, theta_33, theta_1500, coarse_fraction=0) {
  mapply(function(sat, dul, ll, cf) {
    cf <- soil_hydraulic_number(cf)
    if (!is.finite(cf) || cf < 0 || cf >= 1) stop("Coarse-fragment volume fraction must be in [0,1)")
    limits <- vapply(c(sat,dul,ll),soil_hydraulic_number,numeric(1))/(1-cf)
    sat <- limits[1]; dul <- limits[2]; ll <- limits[3]
    if (!all(is.finite(limits)) || !(0 < ll && ll < dul && dul < sat && sat <= 1))
      stop("Conductivity estimation requires ordered fine-earth hydraulic limits in (0,1]")
    slope <- log(dul/ll)/log(1500/33)
    ks <- 1930*(sat-dul)^(3-slope)
    min(999,max(.001,ks*(1-cf)/(1+cf/2)/10))
  },theta_s,theta_33,theta_1500,coarse_fraction)
}

soil_alderman_conductivity <- function(ksat, bedrock, sat, dul, ll, cf) {
  mapply(function(k,b,s,d,l,c) {
    k <- soil_hydraulic_number(k)
    if ((b && !is.finite(k)) || (is.finite(k) && k < .001/.36)) return(.001)
    if (is.finite(k)) return(k*.36)
    soil_saxton_conductivity(s,d,l,c)
  },ksat,bedrock,sat,dul,ll,cf)
}
