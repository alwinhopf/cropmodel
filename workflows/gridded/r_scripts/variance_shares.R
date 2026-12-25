# Share of the variance of `y` that goes with each input, from an additive ANOVA.
#
# typeII (default): each input's sum of squares given all the other inputs and the
#   site, so the shares do not depend on the order of the terms. When combinations
#   have unequal numbers of rows the shares need not add up to 100; the difference is
#   reported as "shared (unbalanced)".
# sequential: the former order-dependent split, without a site term.
#
# `factors` is a data frame of inputs and `site` identifies the location of each row
# (NULL: no site term). Points are not area-weighted, and inputs are assumed not to
# interact: any interaction is in the residual.
variance_shares <- function(y, factors, site = NULL,
                            method = Sys.getenv("ANOVA_METHOD", "typeII")) {
  if (!method %in% c("typeII", "sequential")) stop("ANOVA_METHOD must be typeII or sequential")
  factors <- as.data.frame(lapply(factors, as.character), stringsAsFactors = TRUE)
  terms <- names(factors)
  # Removing site means by centring equals fitting one dummy per site.
  rss <- function(terms, by_site) {
    M <- cbind(y, if (length(terms)) model.matrix(reformulate(terms), factors)[, -1, drop = FALSE])
    M <- if (by_site) M - apply(M, 2, function(v) ave(v, site)) else sweep(M, 2, colMeans(M))
    if (ncol(M) == 1) sum(M^2) else sum(lm.fit(M[, -1, drop = FALSE], M[, 1])$residuals^2)
  }
  total <- sum((y - mean(y))^2)
  if (!is.finite(total) || total <= 0) return(NULL)
  if (method == "sequential") {
    left <- vapply(seq_along(terms), function(k) rss(terms[seq_len(k)], FALSE), numeric(1))
    ss <- c(stats::setNames(-diff(c(total, left)), terms), residual = left[length(left)])
  } else {
    by_site <- !is.null(site) && length(unique(site)) > 1 && any(duplicated(site))
    full <- rss(terms, by_site)
    ss <- vapply(terms, function(t) rss(setdiff(terms, t), by_site) - full, numeric(1))
    if (by_site) ss <- c(site = rss(terms, FALSE) - full, ss)
    ss <- c(ss, residual = full)
    if (abs(total - sum(ss)) > 1e-6 * total) ss <- c(ss, "shared (unbalanced)" = total - sum(ss))
  }
  data.frame(factor = names(ss), sum_sq = unname(ss), variance_pct = round(100 * unname(ss) / total, 2),
             method = paste0("unweighted additive ANOVA, ", method), stringsAsFactors = FALSE)
}
