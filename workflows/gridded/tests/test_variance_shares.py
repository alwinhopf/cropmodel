"""ANOVA shares must not depend on the order of the inputs."""
import json
import subprocess
from pathlib import Path

import pytest

from tests.helpers.discovery import find_rscript

ROOT = Path(__file__).resolve().parents[1]


def test_type_two_shares_are_order_free_and_separate_the_sites(tmp_path):
    rscript = find_rscript()
    if not rscript:
        pytest.skip("Rscript is not available")
    script = tmp_path / "check.R"
    script.write_text(f"source({json.dumps(str(ROOT / 'r_scripts/variance_shares.R'))})\n" + r'''
g <- expand.grid(weather = c("A", "B"), soil = c("X", "Y", "Z"), site = 1:40, stringsAsFactors = FALSE)
set.seed(1)
g$y <- 100 * (g$site %% 7) + 30 * (g$weather == "A") + 60 * (g$soil == "X") + rnorm(nrow(g))
share <- function(d, terms, ...) { v <- variance_shares(d$y, d[terms], d$site, ...); setNames(v$variance_pct, v$factor) }

balanced <- share(g, c("weather", "soil"))
stopifnot(balanced[["site"]] > 85, balanced[["residual"]] < 0.1, abs(sum(balanced) - 100) < 0.05)
stopifnot(!"shared (unbalanced)" %in% names(balanced))

u <- g[!(g$weather == "A" & g$soil == "X" & g$site > 8), ]      # unbalanced
ab <- share(u, c("weather", "soil")); ba <- share(u, c("soil", "weather"))
stopifnot(isTRUE(all.equal(ab, ba[names(ab)])), "shared (unbalanced)" %in% names(ab), abs(sum(ab) - 100) < 0.05)

# Same sums of squares as dropping terms from the full linear model.
full <- lm(y ~ factor(site) + weather + soil, u)
ref <- drop1(full)[["Sum of Sq"]]
v <- variance_shares(u$y, u[c("weather", "soil")], u$site)
stopifnot(isTRUE(all.equal(v$sum_sq[1:3], ref[2:4])))

# The former split is still available, and does depend on the order.
s1 <- share(u, c("weather", "soil"), method = "sequential")
s2 <- share(u, c("soil", "weather"), method = "sequential")
aov_ss <- summary(aov(y ~ weather + soil, u))[[1]][["Sum Sq"]]
stopifnot(isTRUE(all.equal(unname(s1), round(100 * aov_ss / sum(aov_ss), 2))), abs(s1[["soil"]] - s2[["soil"]]) > 0.01)
stopifnot(is.null(variance_shares(rep(1, 6), g[1:6, c("weather", "soil")])))
''', encoding="utf-8")
    done = subprocess.run([rscript, "--vanilla", str(script)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
