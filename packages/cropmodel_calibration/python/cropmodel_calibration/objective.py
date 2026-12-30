"""Multi-variable, multi-experiment objective: align sim vs observed and score.

Two alignment paths (see CONCEPT.md §8):

* **scalars / phenology** come straight from ``Evaluate.OUT`` (DSSAT pairs its
  own simulated & measured columns, e.g. ``ADAPS``/``ADAPM``), so no date math.
* **time-series** are matched from ``PlantGro.OUT`` to the FileT/CSV observations
  by (treatment, date), averaging replicate observations.

Scoring exposes both a minimisation ``score`` (per the configured weighting mode)
and a maximisation ``loglik`` (sigma-weighted Gaussian) so optimisers/GLUE and
the Bayesian engines share one residual table. Per-variable goodness-of-fit
metrics reuse the gridded tutorial's set: RMSE, nRMSE%, MBE, Willmott d, EF, R².
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field

import numpy as np
import pandas as pd


def variable_maps(cfg: dict):
    ts = (cfg.get("engine", {}) or {}).get("timeseries_outputs", {}) or {}
    sc = (cfg.get("engine", {}) or {}).get("scalar_outputs", {}) or {}
    return ts, sc, {v: k for k, v in ts.items()}, {v: k for k, v in sc.items()}


TARGETS_WITH_STAGES = ("objective.targets cannot be combined with method.staged: each stage names "
                       "the variables it is fitted to.")


def _output_names(cfg: dict) -> dict[str, str] | None:
    """Every name an output can be configured by -> its own name (``user_var``).

    ``None`` for platforms whose outputs are not listed in the configuration.
    """
    from .adapters import model_platform
    ts, sc, ts_inv, sc_inv = variable_maps(cfg)
    names = {}
    platform = model_platform(cfg)
    if platform == "apsim_ng":
        from .adapters.apsim import _report_blocks
        for block in _report_blocks(cfg):
            for variable in block.get("variables") or block.get("columns") or []:
                names[str(variable)] = str(variable)
    elif platform != "dssat":
        return None
    for inverse in (sc_inv, ts_inv):
        names.update({str(model): str(own) for model, own in inverse.items()})
    names.update({str(own): str(own) for own in (*sc, *ts)})
    return names


def objective_targets(cfg: dict) -> dict[str, float]:
    """Calibration objectives and their shares: ``{variable: share}``, summing to 1.

    ``objective.targets`` is a mapping such as ``{LAI: 0.5, biomass: 0.5}`` or a list
    (equal shares). A variable goes by its own or its model name in
    ``engine.timeseries_outputs`` / ``scalar_outputs``; APSIM report variables work too.
    Returns ``{}`` when no targets are set: ``objective.weighting`` then decides.
    """
    objective = cfg.get("objective", {}) or {}
    raw = objective.get("targets")
    if raw is None or (not isinstance(raw, (str, int, float)) and not len(raw)):
        return {}
    if isinstance(raw, (str, int, float)):
        raw = [raw]
    pairs = list(raw.items()) if isinstance(raw, dict) else [(name, 1.0) for name in raw]
    if objective.get("weights"):
        raise ValueError("objective.targets and objective.weights both set the balance between "
                         "variables; keep one of them.")
    weighting = str(objective.get("weighting", "unified")).lower()
    if weighting not in ("unified", "user"):
        raise ValueError(f"objective.targets sets the balance between variables, so it cannot be "
                         f"combined with objective.weighting: {weighting}.")
    known = _output_names(cfg)
    shares: dict[str, float] = {}
    for name, share in pairs:
        own = str(name) if known is None else known.get(str(name))
        if own is None:
            raise ValueError(f"objective.targets: '{name}' is not a configured output. "
                             f"Available: {', '.join(sorted(known))}.")
        if own in shares:
            raise ValueError(f"objective.targets names '{own}' more than once.")
        if isinstance(share, bool) or not isinstance(share, (int, float, np.number)) \
                or not np.isfinite(share) or share <= 0:
            raise ValueError(f"objective.targets.{name} must be a number above 0 (got {share!r}).")
        shares[own] = float(share)
    total = sum(shares.values())
    return {name: share / total for name, share in shares.items()}


def _present_shares(resid: pd.DataFrame, shares: dict[str, float]) -> dict[str, float]:
    """Shares of the targets that have observations, rescaled to sum to 1."""
    observed = set(resid.loc[resid["weight"] > 0, "user_var"].astype(str))
    present = {name: share for name, share in shares.items() if name in observed}
    total = sum(present.values())
    return {name: share / total for name, share in present.items()}


def _apply_targets(resid: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Keep the target variables and give each its share of the total row weight.

    Without this, a variable observed on many days would outweigh one observed rarely.
    """
    shares = objective_targets(cfg)
    if not shares or resid.empty:
        return resid
    resid = resid[resid["user_var"].astype(str).isin(shares)].reset_index(drop=True)
    if resid.empty:
        return resid
    weight = resid["weight"].where(resid["weight"] > 0, 0.0)
    own_total = weight.groupby(resid["user_var"]).transform("sum")
    share = resid["user_var"].astype(str).map(_present_shares(resid, shares)).fillna(0.0)
    resid["weight"] = (weight * share * weight.sum() / own_total.where(own_total > 0, 1.0)).astype(float)
    return resid


_PHENOLOGY_DATE_TO_DAP = {
    "EDAT": "EDAP",
    "EDATE": "EDAP",
    "ADAT": "ADAP",
    "MDAT": "MDAP",
    "HDAT": "HDAP",
    "R8": "R8AP",
}
_PHENOLOGY_DAP_OUTPUTS = {"EDAP", "ADAP", "MDAP", "HDAP", "R8AP"}


def unmatched_variables(obs_table: pd.DataFrame, cfg: dict) -> list[str]:
    """DSSAT variables present in the observations but NOT scorable.

    A variable can only be scored if it appears in ``engine.timeseries_outputs``
    or ``engine.scalar_outputs`` (and is produced by the spawn parser). Sources
    such as the IoT/UAV adapters can ingest variables (``SW``, ``TMEAN``,
    ``canopy_cover`` …) that no configured output maps to; those rows are silently
    dropped when scoring. This returns them so the orchestrator can warn the user.
    """
    from .adapters import model_platform
    if obs_table is None or getattr(obs_table, "empty", True) or "variable" not in obs_table:
        return []
    present = {str(v) for v in obs_table["variable"].dropna().unique()}
    names = _output_names(cfg)
    if names is None:
        return []
    if model_platform(cfg) != "dssat":
        return sorted(present - set(names))
    ts, sc, _, _ = variable_maps(cfg)
    known = set(ts.values()) | set(sc.values())
    if "kind" in obs_table:         # end-of-season rows may carry the variable's own name
        seasonal = obs_table["kind"].isin(["scalar", "phenology"])
        known |= set(sc) & set(obs_table.loc[seasonal, "variable"].astype(str))
    mapped = {
        v for v in present
        if _PHENOLOGY_DATE_TO_DAP.get(v) in known
    }
    return sorted(present - known - mapped)


def metrics(obs, sim) -> dict:
    """RMSE / nRMSE% / MBE / Willmott d / modelling efficiency EF / R² + n."""
    obs = np.asarray(obs, float)
    sim = np.asarray(sim, float)
    ok = np.isfinite(obs) & np.isfinite(sim)
    o, s = obs[ok], sim[ok]
    n = len(o)
    base = {"n": n, "RMSE": np.nan, "nRMSE_pct": np.nan, "MBE": np.nan,
            "d": np.nan, "EF": np.nan, "R2": np.nan}
    if n == 0:
        return base
    rmse = float(np.sqrt(np.mean((s - o) ** 2)))
    ob = float(np.mean(o))
    base["RMSE"] = rmse
    base["nRMSE_pct"] = 100 * rmse / ob if ob != 0 else np.nan
    base["MBE"] = float(np.mean(s - o))
    d_den = float(np.sum((np.abs(s - ob) + np.abs(o - ob)) ** 2))
    base["d"] = 1 - float(np.sum((s - o) ** 2)) / d_den if d_den > 0 else np.nan
    o_var = float(np.sum((o - ob) ** 2))
    base["EF"] = 1 - float(np.sum((o - s) ** 2)) / o_var if o_var > 0 else np.nan
    if n > 1 and np.std(o) > 0 and np.std(s) > 0:
        base["R2"] = float(np.corrcoef(o, s)[0, 1] ** 2)
    return base


def _error_floor(user_var: str, cfg: dict) -> float:
    """Smallest allowed observation error: ``objective.error_model.<variable>.min``."""
    spec = (cfg.get("objective", {}).get("error_model", {}) or {}).get(user_var) or {}
    return float(spec.get("min") or 0.0)


def _warn_vanishing_sigma(resid: pd.DataFrame) -> None:
    """A percentage of a zero observation is no error at all, so that row decides the score."""
    names = sorted(set(resid.loc[(resid["obs"] == 0) & (resid["sigma"] <= 1e-6), "user_var"].astype(str)))
    if names:
        warnings.warn(
            f"Zero observations of {', '.join(names)} have practically no error and will dominate the "
            "score. Set objective.error_model.<variable>.min (in the variable's own unit), or list the "
            "variable in objective.ignore_zero_observations.", RuntimeWarning, stacklevel=3)


def _sigma(user_var: str, obs_value: float, cfg: dict) -> float:
    ocfg = cfg.get("objective", {}) or {}
    spec = (ocfg.get("error_model", {}) or {}).get(user_var)
    if spec is None:
        sigma = max(abs(0.10 * obs_value), 1e-6)          # default: 10% relative
    elif str(spec.get("type", "relative")) == "relative":
        sigma = max(abs(float(spec.get("value", 0.10)) * obs_value), 1e-6)
    else:
        sigma = float(spec["value"])
    sigma = max(sigma, _error_floor(user_var, cfg))

    # Optional model discrepancy: observations can be precise while the selected
    # DSSAT module is still structurally imperfect, especially for new species.
    # Add this in quadrature so calibration does not over-bend parameters to
    # explain known model error.
    disc_cfg = (cfg.get("objective", {}) or {}).get("model_discrepancy", {}) or {}
    disc = disc_cfg.get("default", disc_cfg.get("value", 0.0))
    variables = disc_cfg.get("variables", {}) or {}
    relative = disc_cfg.get("relative", {}) or {}
    if user_var in variables:
        disc = variables[user_var]
    if user_var in relative:
        disc = max(float(disc), abs(float(relative[user_var]) * obs_value))
    disc = float(disc or 0.0)
    if disc > 0:
        sigma = float(np.sqrt(sigma ** 2 + disc ** 2))
    return max(float(sigma), 1e-12)


def _standardized_loss(z, cfg: dict):
    """Robust squared-error replacement in standardized residual units.

    objective.likelihood:
      gaussian  -> z^2
      student_t -> heavy-tailed pseudo deviance
      huber     -> quadratic near zero, linear in the tails
    """
    lcfg = (cfg.get("objective", {}) or {}).get("likelihood", {}) or {}
    if isinstance(lcfg, str):
        kind, lcfg = lcfg.lower(), {}
    else:
        kind = str(lcfg.get("type", "gaussian")).lower()
    z = np.asarray(z, dtype=float)
    if kind in ("student_t", "student-t", "t"):
        nu = max(float(lcfg.get("df", lcfg.get("nu", 4.0))), 1.01)
        return (nu + 1.0) * np.log1p((z ** 2) / nu)
    if kind == "huber":
        delta = max(float(lcfg.get("delta", 1.5)), 1e-9)
        az = np.abs(z)
        return np.where(az <= delta, z ** 2, 2.0 * delta * az - delta ** 2)
    return z ** 2


def _weighted_loss(resid: pd.DataFrame, cfg: dict) -> pd.Series:
    z = resid["resid"].to_numpy(dtype=float) / resid["sigma"].to_numpy(dtype=float)
    return pd.Series(_standardized_loss(z, cfg), index=resid.index)


def pointwise_loss(resid: pd.DataFrame, cfg: dict) -> pd.Series:
    """Loss of every residual row under the configured likelihood.

    Rows without a simulated value get at least the configured standardized
    penalty. ``score`` and the sequential SMC filter share this definition, so a
    particle is weighted by the likelihood that its final score reports.
    """
    loss = _weighted_loss(resid, cfg)
    missing = resid.get("missing_simulation", pd.Series(False, index=resid.index)).astype(bool)
    if missing.any():
        penalty = float((cfg.get("objective", {}) or {}).get(
            "missing_simulation_standardized_penalty", 1000.0))
        loss[missing] = np.maximum(loss[missing], penalty ** 2)
    return loss


def _missing_penalty(cfg: dict) -> float:
    """Offset added to an observation whose simulated value is missing."""
    return float((cfg.get("objective", {}) or {}).get("missing_simulation_penalty", 1000.0))


def _group_loss(group: pd.DataFrame, cfg: dict) -> float:
    """Aggregate standardized point losses for one output variable.

    ``score_metric: rmse`` is useful for calibration objectives stated directly
    as RMSE.  The default remains mean squared standardized error for backwards
    compatibility with existing configurations and Bayesian likelihoods.
    """
    loss = group["_loss"].to_numpy(dtype=float)
    weights = group.get("weight", pd.Series(1.0, index=group.index)).to_numpy(dtype=float)
    valid = np.isfinite(loss) & np.isfinite(weights) & (weights > 0)
    if valid.any():
        mean_loss = float(np.average(loss[valid], weights=weights[valid]))
    else:
        mean_loss = float(np.mean(loss))
    metric = str((cfg.get("objective", {}) or {}).get("score_metric", "mse")).lower()
    if metric in ("rmse", "root_mean_square", "root_mean_squared_error"):
        return float(np.sqrt(max(mean_loss, 0.0)))
    return mean_loss


def _drop_configured_zero_observations(resid: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Drop exact-zero observations for configured variables before scoring.

    Some FileT variables use ``0`` as a practical placeholder after the measured
    quantity has become unavailable. That is especially toxic for relative error
    models because sigma collapses toward zero. Keep this opt-in by variable so
    valid zeros, such as early grain mass, remain usable.
    """
    ocfg = (cfg.get("objective", {}) or {})
    raw = ocfg.get("ignore_zero_observations", ocfg.get("drop_zero_observations", []))
    if not raw:
        return resid
    drop_all = False
    atol = 1e-12
    if isinstance(raw, dict):
        atol = float(raw.get("atol", raw.get("tolerance", atol)))
        raw = raw.get("variables", raw.get("user_vars", raw.get("dssat_vars", [])))
    elif isinstance(raw, bool):
        drop_all = bool(raw)
        raw = []
    names = {str(v) for v in raw}
    obs = pd.to_numeric(resid["obs"], errors="coerce")
    zero = np.isclose(obs, 0.0, atol=atol, rtol=0.0)
    if drop_all:
        keep = ~zero
    else:
        variable_match = resid["user_var"].astype(str).isin(names) | resid["dssat"].astype(str).isin(names)
        keep = ~(zero & variable_match)
    return resid.loc[keep].copy()


def _planting_date_from_plantgro(pg: pd.DataFrame, treatment: int):
    if pg is None or pg.empty or "date" not in pg.columns or "DAP" not in pg.columns:
        return pd.NaT
    sub = pg[pd.to_numeric(pg.get("treatment"), errors="coerce") == int(treatment)]
    if sub.empty:
        return pd.NaT
    dates = pd.to_datetime(sub["date"], errors="coerce")
    dap = pd.to_numeric(sub["DAP"], errors="coerce")
    ok = dates.notna() & dap.notna()
    if not ok.any():
        return pd.NaT
    planted = dates[ok] - pd.to_timedelta(dap[ok], unit="D")
    return planted.iloc[0] if not planted.empty else pd.NaT


def _scalar_observation_mapping(obs_var: str, sc_map: dict, sc_inv: dict) -> tuple[str, str]:
    """Map observed FileA variable names such as ADAT onto ADAP-style outputs."""
    obs_var = str(obs_var)
    if obs_var in sc_map:
        dssat_var = sc_map[obs_var]
        return obs_var, dssat_var
    mapped = _PHENOLOGY_DATE_TO_DAP.get(obs_var)
    if mapped and mapped in sc_inv:
        return sc_inv[mapped], mapped
    if obs_var in sc_inv:
        return sc_inv[obs_var], obs_var
    return obs_var, obs_var


def _observed_scalar_value(row: pd.Series, dssat_var: str, pg: pd.DataFrame) -> float:
    if str(row.get("kind")) == "phenology" and dssat_var in _PHENOLOGY_DAP_OUTPUTS:
        date = pd.to_datetime(row.get("date"), errors="coerce")
        planted = _planting_date_from_plantgro(pg, int(row["treatment"]))
        if pd.notna(date) and pd.notna(planted):
            return float((date.normalize() - planted.normalize()).days)
    return float(row["value"])


def _timeseries_sim_value(
    pg: pd.DataFrame,
    treatment: int,
    date,
    col: str,
    *,
    after_simulation_policy: str = "missing",
):
    sub = pg[pd.to_numeric(pg["treatment"], errors="coerce") == int(treatment)].copy()
    if sub.empty or col not in sub.columns:
        return np.nan
    dates = pd.to_datetime(sub["date"], errors="coerce")
    target = pd.Timestamp(date)
    exact = sub[dates == target]
    if not exact.empty:
        return exact.iloc[0][col]
    ok = dates.notna()
    # Missing is the safe default: silently carrying the final model state
    # forward can bias late observations toward agreement. It remains available
    # as an explicit policy for workflows that intentionally need it.
    if (
        after_simulation_policy == "carry_forward"
        and ok.any()
        and target > dates[ok].max()
    ):
        tail = sub.loc[ok].assign(_date=dates[ok]).sort_values("_date").iloc[-1]
        return tail[col]
    return np.nan


def build_residuals(results: dict, obs_table: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Assemble the residual table (one row per matched observation).

    With ``objective.targets`` it holds the target variables only, and the row weights
    of each variable add up to its share.
    """
    return _apply_targets(_matched_residuals(results, obs_table, cfg), cfg)


def _matched_residuals(results: dict, obs_table: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    from .neutral_objective import _has_simulated, _adapter_residuals
    if _has_simulated(results):
        return _adapter_residuals(results, obs_table, cfg)
    from .adapters import model_adapter
    adapter = model_adapter(cfg)
    if adapter is not None:
        return adapter.residuals(results, obs_table, cfg)
    ts_map, sc_map, ts_inv, sc_inv = variable_maps(cfg)
    rows = []
    seen_scalar = set()
    configured_scalar = set()
    # A table handed over in the config (in-season recalibration, nowcast) is the
    # complete set of known observations. Evaluate.OUT still carries the
    # end-of-season FileA values, which would leak the future into the fit.
    table_is_complete = isinstance((cfg.get("source") or {}).get("table"), pd.DataFrame)
    if obs_table is not None and not obs_table.empty:
        scalar_obs = obs_table[obs_table["kind"].isin(["scalar", "phenology"])]
        for _, row in scalar_obs.iterrows():
            user_var, dssat_var = _scalar_observation_mapping(
                row["variable"], sc_map, sc_inv
            )
            if dssat_var in sc_inv:
                configured_scalar.add(
                    (
                        str(row["exp_id"]),
                        int(row["treatment"]),
                        user_var,
                    )
                )

    # Scalars / phenology from Evaluate.OUT. When the central observation table
    # carries the same target, its value takes precedence so corrected or fused
    # observations cannot be silently replaced by stale FileA measurements.
    for exp, res in results.items():
        ev = getattr(res, "evaluate", None)
        if ev is None or ev.empty:
            continue
        for _, r in ev.iterrows():
            base = r["variable"]
            if base not in sc_inv:
                continue
            kind = "phenology" if base in _PHENOLOGY_DAP_OUTPUTS else "scalar"
            # One vote per target: the key leaves out ``kind``, which readers may
            # label differently for the same measurement (HDAT, R8).
            key = (str(exp), int(r["treatment"]), sc_inv[base])
            if table_is_complete or key in configured_scalar:
                continue
            sim, meas = r["sim"], r["meas"]
            if pd.isna(sim) or pd.isna(meas):
                if not pd.isna(meas) and pd.isna(sim):
                    # Penalise missing simulation for an observed variable by introducing a large residual
                    penalty_sim = meas + _missing_penalty(cfg)
                    rows.append(dict(exp_id=exp, treatment=int(r["treatment"]), user_var=sc_inv[base],
                                     dssat=base, kind=kind, date=pd.NaT, obs=float(meas),
                                     sim=float(penalty_sim), missing_simulation=True))
                    seen_scalar.add(key)
                continue
            rows.append(dict(exp_id=exp, treatment=int(r["treatment"]), user_var=sc_inv[base],
                             dssat=base, kind=kind, date=pd.NaT, obs=float(meas), sim=float(sim)))
            seen_scalar.add(key)

    # CSV / fused scalar observations: match observed scalar rows to Evaluate.OUT
    # simulated values even when Evaluate.OUT does not carry measured FileA data.
    if obs_table is not None and not obs_table.empty:
        scalar_obs = obs_table[obs_table["kind"].isin(["scalar", "phenology"])]
        for exp, res in results.items():
            ev = getattr(res, "evaluate", None)
            if ev is None:
                ev = pd.DataFrame()
            o = scalar_obs[scalar_obs["exp_id"] == exp]
            if o.empty:
                continue
            pg = getattr(res, "plantgro", None)
            computed = []
            for _, rr in o.iterrows():
                user_var, dssat_var = _scalar_observation_mapping(rr["variable"], sc_map, sc_inv)
                computed.append({
                    "treatment": rr["treatment"],
                    "variable": user_var,
                    "dssat": dssat_var,
                    "kind": rr["kind"],
                    "value": _observed_scalar_value(rr, dssat_var, pg),
                })
            oavg = pd.DataFrame(computed)
            if oavg.empty:
                continue
            oavg = oavg.dropna(subset=["value"]).groupby(
                ["treatment", "variable", "dssat"], as_index=False
            ).agg(value=("value", "mean"), kind=("kind", "first"))
            for _, r in oavg.iterrows():
                user_var = r["variable"]
                dssat_var = r["dssat"]
                if dssat_var not in sc_inv:
                    continue
                available = set(ev["variable"]) if "variable" in ev else set()
                if dssat_var not in available:
                    if pd.isna(r["value"]):
                        continue
                    key = (str(exp), int(r["treatment"]), user_var)
                    if key in seen_scalar:
                        continue
                    rows.append(dict(exp_id=exp, treatment=int(r["treatment"]),
                                     user_var=user_var, dssat=dssat_var, kind=r["kind"],
                                     date=pd.NaT, obs=float(r["value"]),
                                     sim=float(r["value"]) + _missing_penalty(cfg),
                                     missing_simulation=True))
                    seen_scalar.add(key)
                    continue
                key = (str(exp), int(r["treatment"]), user_var)
                if key in seen_scalar:
                    continue
                sub = ev[(ev["treatment"] == r["treatment"]) & (ev["variable"] == dssat_var)]
                if pd.isna(r["value"]):
                    continue
                if sub.empty or pd.isna(sub.iloc[0]["sim"]):
                    sim_value = float(r["value"]) + _missing_penalty(cfg)
                else:
                    sim_value = float(sub.iloc[0]["sim"])
                rows.append(dict(exp_id=exp, treatment=int(r["treatment"]),
                                 user_var=user_var, dssat=dssat_var, kind=r["kind"],
                                 date=pd.NaT, obs=float(r["value"]), sim=sim_value,
                                 missing_simulation=bool(
                                     sub.empty or pd.isna(sub.iloc[0]["sim"])
                                 )))
                seen_scalar.add(key)

    # time-series from PlantGro matched to FileT/CSV obs
    if obs_table is not None and not obs_table.empty:
        ts_obs = obs_table[obs_table["kind"] == "timeseries"]
        late_series_policy = str(
            (cfg.get("objective", {}) or {}).get(
                "timeseries_after_simulation_policy", "missing"
            )
        ).lower()
        for exp, res in results.items():
            pg = getattr(res, "plantgro", None)
            o = ts_obs[ts_obs["exp_id"] == exp]
            if o.empty:
                continue
            oavg = o.groupby(["treatment", "date", "variable"], as_index=False)["value"].mean()
            for _, r in oavg.iterrows():
                col = r["variable"]
                if col not in ts_inv:
                    continue
                if pg is None or pg.empty or col not in pg.columns:
                    simv = np.nan
                else:
                    simv = _timeseries_sim_value(
                        pg,
                        int(r["treatment"]),
                        r["date"],
                        col,
                        after_simulation_policy=late_series_policy,
                    )
                missing_simulation = bool(pd.isna(simv))
                if missing_simulation:
                    simv = float(r["value"]) + _missing_penalty(cfg)
                rows.append(dict(exp_id=exp, treatment=int(r["treatment"]),
                                 user_var=ts_inv.get(col, col), dssat=col, kind="timeseries",
                                 date=r["date"], obs=float(r["value"]), sim=float(simv),
                                 missing_simulation=missing_simulation))

    df = pd.DataFrame(rows)
    if df.empty:
        return df
    if "missing_simulation" not in df:
        df["missing_simulation"] = False
    else:
        df["missing_simulation"] = df["missing_simulation"].fillna(False).astype(bool)
    df = _drop_configured_zero_observations(df, cfg)
    if df.empty:
        return df

    # Attempt to join original sigmas/weights from obs_table if they exist
    if obs_table is not None and not obs_table.empty and "sigma" in obs_table.columns:
        lookup_values = {}
        for _, r in obs_table.iterrows():
            obs_var = str(r["variable"])
            weight = r["weight"]
            seasonal = str(r.get("kind", "")) in ("scalar", "phenology")
            if seasonal:
                _, obs_var = _scalar_observation_mapping(obs_var, sc_map, sc_inv)
                # 1.0 is what the readers fill in, not a choice made for this event.
                if pd.notna(r["date"]) and weight == 1.0:
                    weight = np.nan
            # Residual rows of end-of-season targets are undated, also when the
            # observation is an event with a date.
            if seasonal or pd.isna(r["date"]):
                key = (r["exp_id"], int(r["treatment"]), obs_var)
            else:
                key = (r["exp_id"], int(r["treatment"]), obs_var, pd.Timestamp(r["date"]).date())
            lookup_values.setdefault(key, []).append((r["sigma"], weight))
        lookup = {}
        for key, values in lookup_values.items():
            sigmas = np.array([v[0] for v in values], dtype=float)
            weights = np.array([v[1] for v in values], dtype=float)
            finite_sigma = sigmas[np.isfinite(sigmas)]
            sigma_mean = (float(np.sqrt(np.sum(finite_sigma ** 2)) / len(values))
                          if len(finite_sigma) == len(values) else np.nan)
            finite_weight = weights[np.isfinite(weights)]
            lookup[key] = (sigma_mean,
                           float(np.mean(finite_weight)) if len(finite_weight) else np.nan)
            
        def get_obs_params(row):
            var = row["dssat"]
            if pd.isna(row["date"]):
                key = (row["exp_id"], int(row["treatment"]), var)
            else:
                key = (row["exp_id"], int(row["treatment"]), var, pd.Timestamp(row["date"]).date())
                
            val = lookup.get(key)
            if val is not None:
                sig, wt = val
                if pd.isna(sig):
                    sig = _sigma(row["user_var"], row["obs"], cfg)
                else:
                    sig = max(sig, _error_floor(row["user_var"], cfg))
                if pd.isna(wt):
                    wts = cfg.get("objective", {}).get("weights", {}) or {}
                    wt = float(wts.get(row["user_var"], 1.0))
                return sig, wt
            
            sig = _sigma(row["user_var"], row["obs"], cfg)
            wts = cfg.get("objective", {}).get("weights", {}) or {}
            wt = float(wts.get(row["user_var"], 1.0))
            return sig, wt
            
        params = [get_obs_params(r) for _, r in df.iterrows()]
        df["sigma"] = [p[0] for p in params]
        df["weight"] = [p[1] for p in params]
    else:
        df["sigma"] = [_sigma(uv, ov, cfg) for uv, ov in zip(df["user_var"], df["obs"])]
        wts = cfg.get("objective", {}).get("weights", {}) or {}
        df["weight"] = df["user_var"].map(lambda v: float(wts.get(v, 1.0)))

    df["resid"] = df["sim"] - df["obs"]
    if _autocorr_settings(cfg) is not None:
        df = _downweight_autocorr(df, cfg)
    return df


DEFAULT_AUTOCORR_DAYS = 14.0   # VERIFY: study-specific decorrelation time


def _autocorr_settings(cfg: dict) -> dict | None:
    """Parse ``objective.obs_autocorr`` (``true``, ``{rho: …}`` or ``{correlation_days: …}``)."""
    raw = (cfg.get("objective", {}) or {}).get("obs_autocorr", False)
    if raw is True:
        warnings.warn(
            "objective.obs_autocorr: true uses a placeholder decorrelation time of "
            f"{DEFAULT_AUTOCORR_DAYS:g} days. Set obs_autocorr: {{correlation_days: N}} "
            "from your own data.", UserWarning, stacklevel=2)
        return {"correlation_days": DEFAULT_AUTOCORR_DAYS}
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ValueError("objective.obs_autocorr must be true/false or a mapping")
    if raw.get("enabled", True) is False:
        return None
    if "rho" in raw:
        rho = float(raw["rho"])
        if not 0.0 <= rho < 1.0:
            raise ValueError("objective.obs_autocorr.rho must be in [0, 1)")
        return {"rho": rho}
    days = float(raw.get("correlation_days", DEFAULT_AUTOCORR_DAYS))
    if not np.isfinite(days) or days <= 0:
        raise ValueError("objective.obs_autocorr.correlation_days must be positive")
    return {"correlation_days": days}


def _series_rho(dates: pd.Series, settings: dict) -> float:
    if "rho" in settings:
        return float(settings["rho"])
    days = pd.to_datetime(dates, errors="coerce").dropna().sort_values()
    gaps = days.diff().dt.total_seconds().dropna().to_numpy() / 86400.0
    gaps = gaps[gaps > 0]
    if gaps.size == 0:
        return 0.0
    return float(np.exp(-float(np.median(gaps)) / settings["correlation_days"]))


def _downweight_autocorr(df: pd.DataFrame, cfg: dict | None = None) -> pd.DataFrame:
    """Down-weight dense time-series for serial correlation (``obs_autocorr``).

    Consecutive LAI/biomass observations are not independent: if the model is
    too high on day 50 it is almost certainly too high on day 51. Each
    ``(experiment, variable, treatment)`` series is shrunk by the AR(1)
    effective-sample-size factor ``(1 - rho) / (1 + rho)``.

    ``rho`` depends only on the observation dates and configuration, never on
    the candidate's residuals: ``rho = exp(-median gap / correlation_days)``,
    or a fixed ``obs_autocorr.rho``. Estimating it from each candidate's own
    residuals made weights parameter-dependent and rewarded smooth,
    systematic errors (e.g. a lagged phenology curve) over smaller random
    ones, so it is no longer done.
    """
    settings = _autocorr_settings(cfg or {"objective": {"obs_autocorr": True}})
    if settings is None:
        return df
    df = df.copy()
    ts = df[df["kind"] == "timeseries"]
    for (_exp, _uv, _trt), g in ts.groupby(["exp_id", "user_var", "treatment"]):
        if len(g) < 3:
            continue
        rho = min(max(_series_rho(g["date"], settings), 0.0), 0.99)
        factor = (1.0 - rho) / (1.0 + rho)
        df.loc[g.index, "weight"] = df.loc[g.index, "weight"] * factor
    return df


def _metrics_by(resid: pd.DataFrame, by):
    """Goodness-of-fit metrics on real simulations only.

    Rows whose simulation was missing carry a synthetic penalty value in
    ``sim``; they drive the score but would corrupt RMSE/EF/d/R², so they are
    excluded here and reported as ``n_missing`` instead.
    """
    missing = resid.get("missing_simulation", pd.Series(False, index=resid.index)).astype(bool)
    out = {}
    for key, g in resid.groupby(by):
        real = g[~missing.loc[g.index]]
        m = metrics(real["obs"], real["sim"])
        m["n_missing"] = int(missing.loc[g.index].sum())
        out[key] = m
    return out


def _score_is_rmse(cfg: dict) -> bool:
    """Whether ``score`` is linear in the error (RMSE) and not a mean or sum of squares."""
    objective = cfg.get("objective", {}) or {}
    weighting = str(objective.get("weighting", "unified")).lower()
    if weighting == "sigma":
        return False
    default = "rmse" if objective.get("targets") or weighting == "user" else "mse"
    return str(objective.get("score_metric", default)).lower() in (
        "rmse", "root_mean_square", "root_mean_squared_error")


@dataclass
class ObjectiveResult:
    score: float                       # to MINIMISE
    loglik: float                      # to MAXIMISE (sigma-weighted Gaussian)
    residuals: pd.DataFrame
    per_var: dict = field(default_factory=dict)
    per_exp_var: pd.DataFrame = field(default_factory=pd.DataFrame)


def score(results: dict, obs_table: pd.DataFrame, cfg: dict) -> ObjectiveResult:
    """Score a set of per-experiment spawn results against observations."""
    resid = build_residuals(results, obs_table, cfg)
    if resid.empty:
        return ObjectiveResult(score=float("inf"), loglik=float("-inf"),
                               residuals=resid, per_var={}, per_exp_var=pd.DataFrame())

    _warn_vanishing_sigma(resid)
    weighting = cfg.get("objective", {}).get("weighting", "unified")
    wts = cfg.get("objective", {}).get("weights", {}) or {}

    resid = resid.copy()
    resid["_loss"] = pointwise_loss(resid, cfg)
    failed_spawns = [
        exp for exp, result in results.items()
        if str(getattr(result, "status", "")).lower() == "error"
    ]
    missing_mask = resid.get(
        "missing_simulation", pd.Series(False, index=resid.index)
    ).astype(bool)
    missing_policy = str(
        (cfg.get("objective", {}) or {}).get("missing_simulation_policy", "penalize")
    ).lower()
    if failed_spawns or (missing_mask.any() and missing_policy == "reject"):
        return ObjectiveResult(
            score=float("inf"),
            loglik=float("-inf"),
            residuals=resid,
            per_var=_metrics_by(resid, "user_var"),
            per_exp_var=pd.DataFrame(),
        )
    loglik = float(-0.5 * np.sum(resid["_loss"] * resid["weight"]))

    targets = objective_targets(cfg)
    if targets:
        # Share x normalised RMSE, summed: 50 % / 50 % means that a one-sigma error in
        # either variable costs the same. ``score_metric: mse`` uses squared errors.
        cfg = {**cfg, "objective": {"score_metric": "rmse", **(cfg.get("objective", {}) or {})}}
        shares = _present_shares(resid, targets)
        sc = sum(shares[str(uv)] * _group_loss(g, cfg)
                 for uv, g in resid.groupby("user_var") if str(uv) in shares) if shares else float("inf")
    elif weighting == "sigma":
        # Total sigma-weighted chi-square (NO per-variable averaging). The
        # statistically 'correct' misfit; matches the Gaussian log-likelihood, and
        # is what the Bayesian engines expect.
        sc = float(np.sum(resid["_loss"] * resid["weight"]))
    elif weighting == "user":
        # Normalised RMSE per variable x explicit weights, summed. RMSE is linear in
        # the error, so a weight means the same at any misfit. An explicit
        # ``score_metric`` still wins (``mse`` gives the ``unified`` score).
        cfg = {**cfg, "objective": {"score_metric": "rmse", **(cfg.get("objective", {}) or {})}}
        sc = 0.0
        for uv, g in resid.groupby("user_var"):
            sc += float(wts.get(uv, 1.0)) * _group_loss(g, cfg)
    elif weighting == "count_scale":
        # Each variable contributes the AVERAGE normalised squared error of its own
        # points (count-balanced: a 100-point series can't drown a 1-point yield),
        # then we average ACROSS variables -> a clean 'mean per-variable misfit'.
        per = [float(wts.get(uv, 1.0)) * _group_loss(g, cfg)
               for uv, g in resid.groupby("user_var")]
        sc = float(np.mean(per)) if per else float("inf")
    elif weighting == "site_variable":
        # Every experiment-variable combination receives one vote, regardless
        # of how densely that environment was sampled.
        per = [
            float(wts.get(uv, 1.0)) * _group_loss(g, cfg)
            for (_exp, uv), g in resid.groupby(["exp_id", "user_var"])
        ]
        sc = float(np.mean(per)) if per else float("inf")
    else:  # "unified" (default) and "agmip_wls"
        # SUM of per-variable mean normalised squared errors x weights. Count- and
        # scale-balanced like count_scale, but summed (so fitting more variables
        # costs more). 'agmip_wls' uses this same surface after the driver has reset
        # the per-variable weights to 1 / residual-variance (see pipeline).
        sc = 0.0
        for uv, g in resid.groupby("user_var"):
            sc += float(wts.get(uv, 1.0)) * _group_loss(g, cfg)

    # max_bias_penalty shapes the optimiser SCORE only. It is deliberately not
    # added to ``loglik``: a hand-tuned penalty is not part of the error model,
    # so Bayesian engines (mcmc, dream, smc_pf, abc_smc, ...) ignore it.
    penalty_cfg = (cfg.get("objective", {}) or {}).get("max_bias_penalty", {}) or {}
    if penalty_cfg:
        variable = str(penalty_cfg.get("variable", "anthesis"))
        lam = float(penalty_cfg.get("lambda", penalty_cfg.get("weight", 0.0)) or 0.0)
        if lam > 0:
            g = resid[resid["user_var"].astype(str) == variable]
            if not g.empty:
                max_abs = float(np.nanmax(np.abs(pd.to_numeric(g["resid"], errors="coerce"))))
                tolerance = float(penalty_cfg.get("tolerance", penalty_cfg.get("target", 0.0)) or 0.0)
                sigma = float(penalty_cfg.get("sigma", 1.0) or 1.0)
                excess = max(0.0, max_abs - tolerance)
                power = float(penalty_cfg.get("power", 2.0))
                sc += lam * float((excess / max(sigma, 1e-12)) ** power)

    per_var = _metrics_by(resid, "user_var")
    pev = pd.DataFrame(
        [{"exp_id": exp, "user_var": uv, **m}
         for (exp, uv), m in _metrics_by(resid, ["exp_id", "user_var"]).items()]
    )
    return ObjectiveResult(score=float(sc), loglik=loglik, residuals=resid,
                           per_var=per_var, per_exp_var=pev)
