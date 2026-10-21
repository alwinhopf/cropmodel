"""Run fixed PTFs against public measurements; all downloads/results stay external.

Run from an installed cropmodel environment. --download fetches the DOI archive;
otherwise --data names its extracted DataFiles_v2 folder. No model is retrained
or selected on the evaluation data. Whole geographic groups define uncertainty.
"""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from cropmodel_data import predict_soil_hydraulics
from cropmodel_data.soil_hydraulics import CM_PER_KPA, saxton_conductivity
from cropmodel_data.soil_ptf_validation import geographic_groups, retention_at_head, validation_metrics

URL = "https://datapub.gfz-potsdam.de/download/10.5880.FIDGEO.2023.012-Necwzbu/2023-012_Hohenbrink-et-al_DataFiles.7z"
SHA256 = "8aa1630dbad70c135f5940ac16b545b805ee2bc7b5f56ed9ca2f5ab64141e68e"
SOURCE_HASHES = {
    "BasicProp.csv": "6d2779dfbd4f07c7c8ce6f05058316c169e00de1bc95459a458b8605ab448ff6",
    "MetaData.csv": "231027c7d142808d7ecd4ad68513bb3c55f457e71626e28967bfa4b097ee66c0",
    "RetMeas.csv": "f1a9e6a577c6f9705ae25353ce002b3026ab4b10a3eaf038ef2fce0ffc2efa06",
    "CondMeas.csv": "61c24b91107f7cf8b6e0988c3a0158873b1c9ccecf14a5c62f40b621d888743b",
}


def acquire(cache):
    import py7zr  # optional validation-only archive dependency
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache/"hohenbrink-2023.7z"
    if not archive.exists():
        response = requests.get(URL, timeout=180)
        response.raise_for_status()
        archive.write_bytes(response.content)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise ValueError("Public archive checksum changed; review before using")
    if not (cache/"DataFiles_v2/BasicProp.csv").exists():
        with py7zr.SevenZipFile(archive) as packed:
            for name in packed.getnames():
                if not (cache/name).resolve().is_relative_to(cache.resolve()):
                    raise ValueError("Unsafe archive path")
            packed.extractall(cache)
    return cache/"DataFiles_v2"


def run(data, output, max_pf_gap=.5):
    output.mkdir(parents=True, exist_ok=True)
    for name, expected in SOURCE_HASHES.items():
        if hashlib.sha256((data/name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Public dataset file changed: {name}")
    basic = pd.read_csv(data/"BasicProp.csv")
    meta = pd.read_csv(data/"MetaData.csv")
    meta["group"] = geographic_groups(meta)
    source = basic.merge(meta[["Sample_ID", "group", "Lat", "Lon", "SamplingDepth"]], validate="one_to_one")
    retention = pd.read_csv(data/"RetMeas.csv")
    conductivity = pd.read_csv(data/"CondMeas.csv")
    required = ["Sand_USDA", "Silt_USDA", "Clay_USDA", "BD", "Corg", "SamplingDepth", "Stone"]
    eligible = source[required].notna().all(axis=1) & source.Stone.between(0, 99.9)
    selected = source[eligible].copy()
    # Stone is MASS percent, not cfvo. This is an explicitly labelled sensitivity
    # cohort. VERIFY particle density 2.65 g/cm3 for study-specific fragments.
    selected["rock_volume"] = selected.Stone/100*selected.BD/2.65
    selected["basis_cohort"] = np.where(selected.Stone.eq(0), "confirmed_stone_free", "rock_density_assumption")
    selected["region"] = np.where(selected.Lon.between(-25, 45) & selected.Lat.between(34, 72), "Europe", "outside_Europe")
    selected["domain"] = np.where((selected.Corg*1.724<=8) & (selected.Clay_USDA<=60) & selected.BD.between(1,1.8), "Saxton_domain_screen", "outside_Saxton_screen")
    selected["texture"] = selected.TexClass_USDA
    selected["depth_band"] = pd.cut(selected.SamplingDepth,[-np.inf,30,100,np.inf],labels=["0-30cm","30-100cm",">100cm"]).astype(str)
    predictors = pd.DataFrame(dict(sand=selected.Sand_USDA, silt=selected.Silt_USDA,
        clay=selected.Clay_USDA, bdod=selected.BD*(1-selected.Stone/100)/(1-selected.rock_volume),
        soc_pct=selected.Corg, depth_mid_cm=selected.SamplingDepth)).reset_index(drop=True)
    selected = selected.reset_index(drop=True)
    measured = {}
    for sample, group in retention.groupby("Sample_ID"):
        measured[sample] = {field: retention_at_head(group, head, max_pf_gap)
                           for field,head in (("SLLL",1500*CM_PER_KPA), ("SDUL",33*CM_PER_KPA),
                                              ("theta_330cm",330),("theta_15000cm",15000))}
    ks = conductivity[conductivity.MeasType.eq("KSAT") & conductivity.k.gt(0)].groupby("Sample_ID").k.median()/24
    comparisons, failures, models = [], [], {}
    for method in ("saxton_rawls", "rosetta", "euptfv2"):
        print(f"Predicting {method}: {len(selected)} cores", flush=True)
        if method == "rosetta":
            per_row = []
            for i in range(len(predictors)):
                try:
                    per_row.append(predict_soil_hydraulics(predictors.iloc[[i]], method).iloc[0].to_dict())
                except ValueError as exc:
                    failures.append(dict(sample=selected.iloc[i].Sample_ID,method=method,reason=str(exc)))
                    per_row.append(dict(SLLL=np.nan,SDUL=np.nan,SSAT=np.nan,ptf_provenance="{}"))
            estimates = pd.DataFrame(per_row)
        else:
            estimates = predict_soil_hydraulics(predictors, method)
        models[method] = sorted(set(estimates.ptf_provenance))
        estimates.to_csv(output/f"{method}-predictions.csv", index=False)
        for i, row in selected.iterrows():
            result = estimates.iloc[i]
            factor = 1-row.rock_volume
            ordered = 0 < result.SLLL < result.SDUL < result.SSAT <= 1
            if not ordered:
                failures.append(dict(sample=row.Sample_ID, method=method, reason="unordered_raw_estimates"))
            values = {k: result[k]*factor for k in ("SLLL", "SDUL", "SSAT")}
            obs = measured.get(row.Sample_ID, {})
            fields = ["SLLL", "SDUL", "AWC_mm_per_m", "log10_Ksat_cm_h"]
            if method == "euptfv2":
                fields += ["theta_330cm", "theta_15000cm"]
            for field in fields:
                observed, predicted, gap = np.nan, np.nan, np.nan
                lower, upper = np.nan, np.nan
                if field in ("SLLL", "SDUL", "theta_330cm", "theta_15000cm"):
                    observed, gap = obs.get(field, (np.nan,np.nan))
                    predicted = values[field] if field in values else result[field]*factor
                    lower = result.get(field+"_q05",np.nan)*factor
                    upper = result.get(field+"_q95",np.nan)*factor
                elif field == "AWC_mm_per_m":
                    observed = (obs.get("SDUL",(np.nan,))[0]-obs.get("SLLL",(np.nan,))[0])*1000
                    predicted = (values["SDUL"]-values["SLLL"])*1000
                else:
                    observed = np.log10(ks.get(row.Sample_ID, np.nan))
                    if method == "saxton_rawls" and ordered:
                        # Shared routine has explicit legacy conductivity bounds.
                        kval = saxton_conductivity(values["SSAT"],values["SDUL"],values["SLLL"],row.rock_volume)
                    elif "SSKS" in result:
                        kval = result.SSKS * factor/(1+row.rock_volume/2)
                    else:
                        kval = np.nan
                    predicted = np.log10(kval) if kval > 0 else np.nan
                    correction = factor/(1+row.rock_volume/2)
                    for suffix in ("q05", "q95"):
                        value = result.get("SSKS_"+suffix,np.nan)*correction
                        if value > 0:
                            if suffix == "q05": lower = np.log10(value)
                            else: upper = np.log10(value)
                comparisons.append(dict(sample=row.Sample_ID, group=row.group, method=method, field=field,
                    observed=observed,predicted=predicted,lower=lower,upper=upper,pf_gap=gap,
                    basis_cohort=row.basis_cohort,region=row.region,domain=row.domain,texture=row.texture,depth_band=row.depth_band))
    comparisons = pd.DataFrame(comparisons)
    comparisons["common_prediction_support"] = comparisons.groupby(["sample","field"]).predicted.transform(lambda v: np.isfinite(v).all())
    comparisons.to_csv(output/"comparisons.csv",index=False)
    selected.to_csv(output/"evaluation-cohorts.csv",index=False)
    metrics = []
    for strata in ([],["basis_cohort"],["region"],["domain"],["texture"],["depth_band"]):
        keys = ["method", "field"]+strata
        for key, part in comparisons[comparisons.common_prediction_support].groupby(keys):
            metrics.append(dict(zip(keys,key), **validation_metrics(part)))
    report = dict(dataset="https://doi.org/10.5880/fidgeo.2023.012",license="CC-BY-4.0",
        archive_sha256=SHA256, source_files={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in data.glob("*.csv")},
        total_cores=len(source),common_predictor_cores=len(selected),excluded_cores=int((~eligible).sum()),
        groups=selected.group.nunique(),max_interpolation_pf_gap=max_pf_gap,
        design="External evaluation of fixed published models; no fitting, tuning or target-conditioned predictions",
        independence="Authors describe new measurements; record-level overlap with original PTF training sets is unverified",
        limitations=["Stone-free results are primary; other known-stone cores assume nonporous fragments of density 2.65 g/cm3",
            "Organic carbon is treated as fine-earth mass percent; bulk density is converted from core volume",
            "Unknown stone content excluded; full common-cohort metrics are not representative of all 572 cores",
            "Sample depth is not horizon thickness; AWC is mm per metre, not measured profile storage",
            "Rosetta bootstrap intervals quantify model uncertainty, not total observation error",
            "euptfv2 marginal VG parameter quantiles do not define joint retention coverage",
            "Geographic bootstrap uncertainty is weak with few independent groups",
            "Interpolated dry-end observations may be unavailable; no extrapolation or fitted-curve ground truth"],
        invalid_estimates=failures,metrics=metrics,model_provenance=models)
    (output/"report.json").write_text(json.dumps(report,indent=2,allow_nan=False),encoding="utf-8")
    print(json.dumps({k:report[k] for k in ("total_cores","common_predictor_cores","groups","excluded_cores")}),flush=True)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data",type=Path)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--download",action="store_true")
    parser.add_argument("--max-pf-gap",type=float,default=.5)
    args = parser.parse_args()
    if not args.download and args.data is None:
        parser.error("Provide --data or --download")
    run(acquire(args.output/"cache") if args.download else args.data,args.output,args.max_pf_gap)
