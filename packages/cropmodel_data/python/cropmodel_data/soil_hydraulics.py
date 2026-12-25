"""Shared hydraulic units, PTFs and auditable property-level gap filling.

Saxton & Rawls (2006): https://doi.org/10.2136/sssaj2005.0117.
Legacy floors are compatibility choices, not published PTF coefficients or
universal DSSAT solver requirements. No missing horizon is created here.
"""
from __future__ import annotations

import json
import math
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

from .config import get_config_value

FIELDS = ("SLLL", "SDUL", "SSAT")
CM_PER_KPA = 100000.0 / (1000.0 * 9.80665)  # rho_water=1000 kg/m3, standard gravity
PARTICLE_DENSITY = 2.65  # g/cm3; DSSAT derives pore space from SBDM with the same value


def number(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return math.nan
    return result if math.isfinite(result) and result not in (-99, -999, -9999) else math.nan


def hydraulic_policy(policy=None):
    result = policy or get_config_value("soil.hydraulics.policy", "legacy")
    if result not in ("legacy", "strict"):
        raise ValueError("soil.hydraulics.policy must be legacy or strict")
    return result


def predictor(value, default, name):
    """No silent input imputation; historical defaults require explicit opt-in."""
    value = number(value)
    if math.isfinite(value):
        return value
    mode = get_config_value("soil.hydraulics.missing_predictors", "error")
    if mode != "legacy":
        raise ValueError(f"Missing soil predictor {name}; supply data or explicitly enable legacy input defaults")
    warnings.warn(f"Legacy soil assumption: {name}={default}; not an observation", stacklevel=2)
    return float(default)


def water_fraction(value, units="fraction", basis="whole_soil", coarse_fragments_pct=0., bulk_density=None):
    """Convert once to whole-soil volumetric fraction (nonporous fragments).

    SoilGrids wv maps use cm3/dm3 (/1000); SSURGO tension columns use
    whole-soil volume percent (/100). Gravimetric data require compatible BD.
    """
    if units not in ("fraction", "percent", "cm3/dm3", "gravimetric_percent"):
        raise ValueError(f"Unsupported hydraulic units: {units}")
    if basis not in ("whole_soil", "fine_earth"):
        raise ValueError(f"Unknown hydraulic volume basis: {basis}")
    value = number(value)
    if not math.isfinite(value):
        return math.nan
    if units == "gravimetric_percent":
        bd = number(bulk_density)
        if not (0 < bd <= 3):
            raise ValueError("Gravimetric retention requires compatible positive bulk density")
        value = value / 100 * bd  # water density 1 g/cm3
    else:
        value /= {"fraction": 1, "percent": 100, "cm3/dm3": 1000}[units]
    if not 0 <= value <= 1:
        raise ValueError("Water content outside [0,1] after unit conversion")
    if basis == "fine_earth":
        cf = number(coarse_fragments_pct)
        if not 0 <= cf < 100:
            raise ValueError("Fine-earth conversion requires coarse-fragment volume percent in [0,100)")
        value *= 1 - cf / 100
    return value


def vg_theta(suction_kpa, theta_r, theta_s, alpha, n, *, alpha_units="kPa^-1"):
    """POLARIS alpha is kPa^-1; Rosetta alpha is cm^-1, after log decoding."""
    if alpha_units not in ("kPa^-1", "cm^-1"):
        raise ValueError("Declare alpha_units as kPa^-1 or cm^-1")
    p, r, s, a, exponent = map(number, (suction_kpa, theta_r, theta_s, alpha, n))
    if not (p >= 0 and 0 <= r < s <= 1 and a > 0 and exponent > 1):
        return math.nan
    head = p if alpha_units == "kPa^-1" else p * CM_PER_KPA
    # log-space avoids overflow for dry-end heads or large n.
    log_term = -math.inf if head == 0 else exponent * (math.log(a) + math.log(head))
    return r + (s-r) * math.exp(-(1-1/exponent) * float(np.logaddexp(0, log_term)))


def saxton_rawls(sand_pct, clay_pct, om_pct, *, policy=None, coefficient="published"):
    sand, clay, om = map(number, (sand_pct, clay_pct, om_pct))
    if not (0 <= sand <= 100 and 0 <= clay <= 100 and sand+clay <= 100.000001 and 0 <= om <= 100):
        raise ValueError("Saxton-Rawls requires finite valid sand, clay and OM percent")
    if coefficient not in ("published", "alderman_legacy"):
        raise ValueError("Unknown Saxton-Rawls coefficient variant")
    policy = hydraulic_policy(policy)
    if om > 8 or clay > 60:
        warnings.warn("Saxton-Rawls outside development domain (OM>8% or clay>60%); validate locally", stacklevel=2)
    S, C = sand/100, clay/100
    t15 = -.024*S + .487*C + .006*om + .005*S*om - .013*C*om + .068*S*C + .031
    ll = 1.14*t15 - .02
    c = -.027 if coefficient == "published" else -.013
    t33 = -.251*S + .195*C + .011*om + .006*S*om + c*C*om + .452*S*C + .299
    dul = t33 + 1.283*t33*t33 - .374*t33 - .015
    ts = .278*S + .034*C + .022*om - .018*S*om - .027*C*om - .584*S*C + .078
    if policy == "legacy":
        ll = max(ll, .02)
        dul = max(dul, ll+.04)
    return dict(SLLL=ll, SDUL=dul, SSAT=dul + 1.636*ts - .107 - .097*S + .043)


def pore_space(bulk_density):
    """Pore volume fraction 1 - BD/2.65, or NaN without a usable density."""
    density = number(bulk_density)
    return 1 - density/PARTICLE_DENSITY if 0 < density < PARTICLE_DENSITY else math.nan


def density_limited(estimates, bulk_density):
    """Limit Saxton-Rawls estimates to the pore space of the layer's own density.

    The regression assumes a soil at its normal density. In a denser layer,
    saturation is 1 - BD/2.65 and the 33-kPa content falls by 0.2 of the change
    in saturation (Saxton & Rawls 2006, density adjustment). Estimates are never
    raised, and an unknown density leaves them unchanged.
    """
    pores = pore_space(bulk_density)
    excess = estimates["SSAT"] - pores
    if not excess > 0:
        return dict(estimates)
    return dict(estimates, SDUL=estimates["SDUL"] - .2*excess, SSAT=pores)


def validate_limits(values):
    ll, dul, sat = [number(values[k]) for k in FIELDS]
    if not 0 < ll < dul < sat <= 1:
        raise ValueError("Unresolved/conflicting soil hydraulics: require 0 < SLLL < SDUL < SSAT <= 1")


def adjust_limits(values, *, policy=None, ll_floor=.02, sat_gap=.04):
    out = {k: number(values[k]) for k in FIELDS}
    if not all(math.isfinite(v) for v in out.values()):
        raise ValueError("Missing hydraulic limits cannot be repaired by numerical floors")
    if hydraulic_policy(policy) == "legacy":
        out["SLLL"] = max(out["SLLL"], ll_floor)
        out["SDUL"] = max(out["SDUL"], out["SLLL"]+.04)
        out["SSAT"] = max(out["SSAT"], out["SDUL"]+sat_gap)
    validate_limits(out)
    return out


def curve_limits(theta_r, theta_s, alpha, n, *, sand=None, clay=None, om_pct=None, policy=None):
    raw = dict(SLLL=vg_theta(1500, theta_r, theta_s, alpha, n),
               SDUL=vg_theta(33, theta_r, theta_s, alpha, n), SSAT=number(theta_s))
    methods = {k: "POLARIS_van_genuchten" for k in FIELDS}
    if not all(math.isfinite(v) for v in raw.values()):
        estimates = saxton_rawls(sand, clay, om_pct, policy="strict")
        for k in FIELDS:
            if not math.isfinite(raw[k]):
                raw[k] = estimates[k]
                methods[k] = "saxton_rawls_2006"
    out = adjust_limits(raw, policy=policy)
    out["hydraulic_provenance"] = json.dumps(dict(schema=1, policy=hydraulic_policy(policy),
        methods=methods, raw_limits=raw, adjusted_limits=out.copy(),
        alpha_units="kPa^-1", dul_kpa=33, ll_kpa=1500,
        basis="source_native", head_convention="rho1000_g9.80665"), allow_nan=False)
    return out


def resolve_layer(row, *, policy=None, supplied_units="fraction", supplied_basis="whole_soil", _ptf_prediction=None):
    """Preserve supplied limits; fill only missing properties; reject conflicts.

    Canonical SLLL/SDUL/SSAT columns are DSSAT fractions unless explicit
    per-field *_units / *_basis (or row hydraulic_units/basis) say otherwise.
    Optional wv0010/wv0033/wv1500 are mapped SoilGrids values, not WoSIS codes.
    """
    policy = hydraulic_policy(policy)
    cf = row.get("cfvo", 0.)
    out, records = {}, {}
    dul_kpa = number(row.get("dul_kpa", 33.))
    if dul_kpa not in (10., 33.):
        raise ValueError("dul_kpa must be explicitly 10 or 33")
    for field in FIELDS:
        value = number(row.get(field))
        units = row.get(field+"_units", row.get("hydraulic_units", supplied_units))
        basis = row.get(field+"_basis", row.get("hydraulic_basis", supplied_basis))
        units = supplied_units if pd.isna(units) else units
        basis = supplied_basis if pd.isna(basis) else basis
        out[field] = water_fraction(value, units, basis, cf, row.get("bdod"))
        method = row.get(field+"_method", row.get("hydraulic_method", "unspecified"))
        records[field] = dict(method="supplied", input_method=None if pd.isna(method) else method,
                              input_value=value, units=units, input_basis=basis)
    for field, prop in (("SLLL", "wv1500"), ("SDUL", "wv0010" if dul_kpa == 10 else "wv0033")):
        if not math.isfinite(out[field]) and math.isfinite(number(row.get(prop))):
            # Dataset basis must be declared by the caller, never inferred from scale.
            basis = row.get("retention_basis")
            if basis not in ("fine_earth", "whole_soil"):
                raise ValueError("Mapped retention requires explicit retention_basis")
            out[field] = water_fraction(row[prop], "cm3/dm3", basis, cf)
            records[field] = dict(method="SoilGrids_mapped", property=prop, input_value=number(row[prop]), units="cm3/dm3", input_basis=basis)
    missing = [k for k in FIELDS if not math.isfinite(out[k])]
    ptf = row.get("ptf_method", get_config_value("soil.hydraulics.ptf", "saxton_rawls"))
    if pd.isna(ptf):
        ptf = "saxton_rawls"
    if ptf not in ("saxton_rawls", "rosetta", "euptfv2"):
        raise ValueError("Unknown soil.hydraulics.ptf")
    if missing and ptf != "saxton_rawls":
        from .soil_ptf import predict_soil_hydraulics
        conditioning = row.get("ptf_condition_on_retention", False)
        if pd.isna(conditioning): conditioning = False
        predicted = _ptf_prediction
        if predicted is None:
            predicted = predict_soil_hydraulics(pd.DataFrame([dict(row)]), ptf, dul_kpa,
                condition_on_retention=conditioning).iloc[0]
        metadata = json.loads(predicted["ptf_provenance"])
        for field in missing:
            out[field] = water_fraction(predicted[field], "fraction", "fine_earth", cf)
            records[field] = dict(method=ptf, raw_estimate=float(predicted[field]),
                input_basis="fine_earth", coarse_fragments_pct=number(cf),
                estimator=metadata, adjustment="none; optional PTFs use strict ordering")
            for q in ("q05", "q95"):
                if field+"_"+q in predicted:
                    records[field][q] = water_fraction(predicted[field+"_"+q], "fraction", "fine_earth", cf)
        missing = []
    if missing:
        if "SDUL" in missing and dul_kpa != 33:
            raise ValueError("Saxton-Rawls supplies 33-kPa DUL, not 10-kPa DUL")
        sand, clay, om = row.get("sand"), row.get("clay"), number(row.get("soc_pct"))*1.724
        raw = saxton_rawls(sand, clay, om, policy="strict")
        normal = saxton_rawls(sand, clay, om, policy=policy) if policy == "legacy" else raw
        # A supplied saturation already states the pore space, so leave SDUL alone then.
        estimated = density_limited(normal, row.get("bdod")) if "SSAT" in missing else normal
        for field in missing:
            out[field] = water_fraction(estimated[field], "fraction", "fine_earth", cf)
            records[field] = dict(method="saxton_rawls_2006", coefficient="published", input_basis="fine_earth",
                                  raw_estimate=raw[field], policy_estimate=estimated[field],
                                  sand_pct=number(sand), clay_pct=number(clay), om_pct=om,
                                  oc_to_om=1.724, outside_domain=om>8 or number(clay)>60 or
                                  (math.isfinite(number(row.get("bdod"))) and not 1 <= number(row.get("bdod")) <= 1.8),
                                  coarse_fragments_pct=number(cf))
        if estimated["SSAT"] < normal["SSAT"]:
            if policy == "legacy":
                # Supplied field capacity can reach the pore space. Keep the
                # library's 0.04 gaps then, but never exceed the plain estimate.
                if "SDUL" in missing:
                    out["SDUL"] = max(out["SDUL"], out["SLLL"]+.04)
                out["SSAT"] = min(water_fraction(normal["SSAT"], "fraction", "fine_earth", cf),
                                  max(out["SSAT"], out["SDUL"]+.04))
            records["SSAT"].update(bulk_density=number(row.get("bdod")), pore_space=estimated["SSAT"])
    validate_limits(out)
    for field in FIELDS:
        records[field]["value"] = out[field]
        records[field]["output_basis"] = "whole_soil"
    assumptions = ["nonporous coarse fragments"]
    if "cfvo" not in row:
        assumptions.append("coarse-fragment volume not supplied: assumed zero")
    records.update(schema=1, policy=policy, dul_kpa=dul_kpa, ll_kpa=1500,
                   head_convention="rho1000_g9.80665", assumptions=assumptions)
    # JSON-safe missing metadata, with the same null convention as R/jsonlite.
    def clean(x):
        if isinstance(x, dict): return {k: clean(v) for k,v in x.items()}
        if isinstance(x, float) and not math.isfinite(x): return None
        return x
    out["hydraulic_provenance"] = json.dumps(clean(records), separators=(",", ":"), allow_nan=False)
    return out


def resolve_frame(df, *, policy=None):
    out = df.copy()
    results = []
    groups, predictions = {}, {}
    for position, (_, row) in enumerate(out.iterrows()):
        method = row.get("ptf_method", get_config_value("soil.hydraulics.ptf", "saxton_rawls"))
        if pd.isna(method) or method == "saxton_rawls": continue
        dul = number(row.get("dul_kpa", 33))
        mapped = {"SLLL":"wv1500", "SDUL":"wv0010" if dul == 10 else "wv0033"}
        missing = any(not math.isfinite(number(row.get(field))) and
                      not math.isfinite(number(row.get(mapped.get(field, "")))) for field in FIELDS)
        if missing:
            condition = row.get("ptf_condition_on_retention", False)
            if pd.isna(condition): condition = False
            groups.setdefault((method, dul, condition), []).append(position)
    if groups:
        from .soil_ptf import predict_soil_hydraulics
        for (method, dul, condition), positions in groups.items():
            batch = predict_soil_hydraulics(out.iloc[positions], method, dul, condition_on_retention=condition)
            predictions.update({position:batch.iloc[i] for i,position in enumerate(positions)})
    for position, (_, row) in enumerate(out.iterrows()):
        try:
            results.append(resolve_layer(row, policy=policy, _ptf_prediction=predictions.get(position)))
        except ValueError as exc:
            missing = [k for k in ("sand", "clay", "soc_pct", "cfvo") if k in row and not math.isfinite(number(row[k]))]
            detail = ", ".join(f"{k} at {number(row.get('depth_bottom')):g} cm" for k in missing)
            raise ValueError(f"{detail + ': ' if detail else ''}{exc}") from exc
    for field in (*FIELDS, "hydraulic_provenance"):
        out[field] = [r[field] for r in results]
    return out


def usda_layer(aggregate, sand, clay, om):
    """NRCS tension fields are already whole-soil volumetric percent."""
    from .soil_ssurgo_alderman import _is_coarse_texture
    coarse = _is_coarse_texture(sand, 100-sand-clay, clay)
    tenth, third = number(aggregate.get("wtenthbar_r")), number(aggregate.get("wthirdbar_r"))
    use_tenth = coarse and math.isfinite(tenth)
    dul = tenth if use_tenth else third
    return resolve_layer(dict(sand=sand, clay=clay, soc_pct=om/1.724,
        bdod=number(aggregate.get("bulk_density")),
        SLLL=number(aggregate.get("wfifteenbar_r"))/100, SDUL=dul/100,
        SSAT=number(aggregate.get("wsatiated_r"))/100, SSAT_method="NRCS_wsatiated_r",
        dul_kpa=10 if use_tenth else 33))


def usda_conductivity(aggregate, hydraulic, sand, clay, om):
    """Keep the conductivity equation's 33-kPa target separate from DUL."""
    record = json.loads(hydraulic["hydraulic_provenance"])
    theta33 = hydraulic["SDUL"]
    if record.get("dul_kpa") == 10:
        third = number(aggregate.get("wthirdbar_r"))
        theta33 = third/100 if math.isfinite(third) else saxton_rawls(sand, clay, om)["SDUL"]
    return saxton_conductivity(hydraulic["SSAT"], theta33, hydraulic["SLLL"])


def supplied_frame(df, source, *, policy=None):
    """Apply an explicit compatibility policy to source hydraulic rasters."""
    out = df.copy()
    for index, row in out.iterrows():
        raw = {k: number(row[k]) for k in FIELDS}
        adjusted = adjust_limits(raw, policy=policy, ll_floor=0)
        for k, value in adjusted.items():
            out.loc[index, k] = value
        out.loc[index, "hydraulic_provenance"] = json.dumps(dict(
            schema=1, source=source, method="supplied_hydraulic_rasters",
            policy=hydraulic_policy(policy), raw_limits=raw, adjusted_limits=adjusted,
            dul_source=str(row.get("dul_source", "unspecified")),
            basis="source_native", assumptions=["BD=(1-SAT)*2.65 g/cm3", "nonporous coarse fragments unavailable"]), allow_nan=False)
    return out


def alderman_limits(raw, estimates, *, dul_kpa=33, policy=None):
    """Retain the named legacy coefficient and make every floor auditable."""
    selected, methods = {}, {}
    for field in FIELDS:
        observed = number(raw.get(field))
        selected[field] = observed if math.isfinite(observed) else number(estimates.get(field))
        methods[field] = "source_retention_or_density" if math.isfinite(observed) else "saxton_rawls_alderman_legacy"
    adjusted = selected.copy()
    if hydraulic_policy(policy) == "legacy":
        adjusted = {k: min(.95, max(.001, v)) if math.isfinite(v) else v for k,v in selected.items()}
        if math.isfinite(adjusted.get("SLLL", float("nan"))):
            adjusted["SLLL"] = min(.94, adjusted["SLLL"])
        if math.isfinite(adjusted.get("SDUL", float("nan"))):
            adjusted["SDUL"] = min(.98, adjusted["SDUL"])
    adjusted = adjust_limits(adjusted, policy=policy, sat_gap=.02)
    record = dict(schema=1, policy=hydraulic_policy(policy), coefficient="alderman_legacy",
                  clay_om_theta33=-.013, oc_to_om=1.72, raw_limits=selected,
                  adjusted_limits=adjusted.copy(), methods=methods,
                  dul_kpa=dul_kpa, ll_kpa=1500, basis="whole_soil",
                  assumptions=["nonporous coarse fragments", "mineral particle density 2.65 g/cm3 when absent"])
    adjusted['hydraulic_provenance'] = json.dumps(record, allow_nan=False)
    return adjusted


def write_provenance(df, sol_path, source):
    """Sidecar records original/generated values and binds them to the SOL hash."""
    import hashlib
    from .weather_gridded_common import atomic_write_weather
    rows = []
    for _, row in df.iterrows():
        raw = row.get("hydraulic_provenance")
        record = json.loads(raw) if isinstance(raw, str) else {"method": "source_adapter", "source": source}
        record["depth_bottom_cm"] = number(row.get("depth_bottom", row.get("SLB")))
        record["pre_serialization_limits"] = {k: number(row.get(k)) for k in FIELDS}
        record["written_limits"] = {k: float(f"{number(row.get(k)):.3f}") for k in FIELDS}
        if source in ("isdasoil", "lucas"):
            record["depth_extrapolation"] = "below 50 cm" if source == "isdasoil" else "below 20 cm"
            record["coarse_fragment_assumption"] = "zero; no fragment observations in this adapter"
        if source == "lucas":
            record["density_method"] = "(1-SAT)*2.65, clipped to 0.9-1.8 g/cm3"
        rows.append(record)
    payload = dict(schema=1, source=source, sol_sha256=hashlib.sha256(Path(sol_path).read_bytes()).hexdigest(), layers=rows)
    atomic_write_weather(str(sol_path)+".hydraulics.json", json.dumps(payload, indent=2, allow_nan=False))


def saxton_conductivity(theta_s, theta_33, theta_1500, coarse_fraction=0.):
    """Whole-soil limits -> SSKS (cm/h), nonporous fragment volume basis.

    Saxton & Rawls (2006), equations 19 and 22: eliminating rock mass
    fraction gives K_bulk/K_matrix = (1-Rv)/(1+Rv/2).
    """
    cf = number(coarse_fraction)
    if not math.isfinite(cf) or not 0 <= cf < 1:
        raise ValueError("Coarse-fragment volume fraction must be in [0,1)")
    sat, dul, ll = (number(v) / (1-cf) for v in (theta_s, theta_33, theta_1500))
    if not all(math.isfinite(v) for v in (sat, dul, ll)) or not 0 < ll < dul < sat <= 1:
        raise ValueError("Conductivity estimation requires ordered fine-earth hydraulic limits in (0,1]")
    slope = math.log(dul/ll) / math.log(1500./33.)
    ks = 1930. * (sat-dul)**(3.-slope)
    return min(999., max(.001, ks * (1-cf)/(1+cf/2) / 10.))
