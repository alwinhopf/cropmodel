"""Optional, explicit hydraulic predictions using the authors' model backends.

Inputs are USDA texture percentages, fine-earth bulk density (g/cm3), organic
carbon percent and mean depth (cm). Outputs remain fine-earth volume fractions;
callers must explicitly convert the volume basis before writing a SOL file.
Retention conditioning is disabled unless explicitly requested for Rosetta.
"""
from __future__ import annotations

import importlib.metadata
from functools import lru_cache
import json
from pathlib import Path
import subprocess
import tempfile

import numpy as np
import pandas as pd

from .soil_hydraulics import number, saxton_rawls, vg_theta


@lru_cache(maxsize=4)
def _rosetta_model(code):
    from rosetta import Rosetta
    return Rosetta(3, code)


def _texture(row):
    values = [number(row.get(k)) for k in ("sand", "silt", "clay")]
    if not np.isfinite(values[1]) and np.isfinite(values[0]) and np.isfinite(values[2]):
        values[1] = 100-values[0]-values[2]
    if not all(0 <= v <= 100 for v in values) or abs(sum(values)-100) > .1:
        raise ValueError("PTFs require USDA sand/silt/clay percentages summing to 100 (+/-0.1)")
    return values


def _curve(parameters, heads):
    r, s, a, n = parameters
    return [vg_theta(p, r, s, a, n, alpha_units="cm^-1") for p in heads]


def predict_soil_hydraulics(df, method="rosetta", dul_kpa=33, condition_on_retention=False):
    """Predict a batch without overwriting observations or imputing predictors.

    Methods: saxton_rawls, rosetta (Rosetta3), euptfv2 (native R euptf2).
    Rosetta selects texture-only or texture+BD; euptfv2 selects predictors per
    complete row. Uncertainty semantics and model versions accompany each row.
    Retention conditioning is opt-in, Rosetta-only, and requires theta33 and
    optionally theta1500, both fine-earth fractions with conditioning_basis
    explicitly "fine_earth". The validation workflow never enables this option.
    """
    if method not in ("saxton_rawls", "rosetta", "euptfv2"):
        raise ValueError("Unknown PTF method")
    if dul_kpa not in (10, 33):
        raise ValueError("dul_kpa must be 10 or 33")
    if not isinstance(condition_on_retention, (bool, np.bool_)):
        raise ValueError("condition_on_retention must be boolean")
    condition_on_retention = bool(condition_on_retention)
    if condition_on_retention and method != "rosetta":
        raise ValueError("Retention conditioning is supported only by Rosetta")
    rows = df.to_dict("records")
    for row in rows:
        _texture(row)
    if not rows:
        return pd.DataFrame(columns=["SLLL", "SDUL", "SSAT", "ptf_provenance"])
    if method == "euptfv2":
        return _euptf(rows, dul_kpa)
    outputs = []
    for row in rows:
        record = dict(method=method, output_basis="fine_earth", dul_kpa=dul_kpa,
                      ll_kpa=1500, head_convention="rho1000_g9.80665",
                      uses_retention_predictors=condition_on_retention,
                      silt_from_texture_closure=not np.isfinite(number(row.get("silt"))))
        if method == "saxton_rawls":
            if dul_kpa != 33:
                raise ValueError("Saxton-Rawls supplies 33-kPa retention only")
            om = number(row.get("soc_pct"))*1.724
            result = saxton_rawls(row["sand"], row["clay"], om, policy="strict")
            bd = number(row.get("bdod"))
            record.update(coefficient="published", oc_to_om=1.724,
                          uncertainty="not supplied", outside_domain=bool(om>8 or float(row["clay"])>60 or
                          (np.isfinite(bd) and not 1 <= bd <= 1.8)))
        else:
            try:
                from rosetta import Rosetta
            except ImportError as exc:
                raise ImportError("Rosetta requires Python >=3.11 and rosetta-soil==0.3.2") from exc
            version = importlib.metadata.version("rosetta-soil")
            if version != "0.3.2":
                raise RuntimeError("Validated Rosetta backend is rosetta-soil==0.3.2")
            values = _texture(row)
            bd = number(row.get("bdod"))
            if np.isfinite(bd):
                if not 0 < bd < 3:
                    raise ValueError("Bulk density must be in (0,3) g/cm3")
                values.append(bd)
            if condition_on_retention:
                third = number(row.get("theta33"))
                dry = number(row.get("theta1500"))
                if len(values) != 4 or row.get("conditioning_basis") != "fine_earth" or not 0 < third < 1:
                    raise ValueError("Rosetta conditioning requires BD, theta33 fraction and conditioning_basis=fine_earth")
                values.append(third)
                if np.isfinite(dry):
                    if not 0 < dry < third:
                        raise ValueError("Require 0 < theta1500 < theta33 for conditioning")
                    values.append(dry)
                record["conditioning_fine_earth"] = dict(theta33=third, theta1500=dry if np.isfinite(dry) else None)
            code = len(values)-1
            retc, ks = _rosetta_model(code).predict(np.asarray([values]))
            parameters = np.asarray(retc)[:, 0, :].copy()
            parameters[:, 2:] = 10**parameters[:, 2:]
            predictions = np.asarray([_curve(p, [1500, dul_kpa, 0]) for p in parameters])
            valid = np.isfinite(predictions).all(axis=1)
            if not valid.all():
                raise ValueError(f"Rosetta produced {int((~valid).sum())} invalid bootstrap curves")
            result = dict(zip(("SLLL", "SDUL", "SSAT"), predictions.mean(axis=0)))
            for i, field in enumerate(("SLLL", "SDUL", "SSAT")):
                result[field+"_q05"], result[field+"_q95"] = np.quantile(predictions[:, i], [.05, .95])
            conductivity = 10**np.asarray(ks)[:, 0, 0]/24
            if not np.isfinite(conductivity).all() or not (conductivity > 0).all():
                raise ValueError("Rosetta produced invalid bootstrap conductivity")
            result["SSKS"] = float(np.mean(conductivity))
            result["SSKS_q05"], result["SSKS_q95"] = np.quantile(conductivity, [.05, .95])
            record.update(version=version, model="Rosetta3", model_code=code,
                          uncertainty="90% bootstrap model interval; not observation prediction interval",
                          bootstrap_members=len(parameters), invalid_members=0,
                          point_estimate="mean of bootstrap predictions", conductivity_units="cm/h")
        result["ptf_provenance"] = json.dumps(record, allow_nan=False)
        outputs.append(result)
    return pd.DataFrame(outputs)


def _euptf(rows, dul_kpa):
    from .discovery import find_rscript
    predictors = []
    for row in rows:
        x = dict(zip(("USSAND", "USSILT", "USCLAY"), _texture(row)))
        depth = number(row.get("depth_mid_cm"))
        if not np.isfinite(depth) or depth < 0:
            raise ValueError("euptfv2 requires depth_mid_cm (mean depth in cm)")
        x["DEPTH_M"] = depth
        for original, target in (("soc_pct", "OC"), ("bdod", "BD")):
            v = number(row.get(original))
            if np.isfinite(v):
                if (target == "BD" and not 0 < v < 3) or (target == "OC" and not 0 <= v <= 100):
                    raise ValueError(f"Invalid {original}")
                x[target] = v
        predictors.append(x)
    executable = find_rscript()
    if not executable:
        raise RuntimeError("euptfv2 requires Rscript and the optional euptf2 R package")
    with tempfile.TemporaryDirectory(prefix="cropmodel-euptf-") as tmp:
        source, destination = Path(tmp)/"input.json", Path(tmp)/"output.json"
        source.write_text(json.dumps(predictors, allow_nan=False), encoding="utf-8")
        process = subprocess.run([executable, "--vanilla", str(Path(__file__).with_name("soil_euptf_runner.R")),
                                  str(source), str(destination)], capture_output=True, text=True, timeout=600)
        if process.returncode or not destination.exists():
            raise RuntimeError("euptfv2 backend failed: " + process.stdout[-3000:] + process.stderr[-3000:])
        results = json.loads(destination.read_text(encoding="utf-8"))
    if len(results) != len(rows):
        raise RuntimeError("euptfv2 changed the batch row count")
    output = []
    for original, raw in zip(rows, results):
        values = _curve([raw[k] for k in ("THR", "THS", "ALP", "N")], [1500, dul_kpa, 0])
        if not np.isfinite(values).all():
            raise ValueError("euptfv2 returned an invalid retention curve")
        result = dict(zip(("SLLL", "SDUL", "SSAT"), values))
        result["SSKS"] = raw["KS"]/24
        for point in raw["point"]:
            target = {"FC":"theta_330cm", "WP":"theta_15000cm", "KS":"SSKS"}[point["target"]]
            divisor = 24 if point["target"] == "KS" else 1
            for suffix,key in (("","value"),("_q05","lower"),("_q95","upper")):
                result[target+suffix] = point[key]/divisor
        result["ptf_provenance"] = json.dumps(dict(method="euptfv2", version=raw["version"],
            model=raw["model"], output_basis="fine_earth", dul_kpa=dul_kpa, ll_kpa=1500,
            head_convention="rho1000_g9.80665", uses_retention_predictors=False,
            silt_from_texture_closure=not np.isfinite(number(original.get("silt"))),
            uncertainty="native parameter marginal quantiles; not a joint retention interval",
            parameter_quantiles=raw["quantiles"], quantile_probabilities=[.05,.5,.95],
            native_point_models=raw["point"],
            native_point_heads_cm=dict(FC=330,WP=15000),
            native_point_uncertainty="quantile regression forest, central 90% interval",
            applicability="European calibration; validate before regional extrapolation",
            conductivity_units="cm/h"), allow_nan=False)
        output.append(result)
    return pd.DataFrame(output)


def fill_soil_hydraulics(df, method="rosetta", policy="strict"):
    """Fill only absent limits using an explicit optional method and volume basis."""
    from .soil_hydraulics import resolve_frame
    inputs = df.copy()
    if method is not None:
        inputs["ptf_method"] = method
    return resolve_frame(inputs, policy=policy)
