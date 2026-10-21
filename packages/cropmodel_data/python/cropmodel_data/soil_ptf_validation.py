"""Measurement-only validation helpers; no fitting or test-target predictors."""
from __future__ import annotations

import hashlib
import numpy as np
import pandas as pd


def retention_at_head(measurements, head_cm, max_pf_gap=.5):
    """Interpolate measured theta in log10(head), never extrapolate.

    Duplicate measured heads are averaged. Large gaps return NaN, not a fitted
    curve value. The bracket width accompanies each estimate for sensitivity QA.
    """
    if not np.isfinite(head_cm) or head_cm <= 0 or max_pf_gap <= 0:
        raise ValueError("Positive head and interpolation gap required")
    data = measurements[["pF", "theta"]].apply(pd.to_numeric, errors="coerce")
    data = data[np.isfinite(data).all(axis=1) & data.theta.between(0, 1)]
    data = data.groupby("pF", as_index=False).theta.mean().sort_values("pF")
    x, y = data.pF.to_numpy(), data.theta.to_numpy()
    target = np.log10(head_cm)
    exact = np.flatnonzero(np.isclose(x, target, rtol=0, atol=1e-10))
    if len(exact):
        return float(y[exact[0]]), 0.
    i = np.searchsorted(x, target)
    if i == 0 or i == len(x):
        return np.nan, np.nan
    gap = float(x[i]-x[i-1])
    return (float(np.interp(target, x, y)) if gap <= max_pf_gap else np.nan), gap


def geographic_groups(metadata):
    """Conservative connected groups: same 0.1-degree cell OR shared note.

    Missing locations share a contributing-institution group. Identical notes
    naming shared disturbed samples join cells; cores are never randomized.
    """
    parents = list(range(len(metadata)))
    def find(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i
    seen = {}
    for i, row in enumerate(metadata.to_dict("records")):
        lat, lon = row.get("Lat"), row.get("Lon")
        if pd.notna(lat) and pd.notna(lon):
            key = ("cell", int(np.floor(float(lat)*10)), int(np.floor(float(lon)*10)))
        else:
            key = ("missing_location", row.get("Source", "unknown"))
        keys = [key]
        note = str(row.get("Note", "")).strip().lower()
        if "same" in note and ("texture" in note or "corg" in note):
            keys.append(("shared_sample", note))
        for key in keys:
            if key in seen:
                parents[find(i)] = find(seen[key])
            else:
                seen[key] = i
    names = metadata.Sample_ID.astype(str).tolist()
    members = {}
    for i in range(len(names)):
        members.setdefault(find(i), []).append(names[i])
    return [hashlib.sha256("|".join(sorted(members[find(i)])).encode()).hexdigest()[:12]
            for i in range(len(names))]


def validation_metrics(frame, bootstrap=1000):
    """Equal-geographic-group errors and group bootstrap confidence intervals.

    Inputs: observed, predicted, group; optional lower/upper. Intervals describe
    uncertainty of aggregate error on sampled groups, not model predictive CI.
    """
    frame = frame.copy()
    good = np.isfinite(frame[["observed", "predicted"]]).all(axis=1)
    frame = frame[good]
    if frame.empty:
        return dict(n=0, groups=0)
    error = frame.predicted-frame.observed
    moments = pd.DataFrame(dict(group=frame.group, bias=error, mse=error**2, mae=abs(error)))
    grouped = moments.groupby("group")[["bias", "mse", "mae"]].mean()
    values = grouped.mean()
    result = dict(n=len(frame), groups=len(grouped), bias=float(values.bias),
                  rmse=float(np.sqrt(values.mse)), mae=float(values.mae),
                  weighting="equal geographic groups")
    if len(grouped) >= 2 and bootstrap > 0:
        rng = np.random.default_rng(20261019)
        draws = grouped.to_numpy()[rng.integers(len(grouped), size=(bootstrap, len(grouped)))].mean(axis=1)
        draws[:, 1] = np.sqrt(draws[:, 1])
        result["group_bootstrap_95pct"] = {k: np.quantile(draws[:, i], [.025,.975]).tolist()
                                           for i,k in enumerate(("bias", "rmse", "mae"))}
    if {"lower", "upper"}.issubset(frame):
        valid = np.isfinite(frame[["lower", "upper"]]).all(axis=1) & (frame.lower <= frame.upper)
        part = frame[valid].copy()
        if len(part):
            part["covered"] = part.observed.between(part.lower, part.upper).astype(float)
            part["width"] = part.upper-part.lower
            result.update(interval_n=len(part), interval_coverage=float(part.groupby("group").covered.mean().mean()),
                          interval_width=float(part.groupby("group").width.mean().mean()))
    return result
