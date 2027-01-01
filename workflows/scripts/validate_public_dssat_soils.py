"""Controlled public maize experiments with a user-supplied Windows DSSAT install.

Only hydraulics in isolated SOL copies change. No cultivar calibration is done.
Model installation, public-data cache and runs remain external/ignored.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess

import numpy as np
import pandas as pd
import requests

from cropmodel_data import predict_soil_hydraulics
from cropmodel_data.discovery import find_dssat
from cropmodel_data.soil_hydraulics import saxton_conductivity, validate_limits
from cropmodel_data.soil_ptf_validation import validation_metrics
from cropmodel_runtime.output_parser import parse_summary, parse_timeseries, yyddd_to_date

DATA_COMMIT = "6f83f1f0197c3e0afee5467a2a4a77249e27a6de"
EXPERIMENTS = {"SIAZ9501":("SI.SOL","SIAZ9501.WTH"),
               "SIAZ9601":("SI.SOL","SIAZ9601.WTH"),
               "BRPI0202":("BR.SOL","BRPI0201.WTH")}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def acquire(cache):
    manifest=json.loads(Path(__file__).with_name("public_dssat_soil_inputs.json").read_text())
    if manifest["commit"] != DATA_COMMIT:
        raise ValueError("Public dataset manifest/commit mismatch")
    for name,expected in manifest["sha256"].items():
        path = cache/name
        if not path.exists():
            url=f"https://raw.githubusercontent.com/DSSAT/dssat-csm-data/{DATA_COMMIT}/{name}"
            response=requests.get(url,timeout=60)
            response.raise_for_status()
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(response.content)
        if digest(path) != expected:
            raise ValueError(f"Public input hash mismatch: {name}")
    return manifest["sha256"]


def soil_variant(text, ids, method, with_k=False, capacity_factor=1.):
    """Change only fixed six-column hydraulic cells; retain other bytes/lines."""
    lines=text.splitlines(keepends=True)
    locations, rows, profile, active, top = [], [], None, False, 0.
    for index,line in enumerate(lines):
        if line.startswith("*"):
            profile=line[1:].split()[0] if line[1:].split() else None
            active=False
            top=0.
        if line.startswith("@"):
            active=profile in ids and "SLLL" in line and "SLSI" in line
            if active:
                names=line[1:].split()
            continue
        if active and line.strip() and not line.startswith("!"):
            fields=[line[i*6:(i+1)*6].strip() for i in range(len(names))]
            try:
                row={k:float(v) for k,v in zip(names,fields) if k!="SLMH"}
            except ValueError:
                active=False
                continue
            if row["SLCF"] != 0:
                raise ValueError("This experiment workflow requires explicitly stone-free horizons")
            row["depth_mid_cm"]=(top+row["SLB"])/2
            top=row["SLB"]
            rows.append(row)
            locations.append(index)
    if not rows:
        raise ValueError("Requested profiles have no hydraulic rows")
    source=pd.DataFrame(rows)
    if method == "supplied":
        predictions=source.copy()
        predictions["SDUL"]=source.SLLL+(source.SDUL-source.SLLL)*capacity_factor
    else:
        predictors=pd.DataFrame(dict(sand=100-source.SLCL-source.SLSI,silt=source.SLSI,clay=source.SLCL,
            soc_pct=source.SLOC,bdod=source.SBDM,depth_mid_cm=source.depth_mid_cm))
        predictions=predict_soil_hydraulics(predictors,method)
        if method == "saxton_rawls":
            predictions["SSKS"]=[saxton_conductivity(r.SSAT,r.SDUL,r.SLLL) for r in predictions.itertuples()]
    changed=(["SDUL"] if capacity_factor != 1 else []) if method == "supplied" else ["SLLL","SDUL","SSAT"]
    if with_k: changed.append("SSKS")
    for i,index in enumerate(locations):
        validate_limits(predictions.iloc[i])
        line=lines[index]
        for field in changed:
            j=names.index(field)*6
            formatted=f"{predictions.iloc[i][field]:6.3f}"
            if len(formatted)!=6:
                raise ValueError("Hydraulic value cannot fit SOL field")
            line=line[:j]+formatted+line[j+6:]
        # Validate what DSSAT will actually read after fixed-width rounding.
        validate_limits({k:float(line[names.index(k)*6:(names.index(k)+1)*6]) for k in ("SLLL","SDUL","SSAT")})
        lines[index]=line
    return "".join(lines),predictions


def observations(path):
    rows,header=[],[]
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith("@"):
            header=line[1:].split()
        elif header and line.strip() and line.lstrip()[0].isdigit():
            tokens=line.split()
            if len(tokens)==len(header):
                rows.append(dict(zip(header,tokens)))
    frame=pd.DataFrame(rows)
    for column in frame:
        frame[column]=pd.to_numeric(frame[column],errors="coerce").replace(-99,np.nan)
    return frame


def run(installation, output):
    installation=installation.resolve()
    output=output.resolve()
    output.mkdir(parents=True,exist_ok=True)
    executable=find_dssat(installation/"dscsm048.exe") or find_dssat(installation/"dssat-csm.exe")
    if not executable or not (installation/"DSSATPRO.v48").exists():
        raise ValueError("Provide a Windows DSSAT48 installation with DSSATPRO.v48")
    cache=output/"public"
    hashes=acquire(cache)
    comparisons, seasonal, cases, errors = [], [], [], []
    scenarios=[("baseline","supplied",False,1.),("capacity_minus10","supplied",False,.9),
               ("capacity_plus10","supplied",False,1.1)]
    scenarios += [(method+suffix,method,with_k,1.) for method in ("saxton_rawls","rosetta","euptfv2")
                  for suffix,with_k in (("",False),("_with_k",True))]
    profile=(installation/"DSSATPRO.v48").read_text()
    for experiment,(soil,weather) in EXPERIMENTS.items():
        experiment_text=(cache/"Maize"/(experiment+".MZX")).read_text()
        soil_text=(cache/"Soil"/soil).read_text()
        ids=[s for s in re.findall(r"(?m)^\*([A-Z0-9]{10})\b",soil_text) if s in experiment_text]
        measured=observations(cache/"Maize"/(experiment+".MZA"))
        predicted_soils={}
        for label,method,with_k,capacity in scenarios:
            print(experiment,label,flush=True)
            try:
                # Reuse model predictions across paired retention/K experiments.
                key=(method,with_k,capacity)
                if key not in predicted_soils:
                    predicted_soils[key]=soil_variant(soil_text,ids,method,with_k,capacity)
                modified,predicted=predicted_soils[key]
            except ValueError as exc:
                errors.append(dict(experiment=experiment,scenario=label,error=str(exc)))
                continue
            directory=output/"runs"/(experiment+"_"+label)
            directory.mkdir(parents=True,exist_ok=True)
            for p in (cache/"Maize").glob(experiment+".*"):
                shutil.copy2(p,directory/p.name)
            shutil.copy2(cache/"Weather"/weather,directory/weather)
            (directory/soil).write_text(modified)
            local_profile=profile
            # C: . means the run's current directory on Windows; no installed
            # soil or weather files are changed. Genotype/standard data stay fixed.
            for prefix in ("SLD","WED"):
                local_profile=re.sub(r"(?m)^"+prefix+r" .*",prefix+" "+directory.drive+" .",local_profile)
            (directory/"DSSATPRO.v48").write_text(local_profile)
            identity={p.name:digest(p) for p in directory.iterdir() if p.suffix.upper() in (".MZX",".MZA",".MZT",".WTH",".SOL",".V48")}
            identity["binary"]=digest(Path(executable))
            identity["genotype"]={p.name:digest(p) for p in (installation/"Genotype").glob("MZCER048.*")}
            manifest=directory/"input-hashes.json"
            if manifest.exists() and json.loads(manifest.read_text())!=identity:
                raise ValueError("Existing run inputs changed; choose a fresh output directory")
            if not (directory/"Summary.OUT").exists():
                process=subprocess.run([executable,"A",experiment+".MZX"],cwd=directory,
                    capture_output=True,text=True,timeout=180)
                (directory/"execution.log").write_text(process.stdout+process.stderr)
                if process.returncode or (directory/"ERROR.OUT").exists():
                    raise RuntimeError(f"DSSAT failed; inspect {directory}")
                manifest.write_text(json.dumps(identity,indent=2))
            summary=parse_summary(directory/"Summary.OUT")
            if len(summary)!=len(measured):
                raise ValueError("DSSAT treatment count differs from observations")
            for field in ("HWAM","CWAM"):
                paired=summary[["TRNO",field]].merge(measured[["TRNO",field]],on="TRNO",suffixes=("_sim","_obs"),validate="one_to_one")
                for row in paired.to_dict("records"):
                    comparisons.append(dict(experiment=experiment,group=experiment,scenario=label,
                        treatment=row["TRNO"],field=field,observed=row[field+"_obs"],predicted=row[field+"_sim"]))
            for row in summary[["TRNO","HWAM","CWAM","DRCM","ETCM","SWXM"]].to_dict("records"):
                seasonal.append(dict(experiment=experiment,scenario=label,**row))
            timeseries=parse_timeseries(directory/"SoilWat.OUT")
            measured_path=cache/"Maize"/(experiment+".MZT")
            if measured_path.exists():
                observed=observations(measured_path)
                if "DATE" in observed:
                    observed["date"]=observed.DATE.map(yyddd_to_date)
                    for field in ("SW2D","SW4D","SW6D"):
                        if field in observed and field in timeseries:
                            observed_field=observed[["TRNO","date",field]].dropna(subset=[field,"date"])
                            pairs=timeseries[["treatment","date",field]].merge(observed_field,
                                left_on=["treatment","date"],right_on=["TRNO","date"],suffixes=("_sim","_obs"),validate="one_to_one")
                            for row in pairs.to_dict("records"):
                                comparisons.append(dict(experiment=experiment,group=experiment,scenario=label,
                                    treatment=row["TRNO"],date=str(row["date"]),field=field,
                                    observed=row[field+"_obs"],predicted=row[field+"_sim"]))
            predicted.to_csv(directory/"soil-predictions.csv",index=False)
            cases.append(dict(experiment=experiment,scenario=label,treatments=len(summary),path=str(directory)))
    frame=pd.DataFrame(comparisons)
    frame.to_csv(output/"comparisons.csv",index=False)
    pd.DataFrame(seasonal).to_csv(output/"seasonal-sensitivity.csv",index=False)
    metrics=[dict(scenario=scenario,field=field,**validation_metrics(part))
             for (scenario,field),part in frame.groupby(["scenario","field"])]
    per_environment=[dict(experiment=experiment,scenario=scenario,field=field,**validation_metrics(part))
        for (experiment,scenario,field),part in frame.groupby(["experiment","scenario","field"])]
    report=dict(public_data_commit=DATA_COMMIT,public_input_sha256=hashes,
        binary_sha256=digest(Path(executable)),cases=cases,failures=errors,metrics=metrics,per_environment=per_environment,
        limitations=["Historical public DSSAT experiments; independence from crop/cultivar calibration is unverified",
            "No calibration or model selection; years are evaluated separately, not training/test refits",
            "Retention-only and retention-plus-K comparisons are separate; all other study inputs remain fixed",
            "Capacity +/-10% is an illustrative sensitivity scenario, not a confidence interval",
            "Brazil clay exceeds Saxton development range; euptfv2 Brazil results are geographic extrapolation",
            "Soil-water comparisons match native SWnD codes and dates; measurement depth support needs independent verification",
            "No measured drainage supplied; drainage is sensitivity only",
            "Initial water is held fixed; model-enforced adjustments are recorded in run logs",
            "Only three site-years; aggregate confidence intervals are not broad generalization evidence"])
    (output/"report.json").write_text(json.dumps(report,indent=2,allow_nan=False),encoding="utf-8")
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installation",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    run(args.installation,args.output)
