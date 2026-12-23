"""ABC-SMC calibration for sparse or irregular observations.

Approximate Bayesian Computation uses the objective score as a distance between
simulation and observation.  It keeps particles below a tolerance and gradually
tightens that tolerance across waves.  It is useful when the likelihood is only a
rough convention, for example literature-derived species observations or mixed
phenology/yield summaries.

Each wave resamples the accepted particles in proportion to their weight, perturbs
them with a component-wise truncated-normal kernel (variance twice the weighted
population variance, Beaumont et al. 2009) and corrects every accepted particle by
``prior / kernel mixture``. Without that correction the population drifts away
from the prior and widens a little more with every wave.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy.special import logsumexp, ndtr, ndtri

from .. import priors
from ..samplers import sample


@dataclass
class AbcSmcResult:
    design: pd.DataFrame
    behavioural: pd.DataFrame
    best_theta: dict
    best_sample_id: int
    threshold: float
    ess: float
    obj_results: dict
    best: object
    thresholds: list = field(default_factory=list)
    initial_design: pd.DataFrame | None = None


def _kernel_sd(space, particles: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """Component-wise kernel sd: sqrt(2 x weighted variance), at least 1% of the range."""
    mean = weights @ particles
    var = weights @ (particles - mean) ** 2
    return np.maximum(np.sqrt(2.0 * var), 0.01 * (space.high - space.low))


def _propose(space, particles: np.ndarray, weights: np.ndarray, sd: np.ndarray,
             n: int, rng: np.random.Generator) -> np.ndarray:
    """Weighted resampling followed by a truncated-normal move inside the bounds."""
    base = particles[rng.choice(len(particles), size=n, p=weights)]
    lower = ndtr((space.low - base) / sd)
    upper = ndtr((space.high - base) / sd)
    draw = base + sd * ndtri(rng.uniform(lower, upper))
    return np.clip(draw, space.low, space.high)          # guards rounding only


def _importance_weights(space, new: np.ndarray, old: np.ndarray, old_weights: np.ndarray,
                        sd: np.ndarray) -> np.ndarray:
    """Normalised ``prior(new) / sum_j w_j K(new | old_j)``."""
    log_mass = np.log(ndtr((space.high - old) / sd) - ndtr((space.low - old) / sd)).sum(axis=1)
    z = (new[:, None, :] - old[None, :, :]) / sd
    log_kernel = -0.5 * (z ** 2).sum(axis=2) - log_mass
    log_prior = np.array([priors.log_prior_vec(space, dict(zip(space.names, row))) for row in new])
    log_w = log_prior - logsumexp(log_kernel, axis=1, b=old_weights)
    if not np.isfinite(log_w).any():
        return np.full(len(new), 1.0 / len(new))
    w = np.exp(log_w - log_w[np.isfinite(log_w)].max())
    return w / w.sum()


def run_abc_smc(cfg: dict, score_results, space, *, progress: bool = True) -> AbcSmcResult:
    """Run a lightweight ABC-SMC population calibration."""
    bcfg = cfg.get("method", {}).get("bayesian", {}) or {}
    n_particles = int(bcfg.get("n_particles", 128))
    waves = int(bcfg.get("waves", 4))
    oversample = max(1, int(bcfg.get("oversample", 3)))
    quantile = float(bcfg.get("threshold_quantile", 0.5))
    min_accept = int(bcfg.get("min_accept", max(8, n_particles // 4)))
    seed = int(cfg["calibrator"].get("seed", 42))
    rng = np.random.default_rng(seed)

    if priors.has_informative_prior(space):
        init = priors.sample_prior_design(space, n_particles * oversample, rng)
    else:
        init = sample(space, n=n_particles * oversample, engine="lhs",
                      seed=seed, include_start=False)
    start = pd.DataFrame([space.start], columns=space.names)
    init = pd.concat([start, init], ignore_index=True)
    # Proposals stay unrounded so that the kernel density is exact; ``to_theta``
    # applies the writer grid (``step``) only to what is simulated and reported.
    proposals = np.clip(init.to_numpy(dtype=float), space.low, space.high)
    initial_design = pd.DataFrame(
        [{"sample_id": i, **space.to_theta(x)} for i, x in enumerate(proposals)])

    rows, obj_results, thresholds = [], {}, []
    sid = 0
    particles = np.empty((0, len(space.names)))
    weights = np.array([], dtype=float)
    final_ids: list[int] = []

    for wave in range(waves):
        if wave > 0:
            sd = _kernel_sd(space, particles, weights)
            proposals = _propose(space, particles, weights, sd, n_particles * oversample, rng)
        candidates = [space.to_theta(x) for x in proposals]
        results = list(score_results(candidates))
        scores = np.array([r.score if np.isfinite(r.score) else np.inf for r in results], dtype=float)
        finite = scores[np.isfinite(scores)]
        if finite.size == 0:
            raise ValueError(
                "ABC-SMC found no valid candidates: every evaluated score is "
                "non-finite. Inspect the spawn manifest and per-run DSSAT errors."
            )
        threshold = float(np.quantile(finite, min(max(quantile, 0.0), 1.0)))
        if thresholds:
            threshold = min(thresholds[-1], threshold)
        order = np.argsort(scores, kind="stable")
        order = order[np.isfinite(scores[order])]
        if wave == 0 and order.size > 1:
            order = order[order != 0]       # the start point is not a draw from the prior
        keep = order[scores[order] <= threshold]
        if keep.size < min_accept:
            keep = order[:max(min_accept, n_particles)]
        keep = keep[:n_particles]
        threshold = float(scores[keep[-1]])  # the tolerance the kept particles really met
        accepted_x = proposals[keep]
        if wave == 0:
            weights = np.full(keep.size, 1.0 / keep.size)
        else:
            weights = _importance_weights(space, accepted_x, particles, weights, sd)
        particles = accepted_x
        thresholds.append(threshold)
        final_ids = [sid + int(i) for i in keep]
        kept = set(keep.tolist())

        for i, (theta, res) in enumerate(zip(candidates, results)):
            accepted = i in kept
            obj_results[sid] = res
            rows.append({"sample_id": sid, "wave": wave, **theta,
                         "score": res.score, "loglik": res.loglik,
                         "n_obs": len(res.residuals), "threshold": threshold,
                         "accepted": accepted})
            sid += 1
        if progress:
            print(f"  ABC wave {wave+1}/{waves}: accepted {len(keep)}/{len(candidates)} "
                  f"(eps={threshold:.4g})", flush=True)

    design = pd.DataFrame(rows)
    design["weight"] = 0.0
    design.loc[final_ids, "weight"] = weights      # sample_id equals the row index
    final = design.loc[sorted(final_ids)].copy()
    valid = design[np.isfinite(design["score"])]
    if valid.empty:  # Defensive guard if a future acceptance policy changes.
        raise ValueError(
            "ABC-SMC found no valid candidates: every evaluated score is "
            "non-finite. Inspect the spawn manifest and per-run DSSAT errors."
        )
    best_sample_id = int(valid["score"].idxmin())
    best_theta = {name: float(design.loc[best_sample_id, name]) for name in space.names}
    best = obj_results[best_sample_id]
    return AbcSmcResult(design=design, behavioural=final, best_theta=best_theta,
                        best_sample_id=best_sample_id,
                        threshold=float(thresholds[-1]) if thresholds else float("inf"),
                        ess=float(1.0 / np.sum(weights ** 2)), obj_results=obj_results, best=best,
                        thresholds=thresholds, initial_design=initial_design)
