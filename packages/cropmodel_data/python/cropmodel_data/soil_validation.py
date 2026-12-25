"""Fixed-column soil preflight and offline rebuilding of derived USDA files."""
from __future__ import annotations

import math
from pathlib import Path
import re


def _soil_lines_issue(lines):
    if not lines:
        return "SOIL.SOL is empty or unreadable"
    errors = [s.strip() for s in lines if s.startswith(("*SOIL ERROR", "Source missing", "No Soil ID"))]
    if errors:
        return " | ".join(errors)
    headers = [i for i, s in enumerate(lines) if re.match(r"^@\s+SLB\b", s)]
    if not headers:
        return "SOIL.SOL has no @ SLB layer table"
    file_is_polaris = any("POLARIS" in line.upper() for line in lines[:headers[0]])
    for h in headers:
        fields = list(re.finditer(r"\S+", lines[h]))[1:]
        ends = [f.end() for f in fields]
        starts = [0] + [end + 1 for end in ends[:-1]]
        depths = []
        for row in lines[h + 1:]:
            if row.startswith(("@", "*")):
                break
            if not row.strip() or row.lstrip().startswith("!"):
                continue
            tokens = row.split()
            try:
                depth = float(row[:ends[0]])
                # A whitespace parser misses the historic one-space row shift:
                # intended SLB=200 becomes 20 in DSSAT's six-column field.
                if depth != float(tokens[0]) or depth <= 0 or not depth.is_integer():
                    raise ValueError
                for field, start, end in zip(fields, starts, ends):
                    if field.group() == "SLMH":
                        continue  # horizon names may be text
                    try:
                        value = float(row[start:end])
                    except ValueError:
                        return (f"SOIL.SOL has invalid fixed-width layer fields: {field.group()} "
                                f"at {depth:g} cm is {row[start:end].strip()!r}; regenerate the derived SOL")
                    if not math.isfinite(value):
                        return (f"SOIL.SOL has invalid fixed-width layer fields: {field.group()} "
                                f"at {depth:g} cm is nonfinite; regenerate the derived SOL")
                if any(len(row) > end and not row[end].isspace() for end in ends[:-1]):
                    raise ValueError
            except (ValueError, IndexError):
                return "SOIL.SOL has invalid fixed-width layer fields; regenerate the derived SOL with the corrected writer"
            hydraulic = {f.group(): float(row[start:end]) for f, start, end in zip(fields, starts, ends)
                         if f.group() in ("SLLL", "SDUL", "SSAT")}
            if (set(hydraulic) != {"SLLL", "SDUL", "SSAT"} or
                    not 0 < hydraulic["SLLL"] < hydraulic["SDUL"] < hydraulic["SSAT"] <= 1):
                return "SOIL.SOL has invalid or missing hydraulic limits (require 0 < SLLL < SDUL < SSAT <= 1)"
            depths.append(int(depth))
        if not depths:
            return "SOIL.SOL has no parseable SLB layer depths"
        last_star = h - 1
        while last_star > 0 and not lines[last_star].startswith("*"):
            last_star -= 1
        is_polaris = file_is_polaris or any("POLARIS" in line.upper() for line in lines[last_star:h])
        if is_polaris and depths != [5, 15, 30, 60, 100, 200]:
            return "Incomplete POLARIS profile: expected unique depth bottoms 5,15,30,60,100,200 cm"
        if len(depths) > 19:
            return f"SOIL.SOL has {len(depths)} layers; DSSAT accepts at most 19"
        if any(b <= a for a, b in zip(depths, depths[1:])):
            return "SOIL.SOL layer depths are not strictly increasing: " + ",".join(map(str, depths))
    return None


def soil_file_issue(path):
    """Return None for valid layer columns, otherwise a diagnostic (no mutation).

    Checks fixed columns and required hydraulic limits; optional fields allow -99.
    """
    path = Path(path)
    if not path.is_file():
        return "SOIL.SOL is missing"
    try:
        return _soil_lines_issue(path.read_text(encoding="utf-8").splitlines())
    except (OSError, UnicodeError):
        return "SOIL.SOL is empty or unreadable"


def soil_file_warning(path):
    """Describe a saturation above the pore space of the layer's own density, or None.

    DSSAT runs such a profile, so soil_file_issue accepts it.
    """
    from .input_quality import PORE_SPACE_TOLERANCE, _layers
    from .soil_hydraulics import pore_space
    try:
        layers = [row for _, _, row, _ in _layers(path) if {"SSAT", "SBDM"} <= set(row)]
    except (OSError, ValueError):
        return None  # soil_file_issue reports unreadable files
    excess = [row["SSAT"] - pore_space(row["SBDM"]) for row in layers]
    excess = [value if value > PORE_SPACE_TOLERANCE else 0 for value in excess]
    if not any(excess):
        return None
    row = layers[excess.index(max(excess))]
    return (f"saturation {row['SSAT']:.3f} exceeds the {pore_space(row['SBDM']):.3f} pore space "
            f"of bulk density {row['SBDM']:.2f} at {row['SLB']:g} cm")


def repair_soil_file_format(input_path, output_path):
    """Recover known row shifts, overflowing sentinels, and optional NA tokens.

    Does not change numerical properties. Writes a new file exclusively, after
    full validation; the caller owns backup/publication into a working cache.
    This is not a general whitespace formatter or a physical soil correction.
    """
    lines = Path(input_path).read_text(encoding="utf-8").splitlines()
    active = False
    for i, row in enumerate(lines):
        if row.startswith(("@", "*")):
            active = bool(re.match(r"^@\s+SLB\b", row))
            header = row
            continue
        if not active or not row.strip() or row.lstrip().startswith("!"):
            continue
        if _soil_lines_issue([header, row]) is None:
            continue
        # A six-character missing sentinel exceeded a five-character field.
        candidate = re.sub(r"(?<= )-99\.00(?= |$)", "  -99", row)
        # Historic SoilGrids writers emitted NA/nan instead of DSSAT -99 for
        # optional silt/coarse fragments. Never repair missing required physics.
        fields = list(re.finditer(r"\S+", header))[1:]
        ends = [f.end() for f in fields]
        starts = [0] + [end + 1 for end in ends[:-1]]
        for field, start, end in zip(fields, starts, ends):
            if field.group() in ("SLSI", "SLCF") and candidate[start:end].strip().lower() in (
                    "na", "nan", "inf", "+inf", "-inf"):
                candidate = candidate[:start] + "-99".rjust(end - start) + candidate[end:]
        candidates = [candidate]
        if candidate.startswith(" "):
            candidates.append(candidate[1:])  # historical cat(vector) shift
        valid = [s for s in candidates if _soil_lines_issue([header, s]) is None]
        if len(valid) != 1:
            raise ValueError("Unrecognized or ambiguous soil layout; use original mapping")
        lines[i] = valid[0]
    issue = _soil_lines_issue(lines)
    if issue:
        raise ValueError(issue)
    with Path(output_path).open("x", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return str(output_path)


def rebuild_soil_files_from_mapping(mapping_csv, output_dir, soil_source):
    """Reformat SSURGO/GNATSGO mappings into a NEW directory, without downloads.

    Preserves stored hydraulic/property values; does not rerun pedotransfer
    functions. Refuses an existing destination, including an empty directory.
    Returns a DataFrame with ID and path columns.
    """
    import pandas as pd
    from . import soil_ssurgo, soil_gnatsgo

    source = soil_source.upper()
    if source not in ("SSURGO", "GNATSGO"):
        raise ValueError("soil_source must be SSURGO or GNATSGO")
    destination = Path(output_dir)
    if destination.exists():
        raise ValueError("output_dir must be a new directory; existing caches are never overwritten")
    data = pd.read_csv(mapping_csv, dtype={"ID": str})
    required = {"ID", "latitude", "longitude", "SLLL", "SDUL", "SSAT", "bulk_density", "om_pct", "clay_pct", "silt_pct"}
    if data.empty or not required.issubset(data.columns):
        raise ValueError("soil mapping is empty or lacks required profile columns")
    if data["ID"].isna().any() or not data["ID"].str.fullmatch(r"[A-Za-z0-9_-]{1,10}").all():
        raise ValueError("soil mapping contains invalid IDs")
    if not {"depth_range", "depth_bottom"}.intersection(data.columns):
        raise ValueError("soil mapping lacks layer depths")
    if "depth_bottom" not in data:
        data["depth_bottom"] = pd.to_numeric(data["depth_range"].str.extract(r"-([0-9.]+)cm$", expand=False), errors="raise")
    destination.mkdir(parents=True)
    writer = soil_ssurgo._write_sol if source == "SSURGO" else soil_gnatsgo._write_sol
    records = []
    for soil_id, profile in data.groupby("ID", sort=False):
        writer(profile, str(destination))
        path = destination / f"{soil_id}.SOL"
        issue = soil_file_issue(path)
        if issue:
            raise ValueError(f"{soil_id}: {issue}")
        records.append({"ID": soil_id, "path": str(path)})
    return pd.DataFrame(records, columns=["ID", "path"])


def publish_soil_layers(frame, path):
    """Atomically replace regenerated profiles, preserving every other layer."""
    import os
    import tempfile
    import pandas as pd
    path = Path(path)
    if path.exists():
        old = pd.read_csv(path, dtype={"ID": str})
        old = old[~old.ID.astype(str).isin(frame.ID.astype(str))]
        frame = pd.concat([old, frame], ignore_index=True)
    fd, stage = tempfile.mkstemp(prefix=".soil-map-", dir=path.resolve().parent)
    os.close(fd)
    try:
        frame.to_csv(stage, index=False)
        os.replace(stage, path)
    finally:
        if os.path.exists(stage): os.unlink(stage)
