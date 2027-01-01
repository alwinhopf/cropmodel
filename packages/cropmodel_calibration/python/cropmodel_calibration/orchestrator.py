"""Orchestration: evaluate a sampled design and drive a calibration engine.

Flow (preset C / GLUE):
    config -> ParameterSpace -> sample design
           -> spawn (sample x experiment) in parallel -> parse -> score
           -> GLUE post-process (weights, behavioural set, best theta)

Also provides ``evaluate_theta`` (one theta across all experiments) used by the
NSGA-II engine and by leave-one-environment-out validation.
"""

from __future__ import annotations

import gc
import json
import logging
import re
import warnings
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


def _warn_unmatched(obs, cfg: dict) -> None:
    """Warn (once) if observations carry variables the objective can't score."""
    try:
        unmatched = obj.unmatched_variables(getattr(obs, "table", obs), cfg)
    except Exception:
        return
    if unmatched and model_platform(cfg) != "dssat":
        logger.warning("No configured report provides the observed variable(s) %s; they are scored as "
                       "missing simulations. Add them to apsim.reports.", unmatched)
    elif unmatched:
        logger.warning(
            "Observations include variable(s) %s that are not mapped in "
            "engine.timeseries_outputs / engine.scalar_outputs (and may not be a "
            "DSSAT output). These rows will be IGNORED when scoring. Map them to a "
            "DSSAT output column to use them.", unmatched,
        )

from . import objective as obj
from .adapters import model_platform
from .config import crop_for, fixed_parameters, freeze_parameter, resolve_exe
from .eval_cache import EvaluationCache
from .observations import Observations
from .runner import resolve_cores, run_many
from .samplers import sample
from .spaces import ParameterSpace, expand_parameter_specs, seed_starts
from .spawn import parse_treatments, spawn_and_run, theta_hash


@dataclass
class CalibrationResult:
    cfg: dict
    space: ParameterSpace
    obs: Observations
    experiments: list[str]
    design: pd.DataFrame
    obj_results: dict                       # sample_id -> ObjectiveResult
    best_theta: dict
    best: obj.ObjectiveResult
    glue: object = None
    nsga2: object = None
    extras: dict = field(default_factory=dict)


def _setup(cfg: dict):
    space = ParameterSpace.from_config(cfg)
    from .adapters import model_adapter
    adapter = model_adapter(cfg)
    if adapter is not None:
        setup = adapter.setup(cfg)
        specs = space.specs + expand_parameter_specs(cfg, fixed_parameters(cfg))
        run_root = Path(cfg["calibrator"]["workdir"]) / cfg["calibrator"]["name"]
        run_root.mkdir(parents=True, exist_ok=True)
        treatments = _selected_treatments(cfg, setup.experiments, setup.units)
        _validate_target_coverage(setup.observations.table, setup.experiments, treatments)
        return (space, setup.model, setup.executable, specs, run_root,
                setup.observations, setup.experiments, treatments)
    crop_codes = {str(c.get("code")) for c in (cfg.get("crops") or []) if c.get("code")}
    if len(crop_codes) > 1:
        raise ValueError(
            "Mixed-crop calibration is not yet a valid execution mode. Split the "
            "run by crop; using the first crop for every experiment would corrupt results."
        )
    crop = crop_for(cfg, (cfg.get("crops") or [{}])[0].get("code", "HM"))
    exe = resolve_exe(cfg)
    specs = space.specs + expand_parameter_specs(cfg, fixed_parameters(cfg))
    hemp_dir = Path(cfg["source"]["hemp_dir"])
    run_root = Path(cfg["calibrator"]["workdir"]) / cfg["calibrator"]["name"]
    run_root.mkdir(parents=True, exist_ok=True)
    
    src_block = cfg.get("source", {})
    if "table" in src_block:
        obs = Observations(src_block["table"])
    elif cfg.get("observation_sources"):
        obs = Observations.from_sources(cfg, cfg.get("experiments", []))
    else:
        src = src_block.get("observations", "dssat")
        if src == "dssat":
            obs = Observations.from_dssat(hemp_dir, cfg.get("experiments", []), crop_ext=crop["code"])
        else:
            obs = Observations.from_csv(src)
            
    configured_experiments = [str(e) for e in cfg.get("experiments", [])]
    observed_experiments = set(map(str, obs.experiments()))
    missing_experiments = [
        experiment for experiment in configured_experiments
        if experiment not in observed_experiments
    ]
    if missing_experiments:
        raise ValueError(
            "Configured calibration experiment(s) have no ingested observations: "
            + ", ".join(missing_experiments)
        )
    experiments = configured_experiments
    treatments = {e: parse_treatments(hemp_dir / f"{e}.{crop['filex_ext']}") for e in experiments}
    treatments = _selected_treatments(cfg, experiments, treatments)
    _validate_target_coverage(obs.table, experiments, treatments)

    # Optional: take planting dates from ingested farm-management rows and set them
    # as a FileX PDATE override (an input, not a calibrated parameter). Opt-in via
    # management.use_source_planting_date; resolved once and stashed on the cfg.
    if (cfg.get("management_options", {}).get("use_source_planting_date")
            and "_planting_dates" not in cfg):
        cfg["_planting_dates"] = obs.planting_dates()

    return space, crop, exe, specs, run_root, obs, experiments, treatments


def _validate_target_coverage(
    obs_table: pd.DataFrame,
    experiments: list[str],
    treatments: dict[str, list[int]],
) -> None:
    """Require at least one observation for every selected experiment-treatment."""
    if obs_table is None or obs_table.empty:
        raise ValueError("No observations were ingested for the configured calibration targets.")
    if not {"exp_id", "treatment"}.issubset(obs_table.columns):
        raise ValueError("Observation table must contain exp_id and treatment columns.")
    observed_units = {
        (str(exp), int(trt))
        for exp, trt in zip(obs_table["exp_id"], obs_table["treatment"])
        if pd.notna(exp) and pd.notna(trt)
    }
    requested_units = {
        (str(exp), int(trt))
        for exp in experiments
        for trt in treatments.get(exp, [])
    }
    missing_units = sorted(requested_units - observed_units)
    if missing_units:
        labels = ", ".join(f"{exp}:T{trt}" for exp, trt in missing_units)
        raise ValueError(
            "Selected calibration target(s) have no ingested observations: " + labels
        )


def _selected_treatments(cfg: dict, experiments: list[str], available: dict[str, list[int]]) -> dict[str, list[int]]:
    selected = (
        cfg.get("calibration_treatments_by_experiment")
        or cfg.get("calibration_treatments")
        or cfg.get("calibrator", {}).get("calibration_treatments_by_experiment")
        or {}
    )
    out: dict[str, list[int]] = {}
    for exp in experiments:
        vals = selected.get(exp, available.get(exp, [1]))
        if vals is None:
            vals = available.get(exp, [1])
        if isinstance(vals, (str, int)):
            vals = [vals]
        seen = set()
        chosen = []
        for val in vals:
            trt = int(val)
            if trt not in seen:
                seen.add(trt)
                chosen.append(trt)
        if not chosen:
            chosen = list(available.get(exp, [1]))
        out[exp] = chosen
    return out


def _obs_table_for_units(obs_table: pd.DataFrame, experiments: list[str], treatments: dict[str, list[int]]) -> pd.DataFrame:
    if obs_table is None or obs_table.empty:
        return obs_table
    if "exp_id" not in obs_table.columns or "treatment" not in obs_table.columns:
        return obs_table
    units = {(str(exp), int(trt)) for exp in experiments for trt in treatments.get(exp, [])}
    mask = [
        (str(exp), int(trt)) in units
        for exp, trt in zip(obs_table["exp_id"], obs_table["treatment"])
    ]
    return obs_table.loc[mask].copy()


def _cacheable(results: dict, scored) -> bool:
    """Persist only complete evaluations.

    A crash, timeout or missing file can be transient (locked file, full disk,
    wrong executable). Storing it would make the failure permanent.
    """
    return bool(np.isfinite(scored.score)) and all(
        str(getattr(r, "status", "")).lower() != "error" for r in results.values()
    )


def _score_theta(theta: dict, experiments, *, cfg, crop, specs, run_root, treatments,
                 exe, obs, n_workers) -> obj.ObjectiveResult:
    obs_table = _obs_table_for_units(obs.table, list(experiments), treatments)
    cache = EvaluationCache.from_setup(
        cfg, crop=crop, specs=specs, experiments=list(experiments),
        treatments={e: treatments[e] for e in experiments}, obs_table=obs_table, exe=exe,
    )
    if cache.enabled:
        key = cache.key(theta, list(experiments))
        cached = cache.get(key)
        if cached is not None:
            return cached

    jobs, keys = [], []
    for exp in experiments:
        jobs.append(dict(theta=dict(theta), exp_id=exp, cfg=cfg, crop=crop, param_specs=specs,
                         run_root=run_root, treatments=treatments[exp], exe=exe))
        keys.append(exp)
    results = run_many(jobs, n_workers=n_workers)
    rmap = {k: r for k, r in zip(keys, results)}
    scored = obj.score(rmap, obs_table, cfg)
    if cache.enabled and _cacheable(rmap, scored):
        cache.put(key, scored)
    return scored


def evaluate_thetas(cfg: dict, thetas: list[dict], *, setup=None, n_workers=None,
                    progress=False) -> tuple[list, tuple]:
    """Score many parameter sets in ONE parallel batch — the shared engine primitive.

    Every engine that needs to evaluate a list of candidate parameter sets
    (optimizers, sensitivity screening, MCMC, the surrogate, NSGA-II) calls this.
    All ``(theta x experiment)`` DSSAT runs are flattened into a *single* parallel
    batch, so every core is used no matter how few experiments there are — this is
    what fixed the old "NSGA-II evaluates its population serially" bottleneck.

    Parameters
    ----------
    thetas
        list of parameter dicts ``{name: value}`` to evaluate.
    setup
        the tuple returned by :func:`_setup`; pass it in to avoid re-reading the
        experiment files on every call (cheap but not free).

    Returns ``(results, setup)`` where ``results[i]`` is the
    :class:`objective.ObjectiveResult` for ``thetas[i]`` and ``setup`` is reusable.
    """
    if setup is None:
        setup = _setup(cfg)
    space, crop, exe, specs, run_root, obs, experiments, treatments = setup
    if n_workers is None:
        n_workers = resolve_cores(cfg["calibrator"].get("num_cores", 0))

    cache = EvaluationCache.from_setup(
        cfg, crop=crop, specs=specs, experiments=experiments,
        treatments=treatments, obs_table=_obs_table_for_units(obs.table, experiments, treatments), exe=exe,
    )
    obs_table = _obs_table_for_units(obs.table, experiments, treatments)
    out: list[obj.ObjectiveResult | None] = [None] * len(thetas)
    miss_by_key: dict[str, dict] = {}
    for ti, theta in enumerate(thetas):
        key = cache.key(theta, experiments) if cache.enabled else f"theta-{theta_hash(theta)}"
        cached = cache.get(key) if cache.enabled else None
        if cached is not None:
            out[ti] = cached
            continue
        rec = miss_by_key.setdefault(key, {"theta": dict(theta), "indices": []})
        rec["indices"].append(ti)

    jobs, idx = [], []
    miss_keys = list(miss_by_key)
    for mi, key in enumerate(miss_keys):
        theta = miss_by_key[key]["theta"]
        for exp in experiments:
            jobs.append(dict(theta=dict(theta), exp_id=exp, cfg=cfg, crop=crop,
                             param_specs=specs, run_root=run_root,
                             treatments=treatments[exp], exe=exe))
            idx.append((mi, exp))

    total = len(jobs)
    done = {"n": 0}

    def _cb(_r):
        done["n"] += 1
        if progress and (done["n"] % max(1, total // 20) == 0 or done["n"] == total):
            print(f"  spawns {done['n']}/{total}", flush=True)

    results = run_many(jobs, n_workers=n_workers, on_done=_cb if progress and jobs else None) if jobs else []

    per_miss: list[dict] = [{} for _ in miss_keys]
    for (mi, exp), res in zip(idx, results):
        per_miss[mi][exp] = res
    for mi, key in enumerate(miss_keys):
        scored = obj.score(per_miss[mi], obs_table, cfg)
        if cache.enabled and _cacheable(per_miss[mi], scored):
            cache.put(key, scored)
        for ti in miss_by_key[key]["indices"]:
            out[ti] = scored

    if any(r is None for r in out):
        raise RuntimeError("evaluation cache bookkeeping left one or more theta results unresolved")
    return list(out), setup


def evaluate_design(cfg: dict, samples: pd.DataFrame, *, progress=True):
    """Run every (sample x experiment) spawn in parallel, score per sample, in memory-efficient batches."""
    space, crop, exe, specs, run_root, obs, experiments, treatments = _setup(cfg)
    n_workers = resolve_cores(cfg["calibrator"].get("num_cores", 0))

    batch_size = cfg.get("calibrator", {}).get("batch_size", 50)
    sample_ids = list(samples.index)
    
    rows = []
    spawn_manifest_rows = []
    obj_results = {}
    keep_all_objectives = bool((cfg.get("diagnostics", {}) or {}).get("keep_all_objectives", False))
    best_score = float("inf")
    best_obj_res = None
    best_sid = None

    total_jobs = len(samples) * len(experiments)
    done = {"n": 0}

    def _cb(_res):
        done["n"] += 1
        if progress and (done["n"] % max(1, total_jobs // 20) == 0 or done["n"] == total_jobs):
            print(f"  spawns {done['n']}/{total_jobs}", flush=True)

    cache = EvaluationCache.from_setup(
        cfg, crop=crop, specs=specs, experiments=experiments,
        treatments=treatments, obs_table=_obs_table_for_units(obs.table, experiments, treatments), exe=exe,
    )
    obs_table = _obs_table_for_units(obs.table, experiments, treatments)

    def _record_objective(sid, theta, o):
        nonlocal best_score, best_obj_res, best_sid
        if keep_all_objectives:
            obj_results[sid] = o
        # Ties go to the lowest sample id, the same rule GLUE applies to the
        # sorted design, whatever order cached and new results arrive in.
        if o.score < best_score or (o.score == best_score and best_sid is not None and sid < best_sid):
            best_score = o.score
            best_obj_res = o
            best_sid = sid
        rec = {"sample_id": sid, **theta,
               "score": o.score, "loglik": o.loglik, "n_obs": len(o.residuals)}
        rows.append(rec)

    for b_start in range(0, len(sample_ids), batch_size):
        batch_ids = sample_ids[b_start : b_start + batch_size]
        jobs, idx = [], []
        miss_by_key: dict[str, dict] = {}
        
        for sid in batch_ids:
            row = samples.loc[sid]
            theta = space.to_theta(row.to_numpy())
            key = cache.key(theta, experiments) if cache.enabled else f"theta-{theta_hash(theta)}"
            cached = cache.get(key) if cache.enabled else None
            if cached is not None:
                _record_objective(sid, theta, cached)
                for exp in experiments:
                    spawn_manifest_rows.append({
                        "sample_id": sid,
                        "exp_id": exp,
                        "theta_hash": theta_hash(theta),
                        "full_theta_hash": theta_hash(theta),
                        "effective_theta_hash": "",
                        "status": "evaluation_cached",
                        "message": key,
                        "run_dir": "",
                        "theta_json": json.dumps({k: (v.item() if hasattr(v, "item") else v) for k, v in theta.items()}, sort_keys=True),
                        "effective_theta_json": "",
                        **{f"theta_{k}": v for k, v in theta.items()},
                    })
                continue
            rec = miss_by_key.setdefault(key, {"theta": dict(theta), "sample_ids": []})
            rec["sample_ids"].append(sid)

        miss_keys = list(miss_by_key)
        for mi, key in enumerate(miss_keys):
            theta = miss_by_key[key]["theta"]
            for exp in experiments:
                jobs.append(dict(theta=dict(theta), exp_id=exp, cfg=cfg, crop=crop, param_specs=specs,
                                 run_root=run_root, treatments=treatments[exp], exe=exe))
                idx.append((mi, exp))

        # Run this batch
        results = run_many(jobs, n_workers=n_workers, on_done=_cb if progress and jobs else None) if jobs else []

        # Score this batch
        per_miss: dict = {}
        for (mi, exp), res, job in zip(idx, results, jobs):
            per_miss.setdefault(mi, {})[exp] = res
            theta = dict(getattr(res, "theta", {}) or job["theta"])
            effective_theta = dict(getattr(res, "effective_theta", {}) or {})
            theta_jsonable = {k: (v.item() if hasattr(v, "item") else v) for k, v in theta.items()}
            effective_jsonable = {
                k: (v.item() if hasattr(v, "item") else v)
                for k, v in effective_theta.items()
            }
            for sid in miss_by_key[miss_keys[mi]]["sample_ids"]:
                spawn_manifest_rows.append({
                    "sample_id": sid,
                    "exp_id": exp,
                    "theta_hash": theta_hash(theta) if theta else "",
                    "full_theta_hash": theta_hash(theta) if theta else "",
                    "effective_theta_hash": (
                        theta_hash(effective_theta) if effective_theta else ""
                    ),
                    "status": getattr(res, "status", ""),
                    "message": getattr(res, "message", ""),
                    "run_dir": str(getattr(res, "run_dir", "")),
                    "theta_json": json.dumps(theta_jsonable, sort_keys=True),
                    "effective_theta_json": json.dumps(effective_jsonable, sort_keys=True),
                    **{f"theta_{k}": v for k, v in theta.items()},
                })

        for mi, rmap in per_miss.items():
            key = miss_keys[mi]
            o = obj.score(rmap, obs_table, cfg)
            if cache.enabled and _cacheable(rmap, o):
                cache.put(key, o)
            for sid in miss_by_key[key]["sample_ids"]:
                _record_objective(sid, space.to_theta(samples.loc[sid].to_numpy()), o)
            
        # Free memory of this batch
        del jobs, idx, results, per_miss
        gc.collect()

    # To satisfy lookups in calibrate() and validate_loeo(), make sure the best
    # objective result is in obj_results
    if best_sid is not None:
        obj_results[best_sid] = best_obj_res

    design = pd.DataFrame(rows).sort_values("sample_id").reset_index(drop=True)
    design.attrs["spawn_manifest"] = pd.DataFrame(spawn_manifest_rows)
    return design, obj_results, (space, obs, experiments)


# ---------------------------------------------------------------------------
# Preset resolution — make method.preset actually do something (CONCEPT.md §14a)
# ---------------------------------------------------------------------------
# A preset pre-fills the recommended engine for each stage; any explicit stage
# block in the user's config overrides it. The OPTIONAL stages (sensitivity,
# select, surrogate) only run when switched on (`active: true` / `engine` set), so
# a bare preset just picks the main estimator and you opt into screening/selection.
PRESETS: dict[str, dict] = {
    "A": {"sample": {"engine": "lhs"}, "bayesian": {"engine": "smc_pf"},
          "sensitivity": {"engine": "morris"}},          # screen -> map -> particle filter
    "B": {"optimizer": {"engine": "diffevo"}, "bayesian": {"engine": "none"},
          "sensitivity": {"engine": "morris"}},          # screen -> optimise (best-fit point)
    "C": {"sample": {"engine": "lhs"}, "bayesian": {"engine": "glue"}},   # map -> GLUE (default)
    "D": {"sample": {"engine": "sobol"}, "bayesian": {"engine": "mcmc"},
          "sensitivity": {"engine": "morris"}},          # screen -> map -> full MCMC posterior
}


def _resolve_method(cfg: dict) -> dict:
    """Apply ``method.preset`` defaults without clobbering explicit stage blocks."""
    from copy import deepcopy
    method = deepcopy(cfg.get("method", {}) or {})
    preset = str(method.get("preset", "C")).upper()
    if preset in PRESETS:
        for stage, defaults in PRESETS[preset].items():
            method[stage] = {**defaults, **(method.get(stage) or {})}   # user wins
    method.setdefault("sample", {"engine": "lhs", "n": 200})
    method.setdefault("bayesian", {"engine": "glue"})
    return method


def _stage_on(block: dict | None) -> bool:
    """Is an OPTIONAL stage (sensitivity / select / surrogate) switched on?

    Optional stages are off unless you explicitly set ``active: true``. A preset may
    pre-fill the recommended *engine* for the stage, but it never turns the stage on
    by itself — so a bare preset just picks the main estimator and you opt into
    screening/selection/surrogate deliberately (and predictably)."""
    return bool(block and block.get("active", False))


def _apply_staging(cfg: dict) -> dict:
    """Freeze whole parameter groups / named parameters (``method.staging``).

    Supports the AgMIP-style staged workflow and sparse-data discipline: e.g.
    by mid-season freeze the seed/yield group so only phenology+canopy params are
    estimated. ``freeze_groups`` deactivates entire groups; ``freeze_params`` named
    ones. Pure config — returns a copy with those parameters set ``active: false``.
    """
    st = (cfg.get("method", {}) or {}).get("staging", {}) or {}
    fg = set(st.get("freeze_groups", []) or [])
    fp = set(st.get("freeze_params", []) or [])
    if not fg and not fp:
        return cfg
    from copy import deepcopy
    out = deepcopy(cfg)
    frozen = []
    for group, params in (out.get("parameters") or {}).items():
        if not isinstance(params, dict):
            continue
        for name, spec in params.items():
            if isinstance(spec, dict) and spec.get("active", False) and (group in fg or name in fp):
                freeze_parameter(spec)
                frozen.append(name)
    if frozen:
        logger.info("Staging: froze %d parameter(s): %s", len(frozen), frozen)
    return out


def _apply_active_subset(cfg: dict, keep: list[str]) -> dict:
    """Return a copy of ``cfg`` with only ``keep`` parameters left ``active: true``.

    Used by the sensitivity and selection stages to hand the chosen parameter
    subset to the downstream estimator — pure config, no code paths change.
    """
    from copy import deepcopy
    keep = set(keep)
    out = deepcopy(cfg)
    for _group, params in (out.get("parameters") or {}).items():
        if not isinstance(params, dict):
            continue
        for name, spec in params.items():
            if (isinstance(spec, dict) and spec.get("active", False)
                    and name not in keep and not any(k.startswith(f"{name}__") for k in keep)):
                freeze_parameter(spec)
    return out


def _results_scorer(cfg: dict, setup, n_workers):
    """Build a ``score_results(list_of_theta) -> list[ObjectiveResult]`` closure
    bound to a fixed setup, for the screening / selection / optimiser engines."""
    def score_results(thetas):
        res, _ = evaluate_thetas(cfg, list(thetas), setup=setup, n_workers=n_workers)
        return res
    return score_results


# ---------------------------------------------------------------------------
# Estimator registry — the main "stage 3" engines (CONCEPT.md §14a)
# ---------------------------------------------------------------------------
# Each estimator has one signature and returns a CalibrationResult, so adding a
# new main estimator is a function + one ``@_register_estimator`` line (no edit
# to ``calibrate``). ``_resolve_estimator`` maps the configured method block to
# a registry key; the optimiser aliases all resolve to the one "optimizer" entry.

ESTIMATOR_REGISTRY: dict[str, callable] = {}
_OPTIMIZER_ALIASES = ("nelder_mead", "diffevo", "neldermead", "nm", "de",
                      "cmaes", "cma_es", "cma")


def _register_estimator(name):
    def deco(fn):
        ESTIMATOR_REGISTRY[name] = fn
        return fn
    return deco


def _resolve_estimator(method: dict) -> str:
    """Pick the estimator registry key from the resolved ``method`` block.

    Precedence: surrogate accelerator > explicit bayesian engine > optimiser
    (when ``bayesian.engine`` is none) > GLUE default.
    """
    if _stage_on(method.get("surrogate")):
        return "surrogate"
    bayes = str(method.get("bayesian", {}).get("engine", "glue")).lower()
    if bayes in ESTIMATOR_REGISTRY and bayes not in ("none", ""):
        return bayes
    opt = str(method.get("optimizer", {}).get("engine", "none")).lower()
    if bayes in ("none", "") and opt in _OPTIMIZER_ALIASES:
        return "optimizer"
    return "glue"


@_register_estimator("surrogate")
def _estimate_surrogate(work_cfg, space, setup, method, *, seed, n_workers, extras, progress):
    from .engines import run_surrogate
    _, _crop, _exe, _specs, _run_root, obs, experiments, _trts = setup
    scorer = _results_scorer(work_cfg, setup, n_workers)
    sur = run_surrogate(work_cfg, space, scorer, progress=progress)
    valid = sur.design[np.isfinite(sur.design["score"])]
    if valid.empty:
        raise RuntimeError("Surrogate search produced no successful real-model evaluations")
    best_id = int(valid["score"].idxmin())
    best_theta = {name: float(sur.design.loc[best_id, name]) for name in space.names}
    best = sur.obj_results[best_id]
    extras["surrogate_info"] = {
        **sur.info,
        "inference": "adaptive optimization only; no GLUE posterior weights",
    }
    return CalibrationResult(cfg=work_cfg, space=space, obs=obs, experiments=experiments,
                             design=sur.design, obj_results=sur.obj_results,
                             best_theta=best_theta, best=best, glue=None, extras=extras)


@_register_estimator("smc_pf")
def _estimate_smc_pf(work_cfg, space, setup, method, *, seed, n_workers, extras, progress):
    from .engines import run_smc_pf
    _, _crop, _exe, _specs, _run_root, obs, experiments, _trts = setup
    smc = run_smc_pf(work_cfg, progress=progress)
    extras.update(initial_design=smc.initial_design, engine="smc_pf")
    return CalibrationResult(cfg=work_cfg, space=space, obs=obs, experiments=experiments,
                             design=smc.design, obj_results=smc.obj_results,
                             best_theta=smc.best_theta, best=smc.best, glue=smc, extras=extras)


@_register_estimator("mcmc")
def _estimate_mcmc(work_cfg, space, setup, method, *, seed, n_workers, extras, progress):
    from .engines import run_mcmc
    _, _crop, _exe, _specs, _run_root, obs, experiments, _trts = setup
    scorer = _results_scorer(work_cfg, setup, n_workers)
    mc = run_mcmc(work_cfg, scorer, space, progress=progress)
    extras.update(initial_design=mc.initial_design, engine="mcmc",
                  mcmc_chain=mc.chain, acceptance=mc.acceptance,
                  ess=mc.ess, rhat=mc.rhat)
    return CalibrationResult(cfg=work_cfg, space=space, obs=obs, experiments=experiments,
                             design=mc.design, obj_results=mc.obj_results,
                             best_theta=mc.best_theta, best=mc.best, glue=mc, extras=extras)


@_register_estimator("optimizer")
def _estimate_optimizer(work_cfg, space, setup, method, *, seed, n_workers, extras, progress):
    from .engines import run_optimizer
    _, _crop, _exe, _specs, _run_root, obs, experiments, _trts = setup
    ocfg = method.get("optimizer", {})
    opt = str(ocfg.get("engine", "none")).lower()
    scorer = _results_scorer(work_cfg, setup, n_workers)
    score_batch = lambda ths: [r.score for r in scorer(ths)]   # noqa: E731
    ores = run_optimizer(space, score_batch, method=opt, seed=seed,
                         maxiter=ocfg.get("maxiter"), popsize=int(ocfg.get("popsize", 15)),
                         restarts=int(ocfg.get("restarts", 1)),
                         tol=float(ocfg.get("tol", 1e-4)),
                         eval_batch_size=int(ocfg.get("eval_batch_size", 32)),
                         progress=progress)
    best = scorer([ores.best_theta])[0]
    # Represent the optimiser's trace as a one-row "design" so reporting works.
    design = pd.DataFrame([{"sample_id": 0, **ores.best_theta, "score": best.score,
                            "loglik": best.loglik, "n_obs": len(best.residuals), "weight": 1.0}])
    extras.update(engine="optimizer", optimizer_history=ores.history, n_eval=ores.n_eval)
    return CalibrationResult(cfg=work_cfg, space=space, obs=obs, experiments=experiments,
                             design=design, obj_results={0: best},
                             best_theta=ores.best_theta, best=best, glue=None, extras=extras)


@_register_estimator("dream")
def _estimate_dream(work_cfg, space, setup, method, *, seed, n_workers, extras, progress):
    from .engines import run_dream
    _, _crop, _exe, _specs, _run_root, obs, experiments, _trts = setup
    scorer = _results_scorer(work_cfg, setup, n_workers)
    mc = run_dream(work_cfg, scorer, space, progress=progress)
    extras.update(initial_design=mc.initial_design, engine="de_mc",
                  mcmc_chain=mc.chain, acceptance=mc.acceptance,
                  ess=mc.ess, rhat=mc.rhat)
    return CalibrationResult(cfg=work_cfg, space=space, obs=obs, experiments=experiments,
                             design=mc.design, obj_results=mc.obj_results,
                             best_theta=mc.best_theta, best=mc.best, glue=mc, extras=extras)


@_register_estimator("es_mda")
def _estimate_es_mda(work_cfg, space, setup, method, *, seed, n_workers, extras, progress):
    from .engines import run_es_mda
    _, _crop, _exe, _specs, _run_root, obs, experiments, _trts = setup
    scorer = _results_scorer(work_cfg, setup, n_workers)
    es = run_es_mda(work_cfg, scorer, space, progress=progress)
    extras.update(initial_design=es.initial_design, engine="es_mda")
    return CalibrationResult(cfg=work_cfg, space=space, obs=obs, experiments=experiments,
                             design=es.design, obj_results=es.obj_results,
                             best_theta=es.best_theta, best=es.best, glue=es, extras=extras)


@_register_estimator("bayesopt")
def _estimate_bayesopt(work_cfg, space, setup, method, *, seed, n_workers, extras, progress):
    from .engines import run_bayesopt
    _, _crop, _exe, _specs, _run_root, obs, experiments, _trts = setup
    scorer = _results_scorer(work_cfg, setup, n_workers)
    bo = run_bayesopt(work_cfg, scorer, space, progress=progress)
    extras.update(engine="bayesopt", bayesopt_info=bo.info)
    return CalibrationResult(cfg=work_cfg, space=space, obs=obs, experiments=experiments,
                             design=bo.design, obj_results=bo.obj_results,
                             best_theta=bo.best_theta, best=bo.best, glue=None, extras=extras)


@_register_estimator("history")
def _estimate_history(work_cfg, space, setup, method, *, seed, n_workers, extras, progress):
    from .engines import run_history_matching
    _, _crop, _exe, _specs, _run_root, obs, experiments, _trts = setup
    scorer = _results_scorer(work_cfg, setup, n_workers)
    hm = run_history_matching(work_cfg, scorer, space, progress=progress)
    extras.update(engine="history", history_waves=hm.waves)
    return CalibrationResult(cfg=work_cfg, space=space, obs=obs, experiments=experiments,
                             design=hm.design, obj_results=hm.obj_results,
                             best_theta=hm.best_theta, best=hm.best, glue=hm, extras=extras)


@_register_estimator("abc_smc")
def _estimate_abc_smc(work_cfg, space, setup, method, *, seed, n_workers, extras, progress):
    from .engines import run_abc_smc
    _, _crop, _exe, _specs, _run_root, obs, experiments, _trts = setup
    scorer = _results_scorer(work_cfg, setup, n_workers)
    abc = run_abc_smc(work_cfg, scorer, space, progress=progress)
    extras.update(engine="abc_smc", thresholds=abc.thresholds,
                  initial_design=abc.initial_design)
    return CalibrationResult(cfg=work_cfg, space=space, obs=obs, experiments=experiments,
                             design=abc.design, obj_results=abc.obj_results,
                             best_theta=abc.best_theta, best=abc.best, glue=abc, extras=extras)


@_register_estimator("glue")
def _estimate_glue(work_cfg, space, setup, method, *, seed, n_workers, extras, progress):
    from .engines import run_glue
    sample_cfg = method.get("sample", {}) or {}
    n = int(sample_cfg.get("n", 200))
    engine = sample_cfg.get("engine", "lhs")
    include_start = bool(sample_cfg.get("include_start", True))
    samples = sample(space, n=n, engine=engine, seed=seed, include_start=include_start)
    design, obj_results, (space, obs, experiments) = evaluate_design(work_cfg, samples, progress=progress)
    spawn_manifest = design.attrs.get("spawn_manifest")
    glue = run_glue(design, space.names, work_cfg, space=space, has_start=include_start)
    best = obj_results[glue.best_sample_id]
    extras.update(engine="glue")
    if spawn_manifest is not None:
        extras["spawn_manifest"] = spawn_manifest
    return CalibrationResult(cfg=work_cfg, space=space, obs=obs, experiments=experiments,
                             design=glue.design, obj_results=obj_results,
                             best_theta=glue.best_theta, best=best, glue=glue, extras=extras)


def _begins_with_start(design, space, cfg) -> bool:
    """Whether the first row of a saved design is the prepended start point, not a draw."""
    if not (cfg.get("method", {}).get("sample", {}) or {}).get("include_start", True):
        return False
    start = space.to_theta(space.start)
    return all(np.isclose(float(design[n].iloc[0]), start[n], rtol=1e-9, atol=0) for n in space.names)


def calibrate_fixed_design(cfg: dict, samples: pd.DataFrame, *, progress=True) -> CalibrationResult:
    """Evaluate a caller-supplied design through the standard GLUE/report path.

    This is the resumable large-run entry point: generate one reproducible LHS,
    evaluate non-overlapping row chunks, then combine the chunk result folders.
    It deliberately bypasses screening and resampling so a resumed chunk cannot
    silently draw a different design.
    """
    from .engines import run_glue
    from .sparse import apply_sparse_config

    work_cfg = cfg if cfg.get("_sparse_applied", False) else apply_sparse_config(cfg)
    work_cfg = _apply_staging(work_cfg)
    space = ParameterSpace.from_config(work_cfg)
    missing = [name for name in space.names if name not in samples.columns]
    if missing:
        raise ValueError(f"Fixed design is missing active parameter columns: {missing}")
    samples = samples.loc[:, space.names].copy().reset_index(drop=True)
    if samples.empty:
        raise ValueError("Fixed design contains no rows to evaluate.")

    setup = _setup(work_cfg)
    _warn_unmatched(setup[5], work_cfg)
    design, obj_results, (_, obs, experiments) = evaluate_design(
        work_cfg, samples, progress=progress
    )
    spawn_manifest = design.attrs.get("spawn_manifest")
    glue = run_glue(design, space.names, work_cfg, space=space,
                    has_start=_begins_with_start(design, space, work_cfg))
    best = obj_results[glue.best_sample_id]
    extras = {"engine": "glue", "fixed_design": True}
    if spawn_manifest is not None:
        extras["spawn_manifest"] = spawn_manifest
    return CalibrationResult(
        cfg=work_cfg, space=space, obs=obs, experiments=experiments,
        design=glue.design, obj_results=obj_results, best_theta=glue.best_theta,
        best=best, glue=glue, extras=extras,
    )


def calibrate(cfg: dict, *, progress=True) -> CalibrationResult:
    """Run the configured calibration pipeline.

    Steps (each optional one only runs when switched on):
      0. resolve ``method.preset`` -> per-stage engines
      1. [sensitivity] screen parameters; optionally keep only influential ones
      2. [select]      AgMIP stepwise BIC/AICc -> keep the parameters that earn their place
      3. estimate with the chosen engine: glue | smc_pf | mcmc | optimizer | surrogate
      4. [multiobjective] NSGA-II Pareto front add-on
    """
    from .engines import run_nsga2, run_sensitivity, stepwise_select
    from .sparse import apply_sparse_config, calibrate_staged

    if not cfg.get("_sparse_applied", False):
        cfg = apply_sparse_config(cfg)
    if (cfg.get("method", {}) or {}).get("staged", {}).get("active", False):
        if (cfg.get("objective") or {}).get("targets"):
            raise ValueError(obj.TARGETS_WITH_STAGES)
        return calibrate_staged(cfg, progress=progress)

    cfg = _apply_staging(cfg)
    method = _resolve_method(cfg)
    seed = int(cfg["calibrator"].get("seed", 42))
    n_workers = resolve_cores(cfg["calibrator"].get("num_cores", 0))
    extras: dict = {}

    # Work on a (possibly param-pruned) config; estimators read active params from it.
    work_cfg = cfg
    setup = _setup(work_cfg)
    space = setup[0]
    _warn_unmatched(setup[5], work_cfg)

    # --- 1. sensitivity screening (optional) --------------------------------------
    sens_block = method.get("sensitivity")
    if _stage_on(sens_block):
        if progress:
            print(f"[1/4] Sensitivity screening ({sens_block.get('engine','morris')})...", flush=True)
        scorer = _results_scorer(work_cfg, setup, n_workers)
        sens = run_sensitivity(space, scorer, method=sens_block.get("engine", "morris"),
                               trajectories=sens_block.get("trajectories", 10),
                               n_base=sens_block.get("n_base", 256), seed=seed, progress=progress)
        extras["sensitivity"] = sens.ranking
        if sens_block.get("auto_activate", False):
            keep = sens.influential(keep=sens_block.get("keep"),
                                    rel_threshold=float(sens_block.get("rel_threshold", 0.1)))
            if progress:
                print(f"      auto-activate keeps {keep}", flush=True)
            work_cfg = _apply_active_subset(work_cfg, keep)
            setup = _setup(work_cfg)
            space = setup[0]

    # --- 2. AgMIP stepwise selection (optional) -----------------------------------
    sel_block = method.get("select")
    if _stage_on(sel_block):
        crit = "aicc" if "aicc" in str(sel_block.get("engine", "")).lower() else "bic"
        if progress:
            print(f"[2/4] Stepwise parameter selection ({crit.upper()})...", flush=True)
        scorer = _results_scorer(work_cfg, setup, n_workers)
        sel = stepwise_select(space, scorer, criterion=crit,
                              optimizer=sel_block.get("optimizer", "nelder_mead"),
                              optimizer_restarts=int(sel_block.get("restarts", 2)),
                              maxiter=sel_block.get("maxiter"), seed=seed, progress=progress)
        extras["selection"] = sel
        work_cfg = _apply_active_subset(work_cfg, sel.selected)
        setup = _setup(work_cfg)
        space = setup[0]

    # --- optional AgMIP iterative-reweighted (WLS) weighting ----------------------
    # Run one quick pass, set each variable's weight to 1/residual-variance, refit.
    if str(cfg.get("objective", {}).get("weighting", "")).lower() == "agmip_wls":
        work_cfg = _agmip_reweight(work_cfg, setup, n_workers, seed, progress)

    # --- 3. main estimator (registry dispatch) ------------------------------------
    estimator = _resolve_estimator(method)
    if progress:
        bayes = str(method.get("bayesian", {}).get("engine", "glue")).lower()
        opt = str(method.get("optimizer", {}).get("engine", "none")).lower()
        main = bayes if bayes not in ("none", "") else opt
        label = f"surrogate+{main}" if estimator == "surrogate" else \
            (opt if estimator == "optimizer" else main)
        print(f"[3/4] Estimating with {label}...", flush=True)

    result = ESTIMATOR_REGISTRY[estimator](
        work_cfg, space, setup, method,
        seed=seed, n_workers=n_workers, extras=extras, progress=progress)
    # The GLUE estimator rebuilds the space from its own setup; keep the local
    # ``space`` aligned with the result so the NSGA-II add-on uses the same one.
    space = result.space

    # --- 4. multi-objective Pareto front add-on (optional) ------------------------
    if method.get("multiobjective", {}).get("engine") == "nsga2":
        mo = method["multiobjective"]
        obj_vars = mo.get("variables") or sorted({uv for uv in result.best.per_var})
        if progress:
            print(f"[4/4] NSGA-II Pareto front over {obj_vars}...", flush=True)

        def eval_batch(thetas):
            res, _ = evaluate_thetas(work_cfg, thetas, setup=setup, n_workers=n_workers)
            return [{v: r.per_var.get(v, {}).get("nRMSE_pct", 1e6) for v in obj_vars} for r in res]

        result.nsga2 = run_nsga2(eval_batch, space, obj_vars,
                                 pop_size=int(mo.get("pop_size", 16)),
                                 n_gen=int(mo.get("n_gen", 5)), seed=seed)
    return result


def _agmip_reweight(cfg: dict, setup, n_workers, seed, progress) -> dict:
    """One-step AgMIP iterative-reweighted least squares (``weighting: agmip_wls``).

    Quick OLS-ish pass (a small LHS design), then set each variable group's weight
    to ``1 / mean(z^2)`` of its sigma-standardised residuals ``z`` so noisy variables
    count less — the AgMIP default. The weights multiply a surface that is already
    standardised, so they must be dimensionless: raw residual variances would make
    the result depend on units (kg/ha against days).
    Returns a config copy with the derived ``objective.weights`` baked in.
    """
    from copy import deepcopy
    space = setup[0]
    samples = sample(space, n=int(cfg.get("calibrator", {}).get("wls_probe_n", 40)),
                     engine="lhs", seed=seed, include_start=True)
    thetas = [space.to_theta(samples.iloc[i].to_numpy()) for i in range(len(samples))]
    results, _ = evaluate_thetas(cfg, thetas, setup=setup, n_workers=n_workers)
    best = min(results, key=lambda r: r.score if np.isfinite(r.score) else float("inf"))
    out = deepcopy(cfg)
    weights = dict(out.get("objective", {}).get("weights", {}) or {})
    if not best.residuals.empty:
        derived = {}
        # Rows without a simulated value hold a synthetic penalty, not an error of the
        # variable. A variable with only such rows keeps its configured weight.
        missing = best.residuals.get(
            "missing_simulation", pd.Series(False, index=best.residuals.index)).astype(bool)
        real = best.residuals[~missing]
        unsimulated = sorted(set(best.residuals["user_var"]) - set(real["user_var"]))
        if unsimulated:
            warnings.warn(
                f"agmip_wls: the best probe run has no simulated values for {', '.join(unsimulated)}; "
                "the configured weight is kept.", RuntimeWarning, stacklevel=2)
        for uv, g in real.groupby("user_var"):
            z2 = float(np.mean((g["resid"] / g["sigma"]) ** 2))
            derived[uv] = 1.0 / z2 if np.isfinite(z2) and z2 > 1e-12 else None
        # A perfectly fitted variable has no usable variance estimate: give it the
        # largest weight found for the others instead of an unbounded one.
        ceiling = max((w for w in derived.values() if w is not None), default=1.0)
        weights.update({uv: ceiling if w is None else w for uv, w in derived.items()})
    out.setdefault("objective", {})["weights"] = weights
    out["objective"]["weighting"] = "unified"   # apply the derived weights on the unified surface
    if progress:
        print(f"      agmip_wls weights -> { {k: round(v,3) for k,v in weights.items()} }", flush=True)
    return out


def spawn_results_for(cfg: dict, theta: dict, experiments=None) -> dict:
    """Return {exp_id: SpawnResult} for a theta (cached spawns are instant).

    Used to recover full PlantGro curves for the best fit when plotting.
    """
    space, crop, exe, specs, run_root, obs, exps, treatments = _setup(cfg)
    experiments = experiments or exps
    out = {}
    for e in experiments:
        out[e] = spawn_and_run(dict(theta), exp_id=e, cfg=cfg, crop=crop, param_specs=specs,
                               run_root=run_root, treatments=treatments[e], exe=exe)
    return out


def _spawn_ensemble(cfg: dict, thetas: list[dict], experiments=None) -> list[dict]:
    """``{exp_id: SpawnResult}`` for each parameter set, all run in one parallel batch."""
    _, crop, exe, specs, run_root, _, exps, treatments = _setup(cfg)
    experiments = list(experiments or exps)
    jobs = [dict(theta=dict(theta), exp_id=exp, cfg=cfg, crop=crop, param_specs=specs,
                 run_root=run_root, treatments=treatments[exp], exe=exe)
            for theta in thetas for exp in experiments]
    done = iter(run_many(jobs, n_workers=resolve_cores(cfg["calibrator"].get("num_cores", 0))))
    return [{exp: next(done) for exp in experiments} for _ in thetas]


def combine_runs(cfg: dict, run_dirs: list[str | Path]) -> CalibrationResult:
    """Combine results from multiple completed calibration directories."""
    from .engines import run_glue

    space, crop, exe, specs, run_root, obs, experiments, treatments = _setup(cfg)
    n_workers = resolve_cores(cfg["calibrator"].get("num_cores", 0))

    dfs = []
    for rdir in run_dirs:
        p = Path(rdir) / "design.csv"
        if not p.exists():
            raise FileNotFoundError(f"No design.csv found in {rdir}")
        df = pd.read_csv(p)
        known = set(space.names) <= set(df.columns)
        df["_start"] = (df.index == 0) & (known and _begins_with_start(df, space, cfg))
        dfs.append(df)

    combined = pd.concat(dfs, ignore_index=True)

    # Drop duplicates by parameter values
    param_cols = [n for n in space.names if n in combined.columns]
    if not param_cols:
         raise ValueError("No active parameters found in design.csv files matching config")
    
    # We round parameters slightly to avoid float representation differences when checking duplicates
    combined["_dup_key"] = combined[param_cols].apply(lambda r: tuple(np.round(r.to_numpy(), 6)), axis=1)
    combined = combined.drop_duplicates(subset=["_dup_key"])
    combined = combined.drop(columns=["_dup_key"])

    combined = combined.reset_index(drop=True)
    combined["sample_id"] = combined.index
    start = combined.pop("_start").to_numpy(dtype=bool)

    # Run GLUE on the aggregated dataset
    glue = run_glue(combined, space.names, cfg, space=space, has_start=start)

    # Evaluate the overall best theta across all experiments
    print(f"Evaluating combined best theta across all {len(experiments)} experiments...")
    best = _score_theta(glue.best_theta, experiments, cfg=cfg, crop=crop, specs=specs,
                       run_root=run_root, treatments=treatments, exe=exe, obs=obs,
                       n_workers=n_workers)

    obj_results = {glue.best_sample_id: best}

    return CalibrationResult(
        cfg=cfg,
        space=space,
        obs=obs,
        experiments=experiments,
        design=glue.design,
        obj_results=obj_results,
        best_theta=glue.best_theta,
        best=best,
        glue=glue
    )


def _year_key(exp: str) -> str:
    """Four-digit year of an experiment, so keys also sort chronologically.

    DSSAT codes are SSII<YY><NN> (four site characters, which may be digits, then a
    2-digit year and a 2-digit number): "YUKU2101" -> "2021", "US019801" -> "1998".
    Other (e.g. APSIM) names use a written-out year if there is one.
    """
    exp = str(exp)
    match = _DSSAT_ID.match(exp)
    if match is None:
        written = re.search(r"(?<!\d)(?:19|20)\d{2}(?!\d)", exp)
        if written:
            return written.group(0)
        digits = "".join(ch for ch in exp if ch.isdigit())
        if len(digits) < 2:
            return exp
        yy = int(digits[:2])
    else:
        yy = int(match.group(2))
    return str(2000 + yy if yy < 80 else 1900 + yy)


_DSSAT_ID = re.compile(r"^([A-Za-z0-9]{4})(\d{2})\d{2}$")


def _site_key(exp: str) -> str:
    match = _DSSAT_ID.match(str(exp))
    if match:
        return match.group(1)
    return "".join(ch for ch in exp if not ch.isdigit()) or exp


def _make_folds(experiments: list[str], scheme: str, seed: int,
                k: int = 5) -> list[tuple[str, list[str]]]:
    """Return ``[(fold_label, held_experiments)]`` for a CV scheme.

    ``loeo`` holds out one experiment at a time; ``year``/``site`` hold out a whole
    year/site group (more honest for transfer); ``random`` holds out random k-folds
    (``method.validation.k``, default 5).
    """
    exps = list(experiments)
    if scheme in ("loeo", "none", "", None):
        return [(e, [e]) for e in exps]
    if scheme == "year":
        groups: dict[str, list[str]] = {}
        for e in exps:
            groups.setdefault(_year_key(e), []).append(e)
        return [(f"year_{k}", v) for k, v in groups.items()]
    if scheme == "site":
        groups = {}
        for e in exps:
            groups.setdefault(_site_key(e), []).append(e)
        return [(f"site_{k}", v) for k, v in groups.items()]
    if scheme == "random":
        rng = np.random.default_rng(seed)
        shuffled = list(exps)
        rng.shuffle(shuffled)
        k = min(len(shuffled), max(2, int(k)))
        return [(f"fold_{i}", shuffled[i::k]) for i in range(k) if shuffled[i::k]]
    raise ValueError(f"Unknown validation scheme '{scheme}'. "
                     "Use loeo | year | site | random.")


def validate_cv(cfg: dict, *, scheme: str | None = None, progress=False) -> pd.DataFrame:
    """Generalised cross-validation: calibrate on train experiments, evaluate on held-out.

    ``scheme`` (or ``method.validation.scheme``): loeo | year | site | random.
    Returns a tidy table of calibration-vs-evaluation fit per fold, with a ``fold``
    label and the held-out experiment. With only a few site-years, prefer ``year``
    or ``site`` folds and read the gap between splits as your overfit signal.
    """
    space, crop, exe, specs, run_root, obs, experiments, treatments = _setup(cfg)
    scoped = [s["name"] for s in space.specs if s.get("scope") == "experiment"]
    if scoped:
        raise ValueError(
            "Cross-validation cannot transfer experiment-scoped parameters to a "
            f"held-out environment: {scoped}. Use global/cultivar scope for CV."
        )
    n_workers = resolve_cores(cfg["calibrator"].get("num_cores", 0))
    method = cfg.get("method", {})
    n = int(method.get("sample", {}).get("n", 100))
    seed = int(cfg["calibrator"].get("seed", 42))
    validation = method.get("validation", {}) or {}
    scheme = scheme or validation.get("scheme", "loeo")
    k = int(validation.get("k", 5))

    rows = []
    for label, held in _make_folds(experiments, scheme, seed, k=k):
        train = [e for e in experiments if e not in set(held)]
        if not train or not held:
            continue
        cfg_train = {**cfg, "experiments": train}
        train_space = ParameterSpace.from_config(cfg_train)
        samples = sample(train_space, n=n, engine=method.get("sample", {}).get("engine", "lhs"),
                         seed=seed, include_start=True)
        design, obj_results, _ = evaluate_design(cfg_train, samples, progress=progress)
        from .engines import run_glue
        glue = run_glue(design, train_space.names, cfg_train, space=train_space, has_start=True)
        best_theta = glue.best_theta
        cal = obj_results[glue.best_sample_id]
        ev = _score_theta(best_theta, held, cfg={**cfg, "experiments": held}, crop=crop,
                          specs=specs, run_root=run_root, treatments=treatments, exe=exe,
                          obs=obs, n_workers=n_workers)
        for uv, m in cal.per_var.items():
            rows.append({"fold": label, "held_out": ",".join(held), "split": "calibration",
                         "variable": uv, **m})
        for uv, m in ev.per_var.items():
            rows.append({"fold": label, "held_out": ",".join(held), "split": "evaluation",
                         "variable": uv, **m})
    return pd.DataFrame(rows)


def validate_loeo(cfg: dict, *, progress=False) -> pd.DataFrame:
    """Leave-one-environment-out CV (back-compat wrapper over :func:`validate_cv`)."""
    return validate_cv(cfg, scheme="loeo", progress=progress)


def _observed_weather_only(cfg: dict) -> dict:
    """Limit ``cfg`` (changed in place) to observed weather; return the known last days.

    Synthetic days (``weather.gap_fill``, ``horizon``) are switched off. DSSAT stops by
    itself when its weather ends; an adapter may need its end date moved
    (``limit_to_weather``).
    """
    weather = cfg.get("weather") or {}
    if str(weather.get("gap_fill") or "none").lower() != "none" or int(weather.get("horizon") or 0) > 0:
        logger.warning("nowcast uses observed weather only: weather.gap_fill and weather.horizon "
                       "are ignored.")
        cfg["weather"] = {**weather, "gap_fill": "none", "horizon": 0}
    from .adapters import model_adapter
    limit = getattr(model_adapter(cfg), "limit_to_weather", None)
    return limit(cfg) if limit is not None else {}


def _drop_unsimulated(observations: pd.DataFrame, weather_end: dict) -> pd.DataFrame:
    """Leave out observations after the last day with weather: no curve can reach them."""
    last = pd.Series([weather_end.get(str(exp), {}).get(int(trt), pd.NaT) for exp, trt in
                      zip(observations["exp_id"], observations["treatment"])],
                     index=observations.index, dtype="datetime64[ns]")
    late = observations["date"] > last
    for exp, rows in observations[late].groupby("exp_id"):
        logger.warning("%s: %d observation(s) of %s after the last day with weather (%s) are left out.",
                       exp, len(rows), ", ".join(sorted(set(rows["variable"].astype(str)))),
                       min(weather_end[str(exp)].values()).date())
    return observations[~late].copy()


def _last_observations(observations: pd.DataFrame) -> dict:
    """``{variable: {exp_id: {treatment: (date, mean of that day's replicates)}}}``."""
    last: dict = {}
    rows = observations[observations["kind"] == "timeseries"]
    for (variable, exp, trt), g in rows.groupby(["variable", "exp_id", "treatment"]):
        day = g["date"].max()
        last.setdefault(str(variable), {}).setdefault(exp, {})[int(trt)] = (
            pd.Timestamp(day), float(g.loc[g["date"] == day, "value"].mean()))
    return last


def nowcast(cfg: dict, as_of_date, *, progress=True) -> dict:
    """In-season run: choose the curves that fit the observations up to ``as_of_date`` best
    and follow them as far as the observed weather goes.

    Many parameter sets are simulated (``method.sample.n``, or
    ``assimilation.recalibration.recal_sample_size``) and scored against the dated
    observations up to the date, with the shares of ``objective.targets`` if set. The
    weather may continue after the last observation; no future weather is made up. The
    best parameters are saved in ``results/<name>/nowcast_state.json`` and start the next
    call.

    Returns a dict with ``best_theta`` and ``result``, and

    * ``forecast`` — ``{variable: {exp_id: table}}`` for ``forecast.variables`` when
      ``forecast.active`` is set: best curve, range and phase per day
      (see :func:`forecast.forecast_variables`),
    * ``curves`` — the chosen parameter sets with their error and weight,
    * ``targets`` — share, observations and error of each objective,
    * ``coverage`` — each observation against the span of all tested curves,
    * ``last_obs`` — ``{variable: {exp_id: {treatment: (date, value)}}}``,
    * ``weather_end`` — ``{exp_id: {treatment: date}}`` where the weather ended the run.
    """
    import json
    from copy import deepcopy
    from . import forecast as fc

    name = cfg["calibrator"]["name"]
    out_dir = Path(cfg["calibrator"].get("results_dir", "results")) / name
    out_dir.mkdir(parents=True, exist_ok=True)
    state_path = out_dir / "nowcast_state.json"

    prev_theta = None
    if state_path.exists():
        try:
            prev_theta = json.loads(state_path.read_text(encoding="utf-8")).get("theta")
        except Exception:
            prev_theta = None

    ts = pd.Timestamp(as_of_date)
    work = deepcopy(cfg)
    fc.forecast_end(work, ts)                        # reject a bad setting before the long run
    shortened = _observed_weather_only(work)
    seed_starts(work, prev_theta)                    # warm start from the last calibration
    setup = _setup(work)
    obs_all, experiments, treatments = setup[5].table, setup[6], setup[7]
    # Undated FileA scalars are end-of-season outcomes. Including them in an
    # early-season nowcast leaks future yield/biomass into the calibration.
    filtered = obs_all[obs_all["date"].notna() & (obs_all["date"] <= ts)].copy()
    filtered = _obs_table_for_units(filtered, experiments, treatments)

    # One run with the start values shows where the weather ends and what can be scored.
    start = setup[0].to_theta(setup[0].start)
    probe = _spawn_ensemble(work, [start], experiments)[0]
    weather_end = {str(exp): dict(run.weather_end) for exp, run in probe.items() if run.weather_end}
    weather_end.update({exp: {int(trt): day for trt in treatments[exp]} for exp, day in shortened.items()})
    for exp, days in weather_end.items():
        if min(days.values()) < ts.normalize():
            logger.warning("%s: the weather ends on %s, before %s; the curves stop there.",
                           exp, min(days.values()).date(), ts.date())
    filtered = _drop_unsimulated(filtered, weather_end)
    scorable = obj.build_residuals(probe, filtered, work)
    targets = obj.objective_targets(work)
    if scorable.empty:
        raise ValueError(f"No dated observation up to {ts.date()} can be compared with a simulation"
                         + (f" of {', '.join(targets)}" if targets else "") + ".")
    absent = [variable for variable in targets if variable not in set(scorable["user_var"])]
    if absent:
        logger.warning("No observations of %s up to %s: the curves are chosen from %s alone.",
                       ", ".join(absent), ts.date(), ", ".join(v for v in targets if v not in absent))
    if progress:
        print(f"Nowcast as of {ts.date()}: {len(scorable)} observations in scope", flush=True)

    work["source"] = {**work.get("source", {}), "table": filtered}
    work["diagnostics"] = {**(work.get("diagnostics") or {}), "keep_all_objectives": True}
    recal_n = ((cfg.get("assimilation") or {}).get("recalibration") or {}).get("recal_sample_size")
    if recal_n:
        work.setdefault("method", {}).setdefault("sample", {})["n"] = int(recal_n)

    result = calibrate(work, progress=progress)
    state_path.write_text(json.dumps({"as_of": str(ts.date()), "theta": result.best_theta},
                                     indent=2, default=str), encoding="utf-8")

    coverage = fc.observation_coverage(result.obj_results.values())
    outside = coverage[~coverage["inside"].astype(bool)]
    if len(outside) and len(result.obj_results) > 1:
        logger.warning(
            "%d of %d observations lie outside the range of all %d tested curves (%s). No parameter "
            "set can match them: check the observations, weather and soil, then the parameter ranges.",
            len(outside), len(coverage), len(result.obj_results),
            ", ".join(f"{v}: {n}" for v, n in outside["user_var"].value_counts().sort_index().items()))

    last_obs = _last_observations(filtered)
    forecasts = {}
    if (cfg.get("forecast") or {}).get("active", False):
        forecasts = fc.forecast_variables(work, result, last_obs=last_obs, as_of=ts)

    return {"as_of": str(ts.date()), "best_theta": result.best_theta, "result": result,
            "forecast": forecasts, "last_obs": last_obs, "weather_end": weather_end,
            "curves": fc.selected_curves(work, result), "targets": fc.target_table(work, result),
            "coverage": coverage}


def _checkpoint_dates(dates: list, freq: str) -> list:
    """Recalibration checkpoints: every observation date, or the last observation
    date in each 7-/14-day window counted from the first one."""
    dates = sorted(dates)
    window = {"weekly": 7, "biweekly": 14}.get(str(freq).lower())
    if window is None or not dates:
        return dates
    last = {(d - dates[0]).days // window: d for d in dates}
    return [last[key] for key in sorted(last)]


def assimilate(cfg: dict, *, progress=True) -> dict:
    """Run in-season data assimilation according to configuration.
    
    Supported modes:
    - "recalibration": Mid-season parameter re-estimation.
    - "forcing": Direct state replacement.
    - "enkf": Ensemble Kalman Filter.
    """
    from .engines import InSeasonRecalibrator, ForcingAssimilator, EnsembleKalmanFilter

    assim_cfg = cfg.get("assimilation", {})
    mode = assim_cfg.get("mode", "recalibration")

    # Validate the mode FIRST (before the expensive _setup): enkf / forcing are
    # uncoupled prototypes (state is never re-injected into a running DSSAT
    # simulation), so refuse to run unless the user explicitly opts in.
    if mode not in ("recalibration", "enkf", "forcing"):
        raise ValueError(f"Unknown assimilation mode '{mode}'. "
                         "Expected: recalibration | enkf | forcing.")
    if mode in ("enkf", "forcing") and not assim_cfg.get("allow_uncoupled", False):
        raise NotImplementedError(
            f"Assimilation mode '{mode}' is an UNCOUPLED prototype: the updated state "
            "is not fed back into a running DSSAT simulation, so its output is "
            "illustrative only. Set assimilation.allow_uncoupled: true to run it "
            "anyway, or use mode: recalibration (the coupled in-season path)."
        )
    if mode in ("enkf", "forcing"):
        logger.warning("Running UNCOUPLED assimilation mode '%s' — output is "
                       "illustrative only (not coupled to DSSAT state).", mode)

    setup = _setup(cfg)
    space, crop, exe, specs, run_root, obs, experiments, treatments = setup
    _warn_unmatched(obs, cfg)

    if progress:
        print(f"Starting in-season data assimilation (mode: {mode})...", flush=True)

    results = {}

    if mode == "recalibration":
        obs_df = obs.table
        valid_dates = obs_df[obs_df["date"].notna()]["date"].dt.date.unique()
        valid_dates = sorted(valid_dates)
        
        if not valid_dates:
            logger.warning("No time-series observations found for recalibration.")
            return {}
            
        freq = assim_cfg.get("recalibration", {}).get("update_frequency", "on_observation")
        valid_dates = _checkpoint_dates(valid_dates, freq)

        engine = InSeasonRecalibrator(cfg)
        warm_start = assim_cfg.get("recalibration", {}).get("warm_start", True)
        trace = []
        prev_theta = None
        for d in valid_dates:
            if progress:
                print(f"  Recalibrating at checkpoint date: {d}", flush=True)
            best_theta = engine.recalibrate(obs_df, d,
                                            warm_start_theta=prev_theta if warm_start else None)
            trace.append({"date": d, "theta": best_theta})
            prev_theta = best_theta

        results = {
            "mode": mode,
            "trace": trace,
            "final_theta": trace[-1]["theta"] if trace else None
        }
        
    elif mode == "forcing":
        engine = ForcingAssimilator(cfg)
        obs_df = obs.table
        dated_obs = obs_df[obs_df["date"].notna()].sort_values("date")
        
        state_history = []
        current_state = {}
        
        for _, r in dated_obs.iterrows():
            current_state = engine.apply(current_state, {
                "variable": r["variable"],
                "value": r["value"],
                "confidence": r["weight"] if not pd.isna(r["weight"]) else 1.0
            })
            state_history.append({
                "date": r["date"],
                "variable": r["variable"],
                "state": current_state.copy()
            })
            
        results = {
            "mode": mode,
            "state_history": state_history,
            "final_state": current_state
        }
        
    elif mode == "enkf":
        engine = EnsembleKalmanFilter(cfg)
        obs_df = obs.table
        n_ens = engine.n_ensemble
        n_vars = len(engine.state_vars)
        ensemble = np.random.default_rng(42).normal(loc=1.0, scale=0.2, size=(n_ens, n_vars))
        
        dated_obs = obs_df[obs_df["date"].notna()].sort_values("date")
        filter_history = []
        
        for _, r in dated_obs.iterrows():
            var = r["variable"]
            if var in engine.state_vars:
                obs_val = r["value"]
                obs_sig = r["sigma"] if not pd.isna(r["sigma"]) else 0.1
                
                ensemble = engine.assimilate(ensemble, var, obs_val, obs_sig)
                
                filter_history.append({
                    "date": r["date"],
                    "variable": var,
                    "mean_state": ensemble.mean(axis=0).tolist(),
                    "std_state": ensemble.std(axis=0).tolist()
                })
                
        results = {
            "mode": mode,
            "filter_history": filter_history,
            "final_ensemble_mean": ensemble.mean(axis=0).tolist()
        }
        
    return results


def combined_mode(cfg: dict, *, progress=True) -> dict:
    """Run combined mode: parameter calibration followed by in-season state assimilation."""
    if progress:
        print("=== Step 1: Base Parameter Calibration ===", flush=True)
    cal_result = calibrate(cfg, progress=progress)
    
    if progress:
        print("=== Step 2: In-Season State Assimilation ===", flush=True)
    from copy import deepcopy
    cfg_assim = deepcopy(cfg)

    seed_starts(cfg_assim, cal_result.best_theta)

    assim_results = assimilate(cfg_assim, progress=progress)
    
    return {
        "calibration": cal_result,
        "assimilation": assim_results
    }
