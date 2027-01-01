# Shared contract with tests/test_missing_simulation.py: failed DSSAT outputs.
shared <- jsonlite::fromJSON(test_path("..", "fixtures", "missing_simulation_cases.json"),
                             simplifyVector = FALSE)

frame <- function(records) {
  if (!length(records)) return(data.frame())
  do.call(rbind, lapply(records, function(r) {
    r[vapply(r, is.null, logical(1))] <- NA
    as.data.frame(r, stringsAsFactors = FALSE)
  }))
}

score_case <- function(case, policy) {
  plantgro <- frame(case$plantgro)
  if (nrow(plantgro)) plantgro$date <- as.Date(plantgro$date)
  observations <- frame(case$observations)
  if (nrow(observations)) {
    observations$date <- as.Date(observations$date)
    observations <- cbind(exp_id = "E1", observations, sigma = NA_real_, weight = 1)
  }
  cfg <- list(engine = shared$engine, objective = list(
    weighting = "unified", weights = list(), error_model = shared$error_model,
    missing_simulation_policy = policy))
  score(list(E1 = list(evaluate = frame(case$evaluate), plantgro = plantgro)), observations, cfg)
}

for (case in shared$cases) local({
  case <- case
  expected <- shared$expected

  test_that(paste("missing simulation is flagged and penalized:", case$name), {
    result <- score_case(case, "penalize")
    rows <- result$residuals[order(result$residuals$treatment), ]
    expect_identical(rows$missing_simulation, unlist(expected$missing_simulation))
    expect_equal(rows$sim, unlist(expected$sim))
    expect_equal(result$score, expected$penalize_score)
    expect_length(result$per_var, 1L)
    for (name in c("RMSE", "n", "n_missing"))
      expect_equal(result$per_var[[1]][[name]], expected[[name]])
  })

  test_that(paste("missing simulation can reject a candidate:", case$name), {
    for (policy in c("reject", "Reject")) {
      result <- score_case(case, policy)
      expect_identical(result$score, Inf)
      expect_identical(result$loglik, -Inf)
    }
  })
})
