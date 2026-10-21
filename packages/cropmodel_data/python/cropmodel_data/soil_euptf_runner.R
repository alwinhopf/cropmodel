# Native authors' euptf2 models; JSON files keep package console output separate.
args <- commandArgs(trailingOnly=TRUE)
extra <- Sys.getenv("CROPMODEL_EUPTF_R_LIBRARY", "")
if (nzchar(extra)) .libPaths(c(extra, .libPaths()))
if (!requireNamespace("euptf2", quietly=TRUE)) stop("Install optional euptf2; see SOIL_PTF_VALIDATION.md")
if (as.character(utils::packageVersion("euptf2")) != "1.0.0") stop("Validated euptf2 version is 1.0.0")
# Upstream data() calls search attached packages rather than the namespace.
suppressPackageStartupMessages(library(euptf2))
rows <- jsonlite::read_json(args[1], simplifyVector=FALSE)
signatures <- vapply(rows, function(x) paste(sort(names(x)), collapse="|"), character(1))
output <- vector("list", length(rows))
for (signature in unique(signatures)) {
  indices <- which(signatures == signature)
  predictors <- do.call(rbind, lapply(rows[indices], as.data.frame))
  # euptf2 1.0.0 drops matrix dimensions for one-row VG predictions. Pad the
  # deterministic query, then return only the original rows; never alter inputs.
  if (nrow(predictors) == 1L) predictors <- rbind(predictors, predictors)
  models <- euptf2::which_PTF(predictors, target=c("VG", "KS", "FC", "WP"))
  vg_model <- as.character(models[["VG"]][1])
  ks_model <- as.character(models[["KS"]][1])
  vg <- euptf2::euptfFun(vg_model, predictors, target="VG")
  ks <- euptf2::euptfFun(ks_model, predictors, target="KS")
  quantiles <- euptf2::euptfFun(vg_model, predictors, target="VG", query="quantiles", quantiles=c(.05,.5,.95))
  point <- lapply(c("FC", "WP", "KS"), function(target) {
    model <- as.character(models[[target]][1])
    list(model=model,
         mean=euptf2::euptfFun(model,predictors,target=target),
         quantiles=euptf2::euptfFun(model,predictors,target=target,query="quantiles",quantiles=c(.05,.95)))
  })
  names(point) <- c("FC", "WP", "KS")
  if (nrow(vg) != nrow(predictors) || nrow(ks) != nrow(predictors)) stop("euptf2 dropped input rows")
  for (i in seq_along(indices)) {
    record <- setNames(lapply(c("THR", "THS", "ALP", "N"), function(k) vg[[paste(k, vg_model, sep="_")]][i]), c("THR", "THS", "ALP", "N"))
    record$KS <- ks[[paste("KS", ks_model, sep="_")]][i]
    record$model <- list(VG=vg_model, KS=ks_model)
    record$version <- as.character(utils::packageVersion("euptf2"))
    record$quantiles <- lapply(quantiles, function(x) as.numeric(x[i, -1]))
    record$point <- lapply(names(point), function(target) {
      x <- point[[target]]
      list(target=target,model=x$model,value=x$mean[[paste(target,x$model,sep="_")]][i],
           lower=as.numeric(x$quantiles[i,1]),upper=as.numeric(x$quantiles[i,2]))
    })
    output[[indices[i]]] <- record
  }
}
jsonlite::write_json(output, args[2], auto_unbox=TRUE, digits=NA, null="null")
