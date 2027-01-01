"""Configuration loading: ``environment > YAML > built-in default``.

A run is described by one YAML file (see ``config_hemp.yaml``). This module
loads it, merges defaults, applies a handful of environment overrides, and
offers small helpers to enumerate the *active* parameters and resolve paths.

Design choice: the config is kept as plain nested dicts (not bespoke classes) so
it round-trips to YAML/JSON unchanged and the manifest of a run is just the dict.
"""

from __future__ import annotations

import os
import warnings
from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml

# Minimal built-in defaults; the YAML supplies the rest.
DEFAULTS: dict[str, Any] = {
    "calibrator": {
        "name": "run",
        "seed": 42,
        "workdir": "results/_workdir",   # DSSAT spawn scratch lives under results/
        "results_dir": "results",
        "figures_dir": "figures",        # all PNGs collected here, by run name
        "dssat_exe": "",
        "dssat_dir": "C:/DSSAT48",
        "num_cores": 0,
        "cache_spawns": True,
        "cache_evaluations": True,
        "evaluation_cache_dir": "",
        "evaluation_cache_salt": "",
        "keep_run_dirs": False,
    },
    "method": {
        "preset": "C",
        "sample": {"engine": "lhs", "n": 200},
        "validation": {"scheme": "none"},
    },
    "objective": {"weighting": "unified", "weights": {}, "error_model": {},
                  "likelihood": {"type": "gaussian"},
                  "model_discrepancy": {},
                  "ignore_zero_observations": [],
                  "missing_simulation_policy": "penalize",
                  "timeseries_after_simulation_policy": "missing"},
    "parameters": {},
    "crops": [],
    "experiments": [],
    # Execution backend: native keeps the historic local subprocess wrapper;
    # cropmodel_runtime delegates DSSAT spawning and DSSBatch writing to the shared engine.
    "execution": {"backend": "native"},
    # Shared FileX/genotype template directory for synthesized experiments and
    # new-crop scaffolding. Empty means DSSAT_TEMPLATE_DIR, then the installed
    # cropmodel_runtime templates directory.
    "templates": {"template_dir": ""},
    # Parameter-file gating safety (dssatcal model): CUL free, ECO gated, SPE blocked.
    # Set species: free only for new-species adaptation from an analog template.
    "gating": {"cultivar": "free", "ecotype": "gated", "species": "blocked"},
    # Optional: take planting date (and, future, other events) from ingested
    # farm-management rows and set them as FileX inputs instead of calibrating.
    "management_options": {"use_source_planting_date": False},
    # Optional weather-driver layer (default 'file' = use DSSAT's own .WTH).
    "weather": {"provider": "file", "gap_fill": "none", "horizon": 0,
                "cache_dir": "weather_cache"},
    # Optional soil acquisition for synthesized/new-site experiments. The real
    # experiment path keeps using DSSAT's installed Soil/ by default.
    "soil": {"provider": "file", "source": "ssurgo", "cache_dir": "soil_cache"},
    # Optional in-season prediction: best-fitting curve with the range of the next best.
    "forecast": {"active": False, "variables": ["LAID"], "n_ensemble": 30,
                 "curve_weighting": "none", "curve_weight_power": 2, "end": "weather",
                 "anchor_continuity": True, "decay_days": 21},
    # Optional identifiability + structural-adequacy diagnostics after a run.
    "diagnostics": {"active": False},
    "observation_sources": {},
    "fusion": {
        "conflict_resolution": "keep_all",
        "source_priority": []
    },
    "assimilation": {
        # `active: true` makes ``run_calibration.py`` run the assimilation step
        # (equivalently, pass ``--assimilate``).
        "active": False,
        # Only "recalibration" is coupled to DSSAT: it re-estimates parameters from
        # the observations received so far by re-running the calibration pipeline.
        # "enkf" and "forcing" are UNCOUPLED prototypes — the updated state is never
        # re-injected into a running DSSAT simulation, so their output is
        # illustrative only. They refuse to run unless `allow_uncoupled: true`.
        "mode": "recalibration",          # recalibration | enkf | forcing
        "allow_uncoupled": False,
        "recalibration": {
            "engine": "glue",             # estimator used at each checkpoint
            "recal_sample_size": 100,     # design size per checkpoint (kept small for speed)
            "warm_start": True,           # seed each checkpoint with the previous best theta
            "update_frequency": "on_observation",   # on_observation | weekly | biweekly
        },
        "enkf": {                         # PROTOTYPE / uncoupled (see allow_uncoupled)
            "n_ensemble": 50,
            "inflation": 1.05,
            "state_variables": ["LAID", "CWAD"],
        },
        "forcing": {                      # PROTOTYPE / uncoupled (see allow_uncoupled)
            "min_confidence": 0.8,
            "smoothing": True,
        },
    },
    # Sparse-data cultivar/species tools. All are opt-in transforms or helper
    # engines; the default remains the simple GLUE path.
    "sparse": {
        "delta_from_analog": {"active": False},
        "hierarchical_priors": {"active": False},
        "trait_priors": {"active": False},
        "identifiability_gate": {"active": False},
        "observation_design": {"active": False},
    },
}

# Environment overrides: ENV name -> (section, key)
_ENV_OVERRIDES = {
    "DSSATCAL_DSSAT_EXE": ("calibrator", "dssat_exe"),
    "DSSATCAL_DSSAT_DIR": ("calibrator", "dssat_dir"),
    "DSSATCAL_NUM_CORES": ("calibrator", "num_cores"),
    "DSSATCAL_WORKDIR": ("calibrator", "workdir"),
    "DSSATCAL_RESULTS_DIR": ("calibrator", "results_dir"),
    "DSSATCAL_HEMP_DIR": ("source", "hemp_dir"),
    "DSSAT_TEMPLATE_DIR": ("templates", "template_dir"),
}


def _deep_merge(base: dict, over: dict) -> dict:
    out = deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = deepcopy(v)
    return out


def load_config(path: str | Path, *, validate: bool = True) -> dict:
    """Load a config YAML, merge defaults, apply env overrides, and validate.

    Set ``validate=False`` to skip the schema check (e.g. when building a config
    incrementally before all fields are populated).
    """
    path = Path(path)
    with open(path, "r", encoding="utf-8") as fh:
        user = yaml.safe_load(fh) or {}
    cfg = _deep_merge(DEFAULTS, user)

    for env, (sec, key) in _ENV_OVERRIDES.items():
        val = os.environ.get(env)
        if val is not None and val != "":
            cfg.setdefault(sec, {})
            cfg[sec][key] = int(val) if key == "num_cores" else val

    cfg["_config_path"] = str(path.resolve())
    if validate:
        validate_config(cfg)
    return cfg


# Allowed vocabularies, kept here so both the validator and the docs cite one
# source. These mirror the Python engine code paths (and the R twin).
PRESETS = {"A", "B", "C", "D", "CUSTOM"}
WEIGHTING_MODES = {
    "unified", "sigma", "user", "count_scale", "site_variable", "agmip_wls",
}
CV_SCHEMES = {"none", "loeo", "year", "site", "random"}
PRIOR_DISTS = {"uniform", "normal", "lognormal", "triangular"}
GATING_LEVELS = {"free", "gated", "blocked"}
EXECUTION_BACKENDS = {"native", "cropmodel_runtime"}
ASSIMILATION_MODES = {"recalibration", "enkf", "forcing"}
BAYES_ENGINES = {"glue", "smc_pf", "mcmc", "dream", "es_mda", "bayesopt",
                 "abc_smc", "history", "none", ""}
OPTIMIZER_ENGINES = {"nelder_mead", "neldermead", "nm", "diffevo", "de",
                     "cmaes", "cma_es", "cma", "none", ""}
PARAMETER_SCOPES = {
    "global", "shared", "pooled", "pool",
    "experiment", "experiments", "per_experiment", "per-experiment",
    "experiment_specific", "experiment-specific", "local",
    "cultivar", "cultivars", "per_cultivar", "per-cultivar",
    "cultivar_specific", "cultivar-specific",
}


# Keys each section understands ("" is the top level, "parameters.*" one parameter).
# Used only to catch misspellings; keep in step with the R twin's ``.CONFIG_KEYS``.
CONFIG_KEYS: dict[str, str] = {
    "": "apsim assimilation calibration_treatments calibration_treatments_by_experiment "
        "calibrator crops cross_validation diagnostics engine execution experiments "
        "filex_overrides forecast fusion gating management_options metadata method model "
        "objective observation_sources parameter_defaults parameters platform runtime soil "
        "source sparse templates weather",
    "calibrator": "batch_size cache_evaluations cache_spawns calibration_treatments_by_experiment "
        "dssat_dir dssat_exe eval_cache_dir evaluation_cache_dir evaluation_cache_salt "
        "figures_dir keep_run_dirs name num_cores results_dir seed spawn_timeout wls_probe_n workdir",
    "method": "bayesian multiobjective optimizer preset sample select sensitivity staged staging "
        "surrogate validation",
    "method.sample": "active engine include_start n",
    "method.validation": "k scheme",
    "method.bayesian": "adapt_interval batch_size behavioural_quantile burn_in chain_update engine "
        "ensemble_size eps ess_frac implausibility implausibility_cutoff iterations "
        "kernel_floor kernel_scale min_accept move_kernel mutation_scale n n_chains "
        "n_generations n_init n_iter n_particles n_per_wave n_steps n_walkers oversample "
        "pad_frac proposal_scale refocus_quantile sampler snooker target_accept thin "
        "threshold_quantile waves xi",
    "method.optimizer": "active engine eval_batch_size maxiter popsize restarts tol",
    "method.multiobjective": "engine n_gen pop_size variables",
    "method.sensitivity": "active auto_activate engine keep levels n_base rel_threshold trajectories",
    "method.select": "active engine maxiter optimizer restarts",
    "method.surrogate": "active engine model n_candidates n_train top_k",
    "method.staged": "active stages",
    "method.staging": "freeze_groups freeze_params",
    "objective": "drop_zero_observations error_model ignore_zero_observations likelihood "
        "max_bias_penalty missing_simulation_penalty missing_simulation_policy "
        "missing_simulation_standardized_penalty model_discrepancy obs_autocorr score_metric "
        "targets timeseries_after_simulation_policy weighting weights",
    "objective.likelihood": "delta df nu type",
    "objective.max_bias_penalty": "lambda power sigma target tolerance variable weight",
    "objective.model_discrepancy": "default relative value variables",
    "execution": "backend",
    "gating": "cultivar ecotype species",
    "forecast": "active anchor_continuity curve_weight_power curve_weighting decay_days end "
        "n_ensemble treatment variables",
    "diagnostics": "active keep_all_objectives",
    "fusion": "conflict_resolution source_priority",
    "assimilation": "active allow_uncoupled enkf forcing mode recalibration",
    "assimilation.recalibration": "engine recal_sample_size update_frequency warm_start",
    "cross_validation": "enabled final_model final_theta k overfit_threshold report seed strategy",
    "parameters.*": "active apsim_operation apsim_path apsim_type base_name cultivar "
        "cultivar_anchors cultivar_codes cultivars daily_average description dssat exp_id field "
        "filex_field filex_section fixed fixed_cultivars group max max_by_cultivar "
        "maxs_by_cultivar min min_by_cultivar mins_by_cultivar name note notes op operation "
        "pooling prior reference role scope section series soil sources spe_index spe_key stage "
        "start start_by_cultivar start_by_experiment starts_by_cultivar step target "
        "token_index type unit units",
    "parameters.*.prior": "center dist mean mode mu sd",
}


def _edit_distance(a: str, b: str) -> int:
    """Edits between two words; swapping two neighbouring letters counts as one."""
    rows = [list(range(len(b) + 1))]
    for i, ca in enumerate(a, 1):
        row = [i]
        for j, cb in enumerate(b, 1):
            best = min(rows[-1][j] + 1, row[-1] + 1, rows[-1][j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                best = min(best, rows[-2][j - 2] + 1)
            row.append(best)
        rows.append(row)
    return rows[-1][-1]


def _misspelled_keys(cfg: dict) -> tuple[list[str], list[str]]:
    """``(errors, unknown)``: keys one slip away from a real one, and other unknown keys.

    A near miss (``wieghting``) would silently leave the default in force, so it is an
    error. A key that resembles nothing may be the user's own annotation.
    """
    errors: list[str] = []
    unknown: list[str] = []

    def check(block, section: str, label: str) -> None:
        if not isinstance(block, dict):
            return
        known = CONFIG_KEYS[section].split()
        for key in block:
            key = str(key)
            if key in known or key.startswith("_"):
                continue
            path = f"{label}.{key}" if label else key
            distance, guess = min((_edit_distance(key.lower(), k), k) for k in known)
            if len(key) >= 3 and distance <= (2 if len(key) >= 8 else 1):
                errors.append(f"unknown key '{path}'; did you mean '{guess}'?")
            else:
                unknown.append(path)

    for section in CONFIG_KEYS:
        if section.startswith("parameters."):
            continue
        block = cfg
        for part in filter(None, section.split(".")):
            block = block.get(part) if isinstance(block, dict) else None
        check(block, section, section)
    for group, params in (cfg.get("parameters") or {}).items():
        for name, spec in (params.items() if isinstance(params, dict) else ()):
            label = f"parameters.{group}.{name}"
            check(spec, "parameters.*", label)
            check(spec.get("prior") if isinstance(spec, dict) else None,
                  "parameters.*.prior", f"{label}.prior")
    return errors, unknown


def validate_config(cfg: dict) -> dict:
    """Validate a merged config, raising ``ValueError`` listing *all* problems.

    Catches the mistakes that would otherwise fail deep in a long run (or, worse,
    run silently wrong): unknown engine/preset/weighting vocabulary, inverted or
    non-numeric parameter bounds, start values outside their bounds, unknown prior
    distributions, misspelled keys, and an empty active-parameter set (nothing to
    calibrate). Unknown keys that resemble no known one only raise a warning.
    Returns ``cfg`` unchanged on success so it composes: ``cfg = validate_config(cfg)``.
    """
    errors, unknown = _misspelled_keys(cfg)
    if unknown:
        warnings.warn("Configuration keys that nothing reads: " + ", ".join(unknown),
                      UserWarning, stacklevel=2)

    def _is_num(x) -> bool:
        return isinstance(x, (int, float)) and not isinstance(x, bool)

    method = cfg.get("method", {}) or {}
    preset = str(method.get("preset", "C")).upper()
    if preset not in PRESETS:
        errors.append(f"method.preset '{preset}' is not one of {sorted(PRESETS)}.")

    scheme = str((method.get("validation", {}) or {}).get("scheme", "none")).lower()
    if scheme not in CV_SCHEMES:
        errors.append(f"method.validation.scheme '{scheme}' is not one of {sorted(CV_SCHEMES)}.")

    weighting = str((cfg.get("objective", {}) or {}).get("weighting", "unified")).lower()
    if weighting not in WEIGHTING_MODES:
        errors.append(f"objective.weighting '{weighting}' is not one of {sorted(WEIGHTING_MODES)}.")
    missing_policy = str(
        (cfg.get("objective", {}) or {}).get("missing_simulation_policy", "penalize")
    ).lower()
    if missing_policy not in {"penalize", "reject"}:
        errors.append(
            "objective.missing_simulation_policy "
            f"'{missing_policy}' is not one of ['penalize', 'reject']."
        )
    late_series_policy = str(
        (cfg.get("objective", {}) or {}).get(
            "timeseries_after_simulation_policy", "missing"
        )
    ).lower()
    if late_series_policy not in {"carry_forward", "missing"}:
        errors.append(
            "objective.timeseries_after_simulation_policy "
            f"'{late_series_policy}' is not one of ['carry_forward', 'missing']."
        )

    try:
        from .objective import _autocorr_settings
        _autocorr_settings(cfg)
    except ValueError as exc:
        errors.append(str(exc))

    from .objective import TARGETS_WITH_STAGES, objective_targets
    try:
        if objective_targets(cfg) and (method.get("staged") or {}).get("active", False):
            errors.append(TARGETS_WITH_STAGES)
    except ValueError as exc:
        errors.append(str(exc))

    from .forecast import CURVE_WEIGHTINGS, forecast_end
    fcfg = cfg.get("forecast", {}) or {}
    curve_weighting = str(fcfg.get("curve_weighting") or "none").lower()
    if curve_weighting not in CURVE_WEIGHTINGS:
        errors.append(f"forecast.curve_weighting '{curve_weighting}' is not one of {list(CURVE_WEIGHTINGS)}.")
    power = fcfg.get("curve_weight_power", 2)
    if not _is_num(power) or power <= 0:
        errors.append(f"forecast.curve_weight_power must be a number above 0 (got {power!r}).")
    try:
        forecast_end(cfg, "2000-01-01")
    except ValueError as exc:
        errors.append(str(exc))

    backend = str((cfg.get("execution", {}) or {}).get("backend", "native")).lower()
    if backend not in EXECUTION_BACKENDS:
        errors.append(f"execution.backend '{backend}' is not one of {sorted(EXECUTION_BACKENDS)}.")

    mode = str((cfg.get("assimilation", {}) or {}).get("mode", "recalibration")).lower()
    if mode not in ASSIMILATION_MODES:
        errors.append(f"assimilation.mode '{mode}' is not one of {sorted(ASSIMILATION_MODES)}.")

    be = str((method.get("bayesian", {}) or {}).get("engine", "glue")).lower()
    if be not in BAYES_ENGINES:
        errors.append(f"method.bayesian.engine '{be}' is not one of "
                      f"{sorted(BAYES_ENGINES - {''})}.")
    oe = str((method.get("optimizer", {}) or {}).get("engine", "none")).lower()
    if oe not in OPTIMIZER_ENGINES:
        errors.append(f"method.optimizer.engine '{oe}' is not one of "
                      f"{sorted(OPTIMIZER_ENGINES - {''})}.")

    for lvl in ("cultivar", "ecotype", "species"):
        g = str((cfg.get("gating", {}) or {}).get(lvl, "free")).lower()
        if g not in GATING_LEVELS:
            errors.append(f"gating.{lvl} '{g}' is not one of {sorted(GATING_LEVELS)}.")

    cores = (cfg.get("calibrator", {}) or {}).get("num_cores", 0)
    if not (_is_num(cores) and int(cores) >= 0):
        errors.append(f"calibrator.num_cores must be an integer >= 0 (got {cores!r}).")

    # Per-parameter bounds / start / prior, over ALL declared parameters.
    n_active = 0
    for group, params in (cfg.get("parameters") or {}).items():
        if not isinstance(params, dict):
            continue
        for name, spec in params.items():
            if not isinstance(spec, dict):
                errors.append(f"parameters.{group}.{name} must be a mapping.")
                continue
            tag = f"parameters.{group}.{name}"
            lo, hi = spec.get("min"), spec.get("max")
            if not _is_num(lo) or not _is_num(hi):
                errors.append(f"{tag}: min/max must both be numeric (got min={lo!r}, max={hi!r}).")
            elif lo >= hi:
                errors.append(f"{tag}: min ({lo}) must be < max ({hi}).")
            start = spec.get("start")
            if start is not None and _is_num(lo) and _is_num(hi) and _is_num(start):
                if not (lo <= start <= hi):
                    errors.append(f"{tag}: start ({start}) is outside [min={lo}, max={hi}].")
            scoped_fields = {
                field: spec.get(f"{field}_by_cultivar", {}) or {}
                for field in ("min", "max", "start")
            }
            scoped_cultivars = set().union(
                *(values.keys() for values in scoped_fields.values() if isinstance(values, dict))
            )
            for cultivar in sorted(scoped_cultivars):
                scoped_lo = scoped_fields["min"].get(cultivar, lo)
                scoped_hi = scoped_fields["max"].get(cultivar, hi)
                scoped_start = scoped_fields["start"].get(cultivar, start)
                scoped_tag = f"{tag}[{cultivar}]"
                if not _is_num(scoped_lo) or not _is_num(scoped_hi):
                    errors.append(f"{scoped_tag}: scoped min/max must both be numeric.")
                    continue
                if _is_num(lo) and _is_num(hi) and (
                    scoped_lo < lo or scoped_hi > hi
                ):
                    errors.append(
                        f"{scoped_tag}: scoped bounds [{scoped_lo}, {scoped_hi}] "
                        f"must stay within declared bounds [{lo}, {hi}]."
                    )
                if scoped_lo >= scoped_hi:
                    errors.append(
                        f"{scoped_tag}: scoped min ({scoped_lo}) must be < max ({scoped_hi})."
                    )
                if scoped_start is not None and _is_num(scoped_start):
                    if not (scoped_lo <= scoped_start <= scoped_hi):
                        errors.append(
                            f"{scoped_tag}: scoped start ({scoped_start}) is outside "
                            f"[min={scoped_lo}, max={scoped_hi}]."
                        )
            prior = spec.get("prior")
            if isinstance(prior, dict):
                dist = str(prior.get("dist", "uniform")).lower()
                if dist not in PRIOR_DISTS:
                    errors.append(f"{tag}: prior.dist '{dist}' is not one of {sorted(PRIOR_DISTS)}.")
            step = spec.get("step")
            if step is not None:
                if not _is_num(step) or float(step) <= 0:
                    errors.append(f"{tag}: step must be a positive number (got {step!r}).")
            scope = str(spec.get("scope", spec.get("pooling", "global"))).lower()
            if scope not in PARAMETER_SCOPES:
                errors.append(f"{tag}: scope '{scope}' is not one of {sorted(PARAMETER_SCOPES)}.")
            if scope in {"experiment", "experiments", "per_experiment", "per-experiment",
                         "experiment_specific", "experiment-specific", "local"} and not cfg.get("experiments"):
                errors.append(f"{tag}: scope '{scope}' requires at least one configured experiment.")
            if spec.get("active", False):
                n_active += 1
                gate_by_group = {
                    "genetic_cultivar": "cultivar",
                    "genetic_ecotype": "ecotype",
                    "genetic_species": "species",
                }
                base_group = str(group).replace("_by_cultivar", "")
                gate_name = gate_by_group.get(base_group)
                if gate_name:
                    gate = str((cfg.get("gating", {}) or {}).get(gate_name, "free")).lower()
                    if gate == "blocked" or (gate_name == "species" and gate != "free"):
                        required = "free" if gate_name == "species" else "free or gated"
                        errors.append(
                            f"{tag}: active {gate_name} parameter conflicts with "
                            f"gating.{gate_name}='{gate}'; use {required}."
                        )

    if n_active == 0:
        errors.append("No active parameters: at least one parameter must have "
                      "`active: true` to calibrate.")

    if errors:
        raise ValueError(
            "Invalid configuration ({} problem{}):\n  - {}".format(
                len(errors), "s" if len(errors) != 1 else "", "\n  - ".join(errors))
        )
    return cfg


def active_parameters(cfg: dict) -> list[dict]:
    """Flatten the ``parameters`` block to the list of ACTIVE parameter specs.

    Each returned dict carries: ``group``, ``name``, ``min``, ``max``, ``start``,
    plus any extra spec keys (``prior``, ``role``, ``type``, ``dssat`` ...).
    """
    out = []
    for group, params in (cfg.get("parameters") or {}).items():
        if not isinstance(params, dict):
            continue
        for name, spec in params.items():
            if not isinstance(spec, dict) or not spec.get("active", False):
                continue
            rec = {"group": group, "name": name}
            rec.update(spec)
            out.append(rec)
    return out


def fixed_parameters(cfg: dict) -> list[dict]:
    """Flatten specs marked ``fixed: true`` but not active.

    Fixed parameters are written into every DSSAT spawn using their configured
    ``start`` value, but they are not optimizer dimensions. This is useful for
    staged workflows: e.g. apply a calibrated phenology baseline before fitting
    biomass parameters.
    """
    out = []
    for group, params in (cfg.get("parameters") or {}).items():
        if not isinstance(params, dict):
            continue
        for name, spec in params.items():
            if not isinstance(spec, dict) or not spec.get("fixed", False):
                continue
            if spec.get("active", False):
                fixed_cultivars = spec.get("fixed_cultivars")
                if not fixed_cultivars:
                    continue
                rec = {"group": group, "name": name, "active": False}
                rec.update(spec)
                rec["active"] = False
                rec["cultivars"] = list(fixed_cultivars)
                rec.pop("fixed_cultivars", None)
                out.append(rec)
                continue
            rec = {"group": group, "name": name, "active": False}
            rec.update(spec)
            out.append(rec)
    return out


def freeze_parameter(spec: dict) -> None:
    """Hold one previously active parameter at its ``start`` value (in place).

    ``active: false`` alone is not enough: an inactive parameter that is not also
    ``fixed`` is never written to the model, so the run silently falls back to
    the value in the genotype/template file.
    """
    spec["active"] = False
    spec["fixed"] = True
    also_fixed = spec.pop("fixed_cultivars", None)
    if also_fixed and spec.get("cultivars"):
        cultivars = spec["cultivars"]
        cultivars = [cultivars] if isinstance(cultivars, str) else list(cultivars)
        spec["cultivars"] = list(dict.fromkeys([*cultivars, *also_fixed]))


def all_parameters(cfg: dict) -> list[dict]:
    """Every declared parameter (active or not) — for documentation / start values."""
    out = []
    for group, params in (cfg.get("parameters") or {}).items():
        if not isinstance(params, dict):
            continue
        for name, spec in params.items():
            if isinstance(spec, dict):
                rec = {"group": group, "name": name}
                rec.update(spec)
                out.append(rec)
    return out


def crop_for(cfg: dict, code: str) -> dict:
    """Return the crop block matching a 2-letter DSSAT code (first crop if one)."""
    crops = cfg.get("crops") or []
    for c in crops:
        if c.get("code") == code:
            return c
    return crops[0] if crops else {}


def _workspace_dssat_root() -> Path | None:
    """Find a sibling DSSAT48 install without assuming a host operating system."""
    here = Path(__file__).resolve()
    candidates = []
    if len(here.parents) > 3:
        candidates.append(here.parents[3] / "DSSAT48")
    candidates.extend([
        Path.cwd().resolve().parent / "DSSAT48",
        Path.cwd().resolve() / "DSSAT48",
    ])
    for candidate in dict.fromkeys(candidates):
        if candidate.is_dir():
            return candidate
    return None


def resolve_dssat_root(cfg: dict) -> Path:
    """Resolve DSSAT root, falling back only from empty/cross-platform defaults."""
    configured = str((cfg.get("calibrator") or {}).get("dssat_dir", "") or "")
    path = Path(configured) if configured else None
    if path is not None and path.is_dir():
        return path
    cross_platform = (
        not configured
        or configured.replace("\\", "/").rstrip("/").lower() == "c:/dssat48"
        or (os.name != "nt" and len(configured) >= 2 and configured[1] == ":")
    )
    discovered = _workspace_dssat_root() if cross_platform else None
    return discovered if discovered is not None else (path or Path("C:/DSSAT48"))


def resolve_exe(cfg: dict) -> Path:
    """Resolve the DSSAT executable across native Windows and POSIX installs.

    A discoverable native executable takes precedence over a foreign-platform
    configured path.  If discovery finds nothing, retain the configured path
    (including custom executable names) so validation can report it faithfully.
    """
    exe_value = str((cfg.get("calibrator") or {}).get("dssat_exe", "") or "")
    explicit = Path(exe_value) if exe_value else None
    if explicit is not None and explicit.is_file():
        return explicit
    cross_platform_explicit = (
        explicit is None
        or (os.name != "nt" and len(exe_value) >= 2 and exe_value[1] == ":")
    )
    if explicit is not None and not cross_platform_explicit:
        return explicit
    root = resolve_dssat_root(cfg)
    # The Rust version (dssat-csm) counts when the folder has no Fortran version.
    candidates = [root / name for name in ("dscsm048", "DSCSM048.EXE", "dscsm048.exe",
                                           "dssat-csm", "dssat-csm.exe")]
    discovered = next((candidate for candidate in candidates if candidate.is_file()), None)
    if discovered is not None:
        return discovered
    return explicit if explicit is not None else candidates[0]


def resolve_dssat_paths(cfg: dict) -> dict[str, Path]:
    """Resolve the DSSAT48 install layout used by every spawn.

    The calibrator treats ``dssat_dir`` as the single root for the binary,
    ``Genotype/``, ``Weather/`` and ``Soil/``. Callers can still override the
    executable with ``calibrator.dssat_exe`` when using a custom compiled model.
    """
    root = resolve_dssat_root(cfg)
    return {
        "root": root,
        "exe": resolve_exe(cfg),
        "genotype": root / "Genotype",
        "weather": root / "Weather",
        "soil": root / "Soil",
    }


def _workspace_template_dir() -> Path:
    """Return the installed runtime package's owned template directory."""
    import cropmodel_runtime
    return Path(cropmodel_runtime.__file__).resolve().parent / "templates"


def resolve_template_dir(cfg: dict | None = None, *, required: bool = False) -> Path | None:
    """Resolve the shared ``dssat_templates`` directory.

    Precedence is ``DSSAT_TEMPLATE_DIR`` / ``templates.template_dir`` /
    top-level ``template_dir`` / the installed cropmodel_runtime templates folder.
    Returns ``None`` when no template directory is configured or discoverable,
    unless ``required`` is true.
    """
    cfg = cfg or {}
    configured = (
        os.environ.get("DSSAT_TEMPLATE_DIR")
        or (cfg.get("templates") or {}).get("template_dir")
        or cfg.get("template_dir")
    )
    if configured:
        return Path(configured)

    default = _workspace_template_dir()
    if default.exists():
        return default
    if required:
        raise FileNotFoundError(
            "Shared DSSAT template directory not found. Set DSSAT_TEMPLATE_DIR "
            "or templates.template_dir."
        )
    return None
