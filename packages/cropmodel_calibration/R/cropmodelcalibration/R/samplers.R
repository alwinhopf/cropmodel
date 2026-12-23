# Design-of-experiment samplers over a ParameterSpace.
# R twin of python/cropmodelcalibration/samplers.py.
#
# LHS via the 'lhs' package, Sobol via 'randtoolbox', plus plain Monte-Carlo and
# a coarse grid. Returns a data.frame in native parameter units, one column per
# parameter. (RNG streams differ from NumPy/SciPy, so sampling parity is
# statistical per the agreed policy; the scaling/þstructure is identical.)

# At most `n` grid points that cover the whole box: the largest complete factorial
# that fits (equal levels, then one more on the first axes while it still fits),
# or `n` corners, each followed by its opposite, when even 2^d does not fit. Truncating a larger factorial
# would leave parameters stuck at a bound. Mirrors samplers.py:_grid_unit.
.grid_unit <- function(n, d) {
  levels <- rep(1, d); grown <- TRUE
  while (grown) {
    grown <- FALSE
    for (axis in seq_len(d)) {
      trial <- levels; trial[axis] <- trial[axis] + 1
      if (prod(trial) > n) break
      levels <- trial; grown <- TRUE
    }
  }
  if (min(levels) >= 2) {
    index <- seq_len(prod(levels)) - 1
  } else {
    levels <- rep(2, d); half <- 2^(d - 1)
    gcd <- function(a, b) { while (b > 0) { r <- a %% b; a <- b; b <- r }; a }
    stride <- max(1, floor(half * 0.6180339887498949))
    while (gcd(stride, half) != 1) stride <- stride + 1
    base <- numeric((n + 1) %/% 2)
    for (k in seq_along(base)[-1]) base[k] <- (base[k - 1L] + stride) %% half
    index <- as.vector(rbind(base, 2 * half - 1 - base))[seq_len(n)]
  }
  unit <- matrix(0, length(index), d)
  for (axis in rev(seq_len(d))) {
    unit[, axis] <- (index %% levels[axis]) / (levels[axis] - 1)
    index <- index %/% levels[axis]
  }
  unit
}

#' Draw `n` parameter sets from `space` using the chosen design engine.
#' engine: "lhs" | "sobol" | "montecarlo" | "grid". When `include_start`, the
#' configured start point is prepended as the first row. Mirrors samplers.py:sample.
#' @export
sample_design <- function(space, n, engine = "lhs", seed = 42, include_start = TRUE) {
  d <- ps_ndim(space)
  engine <- tolower(engine)
  set.seed(seed)

  unit <- switch(engine,
    "lhs" = {
      if (!requireNamespace("lhs", quietly = TRUE)) stop("engine 'lhs' needs the 'lhs' package.")
      lhs::randomLHS(n, d)
    },
    "sobol" = {
      if (!requireNamespace("randtoolbox", quietly = TRUE)) stop("engine 'sobol' needs 'randtoolbox'.")
      m <- randtoolbox::sobol(n, dim = d, scrambling = 1, seed = seed)
      if (is.null(dim(m))) matrix(m, ncol = d) else m
    },
    "montecarlo" = matrix(runif(n * d), nrow = n, ncol = d),
    "grid" = .grid_unit(n, d),
    stop(sprintf("unknown sampler engine: %s", engine))
  )

  # scale unit hypercube to native units: low + unit*(high-low)
  scaled <- sweep(sweep(unit, 2, (space$high - space$low), `*`), 2, space$low, `+`)
  df <- as.data.frame(scaled)
  names(df) <- space$names

  if (include_start) {
    start_row <- as.data.frame(as.list(space$start)); names(start_row) <- space$names
    df <- rbind(start_row, df)
  }
  df
}
