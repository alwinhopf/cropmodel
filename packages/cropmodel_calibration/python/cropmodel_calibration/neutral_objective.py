import numpy as np
import pandas as pd
from .objective import _error_floor, _sigma

def _has_simulated(results: dict) -> bool:
    return any(
        isinstance(getattr(result, "simulated", None), pd.DataFrame)
        and not getattr(result, "simulated").empty
        for result in (results or {}).values()
    )

def _adapter_mapping(variable: object, kind: str, cfg: dict) -> tuple[str, str]:
    """Return ``(user variable, simulated variable)`` for one observation."""
    engine = cfg.get("engine", {}) or {}
    mapping = engine.get("timeseries_outputs", {}) if kind == "timeseries" else engine.get("scalar_outputs", {})
    mapping = mapping or {}
    inverse = {str(value): str(key) for key, value in mapping.items()}
    name = str(variable)
    if name in mapping:
        return name, str(mapping[name])
    if name in inverse:
        return inverse[name], name
    return name, name

def _adapter_residuals(results: dict, obs_table: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    columns = [
        "exp_id", "treatment", "user_var", "dssat", "kind", "date",
        "obs", "sim", "missing_simulation", "sigma", "weight", "resid",
    ]
    if obs_table is None or obs_table.empty:
        return pd.DataFrame(columns=columns)

    rows = []
    objective = cfg.get("objective", {}) or {}
    weights = objective.get("weights", {}) or {}
    missing_penalty = float(objective.get("missing_simulation_penalty", 1000.0))
    for _, observation in obs_table.iterrows():
        kind = str(observation.get("kind", "timeseries")).lower()
        user_var, simulated_var = _adapter_mapping(observation.get("variable"), kind, cfg)
        exp_id = str(observation.get("exp_id"))
        treatment = int(observation.get("treatment", 1))
        date = pd.to_datetime(observation.get("date"), errors="coerce")
        matches = pd.DataFrame()
        result = results.get(exp_id)
        simulated = getattr(result, "simulated", None)
        if isinstance(simulated, pd.DataFrame) and not simulated.empty:
            matches = simulated[
                (simulated["exp_id"].astype(str) == exp_id)
                & (pd.to_numeric(simulated["treatment"], errors="coerce") == treatment)
                & (simulated["variable"].astype(str) == simulated_var)
            ]
            if kind == "timeseries" and pd.notna(date):
                matches = matches[matches["kind"].astype(str) == "timeseries"]
                dates = pd.to_datetime(matches.get("date"), errors="coerce")
                exact = matches[dates == date]
                policy = objective.get("timeseries_after_simulation_policy", "missing")
                if exact.empty and policy == "carry_forward" and dates.notna().any() and date > dates.max():
                    exact = matches.loc[[dates.idxmax()]]
                matches = exact
            elif kind != "timeseries":
                matches = matches[matches["kind"].astype(str).isin([kind, "scalar", "phenology"])]
                # Runtime events can be dated scalars (e.g. multiple harvests).
                # Keep the full identity instead of matching every event in a cycle.
                if kind == 'scalar' and pd.notna(date) and 'date' in matches:
                    matches = matches[pd.to_datetime(matches['date'], errors='coerce') == date]
        if len(matches) > 1:
            raise ValueError(f"Ambiguous simulation identity: {exp_id}/{treatment}/{simulated_var}/{date}")
        if not matches.empty and observation.get("unit") and matches.iloc[0].get("unit"):
            if str(observation["unit"]) != str(matches.iloc[0]["unit"]):
                raise ValueError(f"Unit mismatch for {user_var}: convert units using the report scale/offset before scoring")
        sim_value = float(matches.iloc[0]["value"]) if not matches.empty else np.nan
        obs_value = float(observation["value"])
        missing = not np.isfinite(sim_value)
        if missing:
            sim_value = obs_value + missing_penalty
        raw_sigma = observation.get("sigma", np.nan)
        sigma = (max(float(raw_sigma), _error_floor(user_var, cfg)) if pd.notna(raw_sigma) and float(raw_sigma) > 0
                 else _sigma(user_var, obs_value, cfg))
        raw_weight = observation.get("weight", np.nan)
        weight = float(raw_weight) if pd.notna(raw_weight) else float(weights.get(user_var, 1.0))
        rows.append({
            "exp_id": exp_id, "treatment": treatment, "user_var": user_var,
            "dssat": simulated_var, "kind": kind, "date": date,
            "obs": obs_value, "sim": sim_value, "missing_simulation": missing,
            "sigma": sigma, "weight": weight, "resid": sim_value - obs_value,
        })
    return pd.DataFrame(rows, columns=columns)
