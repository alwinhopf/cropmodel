assimilation_test_config <- function(inflation = 1, n = 50L) {
  list(assimilation=list(enkf=list(n_ensemble=n, inflation=inflation,
                                  state_variables=c("LAID", "CWAD"))))
}

testthat::test_that("exact observations collapse states without overshoot", {
  states <- cbind(c(1,2,3), c(10,20,30))
  original <- states
  for (inflation in c(1,1.5)) {
    got <- enkf_assimilate(assimilation_test_config(inflation, 3L), states, "LAID", 4, 0)
    testthat::expect_equal(got, matrix(rep(c(4,40), each=3), ncol=2))
  }
  testthat::expect_equal(states, original)
  # Actual ensemble rows, not a stale configured count, determine the gain.
  testthat::expect_equal(enkf_assimilate(assimilation_test_config(), states, "LAID", 4, 0),
                        matrix(rep(c(4,40), each=3), ncol=2))
})

testthat::test_that("noisy update matches analytical posterior moments", {
  set.seed(71)
  x <- rnorm(20000, 0, 2)
  states <- cbind(x, 10*x)
  got <- enkf_assimilate(assimilation_test_config(1.5), states, "LAID", 3, 1)
  variance <- var(x)*1.5^2; gain <- variance/(variance+1)
  testthat::expect_lt(abs(mean(got[,1]) - (mean(x)+gain*(3-mean(x)))), .03)
  testthat::expect_lt(abs(var(got[,1]) - variance/(variance+1)), .03)
})

testthat::test_that("invalid ensembles and observations fail explicitly", {
  cfg <- assimilation_test_config()
  testthat::expect_error(enkf_assimilate(cfg, matrix(1,1,2), "LAID", 3, .1), "ensemble")
  testthat::expect_error(enkf_assimilate(cfg, matrix(NA_real_,2,2), "LAID", 3, .1), "finite")
  testthat::expect_error(enkf_assimilate(cfg, matrix(1,2,1), "LAID", 3, .1), "column")
  testthat::expect_error(enkf_assimilate(cfg, matrix(1,2,2), "LAID", NaN, .1), "observation")
  testthat::expect_error(enkf_assimilate(cfg, matrix(1,2,2), "LAID", 3, -1), "sigma")
  states <- matrix(1,3,2)
  testthat::expect_equal(enkf_assimilate(cfg, states, "unknown", 2, .1), states)
  testthat::expect_equal(enkf_assimilate(cfg, states, "LAID", 2, 0), states)
})

testthat::test_that("forcing respects confidence bounds and preserves prior input", {
  state <- list(LAID=1, CWAD=20)
  cfg <- list(assimilation=list(forcing=list(min_confidence=.8)))
  for (confidence in c(-.1, 1.1, NaN, Inf)) {
    testthat::expect_error(forcing_apply(cfg,state,list(variable="LAID",value=3,confidence=confidence)), "confidence")
  }
  testthat::expect_equal(forcing_apply(cfg,state,list(variable="LAID",value=3,confidence=.79)), state)
  testthat::expect_equal(forcing_apply(cfg,state,list(variable="LAID",value=3,confidence=.8)), list(LAID=2.6,CWAD=20))
  testthat::expect_equal(state, list(LAID=1,CWAD=20))
  cfg$assimilation$forcing$smoothing <- FALSE
  testthat::expect_equal(forcing_apply(cfg,state,list(variable="LAID",value=3,confidence=.8)),list(LAID=3,CWAD=20))
})

testthat::test_that("uncoupled modes remain gated for both simulators", {
  for (platform in c("dssat","apsim_ng")) for (mode in c("enkf","forcing")) {
    testthat::expect_error(assimilate(list(model=list(platform=platform),assimilation=list(mode=mode)),progress=FALSE),"UNCOUPLED")
  }
})

testthat::test_that("enabled prototypes order dated observations without model restart", {
  table <- data.frame(date=as.Date(c("2020-06-02",NA,"2020-06-01")),
                      variable="LAID",value=c(4,100,2),sigma=.1,weight=1)
  before <- table
  for (mode in c("enkf","forcing")) {
    runner <- assimilate
    local_env <- new.env(parent=environment(runner))
    local_env$.setup <- function(cfg) list(obs=list(table=table))
    environment(runner) <- local_env
    cfg <- assimilation_test_config()
    cfg$assimilation$mode <- mode;cfg$assimilation$allow_uncoupled <- TRUE
    got <- runner(cfg,progress=FALSE)
    history <- if(mode=="enkf") got$filter_history else got$state_history
    testthat::expect_length(history,2L)
    testthat::expect_true(history[[1]]$date < history[[2]]$date)
    if(mode=="forcing") testthat::expect_equal(got$final_state,list(LAID=4))
    else testthat::expect_true(all(is.finite(got$final_ensemble_mean)))
  }
  testthat::expect_equal(table,before)
})
