"""In-season prediction from the best-fitting curves (optional, OFF by default).

Every parameter set tested in a calibration gives one simulated curve per variable. This
module takes the curves that fit the available observations best and reads them past the
last observation, as far as the observed weather goes:

1. **Best curve and range** — the best-fitting curve (``best``) with the P10/P50/P90
   range of the ``n_ensemble`` best ones. ``curve_weighting: inverse_error`` lets curves
   that are closer to the observations count more in that range.
2. **Anchor continuity** — the simulated value on the last observation date rarely equals
   the observed one; ``anchor_correction`` shifts the curves to start from the
   observation and lets the correction decay over ``decay_days``. No state is injected
   into the model.
3. **Skill** — ``lead_time_table`` summarises the range against lead time.

Switch on with::

    forecast:
      active: true
      variables: ["LAID", "CWAD"]
      n_ensemble: 30             # curves in the range (0 => best curve only)
      curve_weighting: none      # none | inverse_error
      curve_weight_power: 2      # weight = (smallest error / error) ^ power
      end: weather               # weather | as_of | YYYY-MM-DD
      anchor_continuity: true
      decay_days: 21

The arithmetic is unit-tested offline; running the curves needs the crop model.
"""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

CURVE_WEIGHTINGS = ("none", "inverse_error")


def _weighted_quantiles(values, weights, probs) -> np.ndarray:
    """Quantiles of weighted values; equal weights give the usual (type 7) quantiles."""
    order = np.argsort(values, kind="stable")
    values, weights = np.asarray(values, float)[order], np.asarray(weights, float)[order]
    n = len(values)
    if n == 1:
        return np.repeat(values[0], len(probs))
    position = np.arange(n) * weights + (n - 1) * (np.cumsum(weights) - weights)
    return np.interp(probs, position / position[-1], values)


def ensemble_percentiles(curves: list[pd.DataFrame], variable: str = "LAID",
                         quantiles=(0.1, 0.5, 0.9), weights=None,
                         best: int | None = None) -> pd.DataFrame:
    """Daily percentiles of ``variable`` across an ensemble of simulated curves.

    Each curve is a DataFrame with ``date`` and ``variable`` columns. Returns a tidy
    frame: ``date | p10 | p50 | p90 | mean | n``. ``weights`` holds one weight per curve
    (default: all equal). ``best`` is the position of the best-fitting curve, whose
    values are then added as column ``best``. ``n`` counts the curves that still run on
    that day. Curves that carry a ``treatment`` column are summarised per treatment
    (first column ``treatment``): pooling treatments would report their difference as
    uncertainty.
    """
    curves = [None if c is None or c.empty else c for c in curves]
    weights = np.ones(len(curves)) if weights is None else np.asarray(weights, float)
    usable = [c for c in curves if c is not None]
    if usable and all("treatment" in c.columns for c in usable):
        parts = []
        for trt in sorted({t for c in usable for t in c["treatment"].dropna().unique()}):
            part = ensemble_percentiles(
                [None if c is None else c.loc[c["treatment"] == trt].drop(columns="treatment")
                 for c in curves],
                variable=variable, quantiles=quantiles, weights=weights, best=best)
            part.insert(0, "treatment", int(trt))
            parts.append(part)
        parts = [part for part in parts if not part.empty]
        if parts:
            return pd.concat(parts, ignore_index=True)
    columns = ["date", *(["best"] if best is not None else []), "p10", "p50", "p90", "mean", "n"]
    frames = []
    for i, c in enumerate(curves):
        if c is None or variable not in c.columns or "date" not in c.columns or not weights[i] > 0:
            continue
        frames.append(pd.DataFrame({"date": c["date"], "value": c[variable]}).dropna()
                      .assign(weight=weights[i], curve=i))
    if not frames:
        return pd.DataFrame(columns=columns)
    rows = []
    for date, day in pd.concat(frames, ignore_index=True).groupby("date"):
        value, weight = day["value"].to_numpy(float), day["weight"].to_numpy(float)
        p10, p50, p90 = _weighted_quantiles(value, weight, quantiles)
        rows.append({"date": date, "best": day.loc[day["curve"] == best, "value"].mean(),
                     "p10": p10, "p50": p50, "p90": p90,
                     "mean": float(np.average(value, weights=weight)), "n": len(day)})
    return pd.DataFrame(rows)[columns]


def anchor_correction(forecast: pd.DataFrame, last_obs_value: float, last_obs_date,
                      *, decay_days: int = 21, mode: str = "additive",
                      cols=("p10", "p50", "p90", "mean")) -> pd.DataFrame:
    """Shift a forecast to start from the last observation, decaying over ``decay_days``.

    At ``last_obs_date`` the correction fully closes the model–obs gap; it then
    relaxes linearly to zero by ``last_obs_date + decay_days``. ``additive`` shifts
    by the residual, ``multiplicative`` scales by the ratio. The range moves with
    ``p50``; a ``best`` column has its own gap. A shift never makes a quantity negative
    that the model simulates as zero or more. Pure function.
    """
    out = forecast.copy()
    if out.empty or pd.isna(last_obs_value):
        return out
    last_obs_date = pd.Timestamp(last_obs_date)
    anchor_row = out.loc[out["date"] == last_obs_date]
    if anchor_row.empty:
        # nearest prior date as anchor
        prior = out.loc[out["date"] <= last_obs_date]
        if prior.empty:
            return out
        anchor_row = prior.iloc[[-1]]

    days_past = (out["date"] - last_obs_date).dt.days.clip(lower=0)
    weight = np.where(days_past <= decay_days, 1.0 - days_past / max(decay_days, 1), 0.0)
    weight = np.where(out["date"] < last_obs_date, 0.0, weight)  # only correct forward
    for reference, members in (("best", ["best"]), ("p50", list(cols))):
        if reference not in out.columns:
            continue
        simulated = float(anchor_row[reference].iloc[0])
        if pd.isna(simulated) or (mode == "multiplicative" and simulated == 0):
            continue
        for c in members:
            if c not in out.columns:
                continue
            if mode == "multiplicative":
                adjusted = out[c] * (1.0 + (last_obs_value / simulated - 1.0) * weight)
            else:
                adjusted = out[c] + (last_obs_value - simulated) * weight
            if (out[c].dropna() >= 0).all():
                adjusted = adjusted.clip(lower=0)
            out[c + "_adj"] = adjusted
    if any(c.endswith("_adj") for c in out.columns):
        out["anchor_weight"] = weight
    return out


def lead_time_table(forecast: pd.DataFrame, last_obs_date) -> pd.DataFrame:
    """Forecast spread (P90−P10) and relative spread vs days past the last observation."""
    out = forecast.copy()
    if out.empty:
        return pd.DataFrame(columns=["lead_days", "p50", "spread", "rel_spread"])
    last_obs_date = pd.Timestamp(last_obs_date)
    out = out.loc[out["date"] >= last_obs_date].copy()
    out["lead_days"] = (out["date"] - last_obs_date).dt.days
    out["spread"] = out["p90"] - out["p10"]
    out["rel_spread"] = out["spread"] / out["p50"].replace(0, np.nan)
    cols = [c for c in ("treatment",) if c in out.columns]
    return out[cols + ["lead_days", "date", "p50", "spread", "rel_spread"]].reset_index(drop=True)


def _ranked_sets(result, n: int) -> list[tuple[dict, float]]:
    """The best parameter set and the next best ones, up to ``n``: ``[(theta, score)]``.

    Sets that failed (no finite score) or repeat an earlier one are left out.
    """
    best = dict(result.best_theta)
    design = getattr(result, "design", None)
    cols = [] if design is None else [c for c in result.space.names if c in design.columns]

    def key(theta):
        return tuple(round(float(theta[c]), 10) for c in cols)

    scored = []
    if cols and not design.empty:
        ranked = design.sort_values("score", kind="stable") if "score" in design.columns else design
        for _, row in ranked.iterrows():
            score = float(row["score"]) if "score" in design.columns else float("nan")
            if "score" not in design.columns or np.isfinite(score):
                scored.append(({c: row[c] for c in cols}, score))
    best_score = getattr(getattr(result, "best", None), "score", None)
    if best_score is None:
        best_score = next((s for theta, s in scored if key(theta) == key(best)), float("nan"))
    chosen, seen = [(best, float(best_score))], {key(best)}
    for theta, score in scored:
        if len(chosen) >= n:
            break
        if key(theta) not in seen:
            seen.add(key(theta))
            chosen.append((theta, score))
    return chosen


def _behavioural_thetas(result, n: int) -> list[dict]:
    """The best parameter set and the next best ones, up to ``n`` (0: only the best)."""
    return [theta for theta, _ in _ranked_sets(result, n)]


def _curve_errors(scores, cfg: dict) -> np.ndarray:
    """Scores as errors: squared scores are brought back to the scale of the error."""
    from .objective import _score_is_rmse
    scores = np.asarray(scores, float)
    return scores if _score_is_rmse(cfg) else np.sqrt(np.maximum(scores, 0.0))


def _curve_weights(scores, cfg: dict) -> np.ndarray:
    """Weight of each curve in the range (``forecast.curve_weighting``), 1 for the best.

    ``inverse_error``: ``(smallest error / error) ^ curve_weight_power``. The default
    power 2 is inverse-variance weighting.
    """
    fcfg = cfg.get("forecast") or {}
    mode = str(fcfg.get("curve_weighting") or "none").lower()
    if mode not in CURVE_WEIGHTINGS:
        raise ValueError(f"forecast.curve_weighting '{mode}' is not one of {list(CURVE_WEIGHTINGS)}.")
    errors = _curve_errors(scores, cfg)
    if mode == "none" or not np.isfinite(errors).any():
        return np.ones(len(errors))
    smallest = np.nanmin(errors)
    ratio = np.divide(smallest, errors, out=np.ones(len(errors)), where=errors > smallest)
    return ratio ** float(fcfg.get("curve_weight_power", 2))


def selected_curves(cfg: dict, result) -> pd.DataFrame:
    """The curves behind a forecast: ``rank | best | score | error | weight | <parameters>``.

    ``error`` is the misfit in units of the observation error. For ``weighting: sigma``
    it grows with the number of observations, so only its ratios are meaningful.
    """
    n = int((cfg.get("forecast") or {}).get("n_ensemble", 30))
    sets = _ranked_sets(result, n)
    scores = [score for _, score in sets]
    return pd.DataFrame({
        "rank": range(1, len(sets) + 1), "best": [i == 0 for i in range(len(sets))],
        "score": scores, "error": _curve_errors(scores, cfg), "weight": _curve_weights(scores, cfg),
        **{name: [theta.get(name) for theta, _ in sets] for name in result.best_theta},
    })


def forecast_end(cfg: dict, as_of=None) -> pd.Timestamp | None:
    """Last day to report (``forecast.end``); ``None``: as far as the weather goes."""
    raw = str((cfg.get("forecast") or {}).get("end") or "weather").strip()
    if raw.lower() == "weather":
        return None
    if raw.lower() == "as_of":
        if as_of is None:
            raise ValueError("forecast.end: as_of needs an as-of date; use it with nowcast().")
        return pd.Timestamp(as_of)
    end = pd.to_datetime(raw, format="%Y-%m-%d", errors="coerce")
    if pd.isna(end):
        raise ValueError(f"forecast.end must be weather, as_of or a YYYY-MM-DD date (got '{raw}').")
    return end


def forecast_variables(cfg: dict, result, variables=None, *, last_obs: dict | None = None,
                       as_of=None) -> dict[str, dict[str, pd.DataFrame]]:
    """Run the best-fitting curves once and summarise them for each variable.

    Parameters
    ----------
    variables
        names as in ``forecast.variables`` (the default): own or model names.
    last_obs
        optional ``{variable: {exp_id: {treatment: (date, value)}}}``. Rows then get a
        ``phase`` (``fitted`` up to the variable's last observation, ``predicted`` after
        it or without one) and, with ``anchor_continuity``, columns shifted to start from
        that observation.
    as_of
        date used by ``forecast.end: as_of``.

    Returns ``{variable: {exp_id: table}}``.
    """
    from .orchestrator import _spawn_ensemble

    fcfg = cfg.get("forecast", {}) or {}
    variables = list(fcfg.get("variables", ["LAID"]) if variables is None else variables)
    end = forecast_end(cfg, as_of)
    curves = selected_curves(cfg, result)
    if int(fcfg.get("n_ensemble", 30)) > 1 and len(curves) == 1:
        logger.warning("The calibration returned a single parameter set, so the range equals the "
                       "best curve. Use an estimator that keeps its samples, such as glue.")
    thetas = [{name: row[name] for name in result.best_theta} for _, row in curves.iterrows()]
    logger.info("Forecast: running %d parameter set(s) for %s", len(thetas), ", ".join(variables))
    runs = _spawn_ensemble(cfg, thetas, result.experiments)

    out: dict[str, dict[str, pd.DataFrame]] = {variable: {} for variable in variables}
    for exp in result.experiments:
        members = [run[exp] for run in runs]
        failed = [m for m in members if str(m.status).lower() == "error"]
        if failed:
            logger.warning("%s: %d of %d curves failed and are left out: %s", exp, len(failed),
                           len(members), str(failed[0].message)[:200])
        for variable in variables:
            table = ensemble_percentiles(
                [None if str(m.status).lower() == "error" else forecast_curve(m, cfg, variable)
                 for m in members],
                variable=variable, weights=curves["weight"], best=0)
            if table.empty:
                logger.warning("%s: no simulated values of %s; check that engine.timeseries_outputs "
                               "(and for APSIM the daily report) provides it.", exp, variable)
            elif end is not None:
                table = table[table["date"] <= end].reset_index(drop=True)
            if last_obs is not None:
                seen = _last_obs_for(last_obs, variable, cfg) or {}
                table = _mark_phase(table, seen.get(exp))
                if bool(fcfg.get("anchor_continuity", True)) and exp in seen:
                    table = _anchor_by_treatment(table, seen[exp], exp, int(fcfg.get("decay_days", 21)))
            out[variable][exp] = table
    return out


def forecast_lai(cfg: dict, result, *, last_obs: dict | None = None,
                 variable: str = "LAID") -> dict[str, pd.DataFrame]:
    """Forecast one variable (default LAI): ``{exp_id: table}``.

    ``last_obs`` is ``{exp_id: {treatment: (date, value)}}``, or ``{exp_id: (date, value)}``
    for an experiment with a single treatment. The ``last_obs`` that ``nowcast`` returns,
    keyed by variable, works too. See :func:`forecast_variables` for the columns.
    """
    if last_obs and _last_obs_for(last_obs, variable, cfg) is None:
        last_obs = {variable: last_obs}
    return forecast_variables(cfg, result, [variable], last_obs=last_obs or None)[variable]


def _last_obs_for(last_obs: dict | None, variable: str, cfg: dict) -> dict | None:
    """Last observations of one variable, found by its own or its model name."""
    names = (cfg.get("engine") or {}).get("timeseries_outputs", {}) or {}
    for name, seen in (last_obs or {}).items():
        if names.get(name, name) == names.get(variable, variable):
            return seen
    return None


def _mark_phase(table: pd.DataFrame, last) -> pd.DataFrame:
    """Label each day ``fitted`` (observations up to it) or ``predicted``."""
    if table.empty:
        return table
    out = table.copy()
    if last is None:
        limit = pd.Series(pd.NaT, index=out.index)
    elif isinstance(last, dict):
        dates = {int(trt): pd.Timestamp(date) for trt, (date, _) in last.items()}
        limit = (pd.to_datetime(out["treatment"].map(dates)) if "treatment" in out.columns
                 else pd.Series(max(dates.values()), index=out.index))
    else:
        limit = pd.Series(pd.Timestamp(last[0]), index=out.index)
    out.insert(out.columns.get_loc("date") + 1, "phase",
               np.where(out["date"] <= limit, "fitted", "predicted"))
    return out


def _anchor_by_treatment(forecast: pd.DataFrame, last, exp: str, decay: int) -> pd.DataFrame:
    """Anchor each treatment to its own last observation."""
    if forecast.empty:
        return forecast
    if "treatment" not in forecast.columns:
        d, v = next(iter(last.values())) if isinstance(last, dict) else last
        return anchor_correction(forecast, v, d, decay_days=decay)
    treatments = forecast["treatment"].unique()
    if not isinstance(last, dict):
        if len(treatments) > 1:
            logger.warning("%s has %d treatments but one untreated last observation; "
                           "anchor correction skipped.", exp, len(treatments))
            return forecast
        last = {int(treatments[0]): last}
    parts = []
    for trt, part in forecast.groupby("treatment", sort=False):
        if int(trt) in last:
            d, v = last[int(trt)]
            part = anchor_correction(part, v, d, decay_days=decay)
        parts.append(part)
    return pd.concat(parts, ignore_index=True)


def forecast_curve(result, cfg, variable):
    """Read a native DSSAT curve or the equivalent normalized adapter output.

    ``variable`` is an own or a model name. ``forecast.treatment`` selects one treatment;
    otherwise all are returned with their ``treatment`` column.
    """
    treatment = (cfg.get('forecast') or {}).get('treatment')
    mapping = (cfg.get('engine') or {}).get('timeseries_outputs', {}) or {}
    target = mapping.get(variable, variable)
    simulated = getattr(result, 'simulated', None)
    if isinstance(simulated, pd.DataFrame) and not simulated.empty:
        rows = simulated[(simulated['kind'] == 'timeseries') & (simulated['variable'] == target)].copy()
        if treatment is not None:
            rows = rows[rows.treatment == int(treatment)]
        rows['date'] = pd.to_datetime(rows['date'], errors='coerce')
        rows[variable] = pd.to_numeric(rows['value'], errors='coerce')
        return rows[['treatment', 'date', variable]]
    curve = result.plantgro
    if curve is not None and variable not in curve and target in curve:
        curve = curve.assign(**{variable: curve[target]})
    if treatment is not None and curve is not None and 'treatment' in curve:
        curve = curve[pd.to_numeric(curve['treatment'], errors='coerce') == int(treatment)]
    return curve


def observation_coverage(results) -> pd.DataFrame:
    """Compare each observation with the span of all tested curves.

    ``results`` are the :class:`ObjectiveResult` objects of the tested parameter sets.
    Returns ``exp_id | treatment | user_var | date | obs | sigma | sim_min | sim_max |
    inside``; ``inside`` allows for the observation error.
    """
    key = ["exp_id", "treatment", "user_var", "date", "repeat"]
    tables = []
    for result in results:
        table = result.residuals
        if table is None or table.empty:
            continue
        table = table[["exp_id", "treatment", "user_var", "date", "obs", "sigma", "sim",
                       "missing_simulation"]].copy()
        table["repeat"] = table.groupby(key[:-1], dropna=False).cumcount()
        table["sim"] = table["sim"].where(~table["missing_simulation"].astype(bool))
        tables.append(table)
    columns = key[:-1] + ["obs", "sigma", "sim_min", "sim_max", "inside"]
    if not tables:
        return pd.DataFrame(columns=columns)
    out = pd.concat(tables, ignore_index=True).groupby(key, dropna=False, sort=False).agg(
        obs=("obs", "first"), sigma=("sigma", "first"), sim_min=("sim", "min"),
        sim_max=("sim", "max")).reset_index()
    out["inside"] = ((out["obs"] >= out["sim_min"] - out["sigma"])
                     & (out["obs"] <= out["sim_max"] + out["sigma"]))
    return out[columns]


def target_table(cfg: dict, result) -> pd.DataFrame:
    """How the best curve fits each objective.

    ``variable | share | n_obs | last_obs | error | rmse``: ``share`` as configured in
    ``objective.targets`` (missing without targets), ``error`` in units of the
    observation error and ``rmse`` in the variable's own unit.
    """
    from .objective import objective_targets
    shares = objective_targets(cfg)
    resid = result.best.residuals
    observed = [] if resid.empty else sorted(set(resid["user_var"].astype(str)))
    rows = []
    for name in [*shares, *(v for v in observed if v not in shares)]:
        part = resid[resid["user_var"].astype(str) == name] if observed else resid
        real = part[~part["missing_simulation"].astype(bool)] if len(part) else part
        rows.append({
            "variable": name, "share": shares.get(name, np.nan), "n_obs": len(part),
            "last_obs": pd.to_datetime(part["date"]).max() if len(part) else pd.NaT,
            "error": float(np.sqrt(np.mean((real["resid"] / real["sigma"]) ** 2))) if len(real) else np.nan,
            "rmse": float(np.sqrt(np.mean(real["resid"] ** 2))) if len(real) else np.nan})
    return pd.DataFrame(rows, columns=["variable", "share", "n_obs", "last_obs", "error", "rmse"])
