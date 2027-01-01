"""General DSSAT cloud/Colab payload builder and multi-VM shard coordinator.

Packages sequence (Q), seasonal experiment (B), or RunSpec task/calibration
workloads into deterministic, SHA-256 fingerprinted archives and coordinates
sharded execution across bounded Google Cloud Spot VMs.
"""
from __future__ import annotations

import csv
import dataclasses
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import tarfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Iterable, Sequence

try:
    from .cloud_io import atomic_json, sha256_file
except ImportError:
    from cloud_io import atomic_json, sha256_file
try:
    from .artifact_contract import validate_completion
except ImportError:
    from artifact_contract import validate_completion
try:
    from .dssat_worker import CLOUD_SCHEMA, validate_spatial
except ImportError:
    from dssat_worker import CLOUD_SCHEMA, validate_spatial


def parse_treatments(value: str | Iterable[int]) -> list[int]:
    """Normalize a comma-separated string or iterable of positive treatment IDs."""
    if isinstance(value, str):
        parts = [p.strip() for p in value.split(",")]
        if not parts or any(not re.fullmatch(r"[1-9]\d*", p) for p in parts):
            raise ValueError("Treatments must be a comma-separated list of positive integers")
        values = [int(p) for p in parts]
    else:
        values = [int(v) for v in value]
        if not values or any(v < 1 for v in values):
            raise ValueError("Treatments must be positive integers")
    if len(values) != len(set(values)):
        raise ValueError("Duplicate treatment IDs")
    return sorted(values)


def source_revision(path: Path, allow_unversioned: bool = True) -> dict[str, Any]:
    """Record git revision and dirty state for *path*."""
    git = shutil.which("git")
    if not git:
        for candidate in [
            Path(os.environ.get("LOCALAPPDATA", "")) / "GitHubDesktop" / "app-3.6.7" / "resources" / "app" / "git" / "cmd" / "git.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "GitHubDesktop" / "app-3.6.7" / "resources" / "app" / "git" / "mingw64" / "bin" / "git.exe",
            Path(os.environ.get("ProgramFiles", "")) / "Git" / "cmd" / "git.exe",
        ]:
            if candidate.is_file():
                git = str(candidate)
                break
    if not git:
        if allow_unversioned:
            return {"commit": "unversioned", "dirty": False}
        raise RuntimeError("Git is required to record cloud source revisions")
    try:
        commit = subprocess.run(
            [git, "-C", str(path), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        status = subprocess.run(
            [git, "-C", str(path), "status", "--porcelain"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        return {"commit": commit, "dirty": bool(status)}
    except subprocess.CalledProcessError:
        if allow_unversioned:
            return {"commit": "unversioned", "dirty": False}
        raise


def tree_files(root: Path, prefix: str):
    """Yield (archive_posix_path, source_path) for a source directory."""
    root = Path(root)
    for current, directories, files in os.walk(root):
        directories[:] = sorted(
            d for d in directories
            if d not in {".git", ".github", ".vscode", "__pycache__", ".pytest_cache", "validation"}
            and not d.startswith(("build", "cmake-build", "."))
        )
        for name in sorted(files):
            if name.startswith(".") or Path(name).suffix.lower() in {".o", ".mod", ".exe", ".out", ".log", ".pyc"}:
                continue
            file = Path(current) / name
            if file.is_symlink():
                raise ValueError(f"Source symlink requires explicit resolution: {file}")
            yield (Path(prefix) / file.relative_to(root)).as_posix(), file


def rust_source_files(root: Path | str) -> dict[str, Path]:
    """Archive paths of the Rust version of DSSAT: what building `dssat-csm` needs, and the build script."""
    root = Path(root)
    names = ("Cargo.toml", "Cargo.lock", "crates", "third_party")
    missing = [name for name in names if not (root / name).exists()]
    if missing:
        raise FileNotFoundError(f"Not the source of the Rust version of DSSAT: {root} has no {', '.join(missing)}")
    files = {"build_rust.sh": Path(__file__).resolve().parent / "build_rust.sh"}
    for name in names:
        if (root / name).is_dir():
            files.update(tree_files(root / name, f"rust_source/{name}"))
        else:
            files[f"rust_source/{name}"] = root / name
    return files


def _digest_item(item: Path | bytes) -> str:
    if isinstance(item, bytes):
        return hashlib.sha256(item).hexdigest()
    return sha256_file(item)


def load_spatial_metadata(
    spatial_input: Path | str | dict[str, dict[str, Any]],
    point_ids: Sequence[str] | None = None,
    require_cropland: bool = False,
) -> dict[str, dict[str, Any]]:
    """Load and validate spatial point metadata from a dict, JSON, CSV, or shapefile."""
    if isinstance(spatial_input, dict):
        spatial = {str(k): dict(v) for k, v in spatial_input.items()}
    else:
        path = Path(spatial_input)
        if not path.exists():
            raise FileNotFoundError(f"Spatial metadata file not found: {path}")
        suffix = path.suffix.lower()
        if suffix == ".json":
            spatial = json.loads(path.read_text(encoding="utf-8"))
        elif suffix == ".csv":
            spatial = {}
            with path.open(newline="", encoding="utf-8") as stream:
                for row in csv.DictReader(stream):
                    pid = str(row.get("point_id") or row.get("ID") or "").strip()
                    if not pid:
                        continue
                    if pid.isdigit() and len(pid) < 8:
                        pid = f"{int(pid):08d}"
                    entry: dict[str, Any] = {
                        "latitude": float(row.get("latitude") or row.get("LAT")),
                        "longitude": float(row.get("longitude") or row.get("LONG")),
                    }
                    for k, alt in (
                        ("cropland_ha", "crop_ha"),
                        ("gridcell_area_ha", "cell_ha"),
                        ("crop_frac", "crop_frac"),
                        ("crop_pct", "crop_pct"),
                    ):
                        val = row.get(k) if row.get(k) not in (None, "") else row.get(alt)
                        if val not in (None, ""):
                            entry[k] = float(val)
                    spatial[pid] = entry
        else:
            import geopandas as gpd
            gdf = gpd.read_file(path)
            if gdf.crs is not None:
                gdf = gdf.to_crs("EPSG:4326")
            spatial = {}
            for idx, row in gdf.iterrows():
                raw_id = str(row.get("point_id") or row.get("ID") or f"{idx + 1:08d}").strip()
                pid = f"{int(raw_id):08d}" if raw_id.isdigit() and len(raw_id) <= 8 else raw_id
                lat = row.get("latitude") if row.get("latitude") is not None else row.get("LAT", row.geometry.y)
                lon = row.get("longitude") if row.get("longitude") is not None else row.get("LONG", row.geometry.x)
                entry = {"latitude": float(lat), "longitude": float(lon)}
                for k, alt in (
                    ("cropland_ha", "crop_ha"),
                    ("gridcell_area_ha", "cell_ha"),
                    ("crop_frac", "crop_frac"),
                    ("crop_pct", "crop_pct"),
                ):
                    val = row.get(k) if row.get(k) is not None else row.get(alt)
                    if val is not None and not (isinstance(val, float) and math.isnan(val)):
                        entry[k] = float(val)
                spatial[pid] = entry
    if point_ids is not None:
        validate_spatial(spatial, point_ids, require_cropland=require_cropland)
    return spatial


def slice_soil_bytes(soil_path: Path, selected_point_ids: set[str] | None = None) -> tuple[bytes, set[str]]:
    """Read soil profiles from a file or directory, optionally filtering to *selected_point_ids*.

    Preserves exact fixed-width bytes for every retained profile.
    """
    soil_path = Path(soil_path)
    if soil_path.is_dir():
        files = sorted(soil_path.glob("*.SOL"))
        if selected_point_ids is not None:
            files = [p for p in files if p.stem in selected_point_ids]
        content = (
            b"*SOILS: Combined Gridded Soil Profiles\n\n"
            + b"\n\n".join(p.read_bytes().strip(b"\r\n") for p in files)
            + b"\n\n"
        )
    else:
        raw = soil_path.read_bytes()
        if selected_point_ids is None:
            content = raw
        else:
            lines = raw.splitlines(keepends=True)
            header_lines: list[bytes] = []
            blocks: list[bytes] = []
            current_id: str | None = None
            current_lines: list[bytes] = []
            for line in lines:
                m = re.match(rb"^\*(\d{8})(?:\s|$)", line)
                if m:
                    if current_id is not None and current_id in selected_point_ids:
                        blocks.append(b"".join(current_lines))
                    current_id = m.group(1).decode("ascii")
                    current_lines = [line]
                elif current_id is None:
                    header_lines.append(line)
                else:
                    current_lines.append(line)
            if current_id is not None and current_id in selected_point_ids:
                blocks.append(b"".join(current_lines))
            header = b"".join(header_lines) if header_lines else b"*SOILS: Combined Gridded Soil Profiles\n\n"
            content = header + b"".join(blocks)
            if not content.endswith(b"\n"):
                content += b"\n"

    soil_ids = {
        line.split()[0][1:]
        for line in content.decode("utf-8", errors="replace").splitlines()
        if re.match(r"^\*\d{8}(?:\s|$)", line)
    }
    return content, soil_ids


def build_payload(
    *,
    weather_dir: Path | str,
    soil_path: Path | str,
    template_path: Path | str,
    source_dir: Path | str,
    spatial_meta: Path | str | dict[str, dict[str, Any]],
    treatments: str | Iterable[int] = (1,),
    run_mode: str | None = None,
    sequence_start: int = 1,
    sequence_end: int | None = None,
    expected_rows_per_treatment: int = 1,
    save_raw_summaries: bool = False,
    require_cropland: bool = False,
    require_placeholders: bool = True,
    weather_source: str = "UNKNOWN",
    soil_source: str = "UNKNOWN",
    resolution_km: int | float = 0,
    output_name: str = "cloud_results.csv",
    point_ids: Sequence[str] | None = None,
    genotype_dir: Path | str | None = None,
    required_genotypes: Sequence[str] = (),
    slice_inputs: bool = True,
    allow_unversioned: bool = True,
    verify_binary_sha256: bool = True,
    verify_fingerprint: bool = True,
    prior_fingerprints: Sequence[str] = (),
    study_fingerprint: str | None = None,
    resource_requirements: dict | None = None,
    rust_source_dir: Path | str | None = None,
) -> tuple[dict[str, Path | bytes], dict[str, Any], dict[str, Any]]:
    """Construct a general DSSAT cloud/Colab payload mapping, manifest, and metadata.

    With `rust_source_dir` the worker also builds the Rust version (`dssat-csm`) and
    runs that, with the data files that the DSSAT source in `source_dir` installs.
    """
    cloud_dir = Path(__file__).resolve().parent
    cropmodel_root = cloud_dir.parents[1]
    runtime_pkg = cropmodel_root / "packages" / "cropmodel_runtime" / "python" / "cropmodel_runtime"
    if not runtime_pkg.is_dir():
        import importlib.util
        runtime_pkg = Path(importlib.util.find_spec('cropmodel_runtime').origin).parent

    source_dir = Path(source_dir)
    if not (source_dir / "CMakeLists.txt").is_file():
        raise FileNotFoundError("Explicit DSSAT source with CMakeLists.txt is required; upstream fallback is disabled")

    weather_dir = Path(weather_dir)
    soil_path = Path(soil_path)
    template_path = Path(template_path)
    if template_path.is_dir():
        template_dir_candidate = template_path
        candidates = sorted(
            p for p in template_dir_candidate.iterdir()
            if p.is_file() and len(p.suffix) == 4 and p.suffix.upper().endswith("X")
        )
        if len(candidates) != 1:
            raise ValueError(f"Specify an explicit FileX template file; found {[c.name for c in candidates]}")
        template_file = candidates[0]
        parent_candidate = template_dir_candidate
    else:
        template_file = template_path
        parent_candidate = template_file.parent

    if genotype_dir:
        templates_dir = Path(genotype_dir)
    elif parent_candidate.is_dir() and any(p.suffix.upper() in {".CUL", ".ECO", ".SPE"} for p in parent_candidate.iterdir()):
        templates_dir = parent_candidate
    elif (runtime_pkg / "templates").is_dir():
        templates_dir = runtime_pkg / "templates"
    else:
        templates_dir = parent_candidate

    if not template_file.is_file():
        raise FileNotFoundError(f"Template FileX not found: {template_file}")

    if not verify_binary_sha256 or not verify_fingerprint or prior_fingerprints:
        raise ValueError('Cloud payloads require strict input and executable provenance; rebuild obsolete checkpoints')
    trt_list = parse_treatments(treatments)
    inferred_mode = "sequence" if template_file.suffix.upper() == ".SQX" else "experiment"
    effective_mode = (run_mode or inferred_mode).lower()
    if effective_mode not in {"sequence", "experiment"}:
        raise ValueError("run_mode must be 'sequence' or 'experiment'")

    template_text = template_file.read_text(encoding="utf-8")
    if effective_mode == "sequence":
        if "*TREATMENTS" in template_text:
            treatment_section = template_text.split("*TREATMENTS", 1)[1].split("\n*", 1)[0]
            if sequence_end is None:
                all_phases = [
                    int(m[1])
                    for m in re.findall(r"^\s*(\d+)\s+(\d+)\s+\d+\s+\d+\s", treatment_section, re.M)
                    if int(m[0]) in trt_list
                ]
                sequence_end = max(all_phases) if all_phases else 6
            expected_phases = set(range(int(sequence_start), int(sequence_end) + 1))
            for trt in trt_list:
                phases = {
                    int(m[1])
                    for m in re.findall(r"^\s*(\d+)\s+(\d+)\s+\d+\s+\d+\s", treatment_section, re.M)
                    if int(m[0]) == trt
                }
                if phases != expected_phases:
                    raise ValueError(
                        f"Treatment {trt} does not have the required sequence phases {sorted(expected_phases)}"
                    )
        else:
            sequence_end = int(sequence_end or 6)
        num_phases = int(sequence_end) - int(sequence_start) + 1
        if expected_rows_per_treatment <= 0 or expected_rows_per_treatment % num_phases:
            raise ValueError(f"Expected rows per treatment must be a positive multiple of {num_phases}")
    else:
        sequence_start = 1
        sequence_end = 1
        if expected_rows_per_treatment <= 0:
            raise ValueError("Expected rows per treatment must be a positive integer")

    all_weather_files = sorted(weather_dir.glob("*.WTH"))
    if not all_weather_files or not soil_path.exists():
        raise FileNotFoundError(f"Required weather/soil inputs missing: {weather_dir}, {soil_path}")
    weather_map = {p.stem: p for p in all_weather_files}
    if any(not re.fullmatch(r"\d{8}", pid) for pid in weather_map):
        raise ValueError("Point IDs must have exactly eight digits")

    requested_set = set(point_ids) if point_ids is not None else None
    soil_content, soil_ids = slice_soil_bytes(soil_path, requested_set if slice_inputs else None)
    available_points = sorted(soil_ids & set(weather_map))
    if requested_set is not None:
        missing_req = sorted(requested_set - set(available_points))
        if missing_req:
            raise ValueError(f"Requested shard point IDs missing from weather/soil intersection: {missing_req[:5]}")
        selected_points = sorted(requested_set)
    else:
        selected_points = available_points

    if not selected_points:
        raise ValueError("No matching weather and soil points")

    spatial = load_spatial_metadata(spatial_meta, selected_points, require_cropland=require_cropland)
    if slice_inputs and requested_set is not None:
        spatial_subset = {pid: spatial[pid] for pid in selected_points if pid in spatial}
    else:
        spatial_subset = spatial
    spatial_bytes = json.dumps(spatial_subset, sort_keys=True, indent=2).encode("utf-8")

    selected_weather_files = [
        weather_map[pid] for pid in (selected_points if slice_inputs else sorted(weather_map))
    ]

    try:
        from .input_acceptance import accept_inputs
    except ImportError:
        from input_acceptance import accept_inputs
    quality = accept_inputs(selected_weather_files + (sorted(soil_path.glob('*.SOL')) if soil_path.is_dir() else [soil_path]))

    mapping: dict[str, Path | bytes] = dict(tree_files(source_dir, "dssat_source"))
    if rust_source_dir:
        mapping.update(rust_source_files(rust_source_dir))
    mapping.update(tree_files(runtime_pkg, "shared_runtime"))
    mapping.update({f"weather/{p.name}": p for p in selected_weather_files})
    mapping["SOIL.SOL"] = soil_content if (soil_path.is_dir() or (slice_inputs and requested_set is not None)) else soil_path
    mapping[template_file.name] = template_file
    mapping["spatial_meta.json"] = spatial_bytes

    for name in ("dssat_worker.py", "cloud_io.py", "artifact_contract.py"):
        mapping[name] = cloud_dir / name
    for name in (
        "worker_startup.sh", "worker_shutdown.sh",
        "oci_worker_startup.sh", "oci_worker_shutdown.sh", "oci_provider.py",
        "job_controller.py", "cloud_runner.py", "payload_builder.py",
        "artifact_contract.py", "resource_admission.py", "input_acceptance.py",
    ):
        if (cloud_dir / name).is_file():
            mapping[f"orchestration/{name}"] = cloud_dir / name

    if templates_dir.is_dir():
        for file in sorted(templates_dir.iterdir()):
            if file.is_file() and file.suffix.upper() in {".CUL", ".ECO", ".SPE", ".SDA", ".WDA", ".CDE"}:
                mapping[file.name] = file
    for req in required_genotypes:
        if req not in mapping:
            raise FileNotFoundError(f"Required genotype missing: {req}")

    excluded_points = sorted(set(spatial_subset) - set(selected_points))
    meta = {
        "resource_requirements": resource_requirements,
        "study_fingerprint": study_fingerprint,
        "weather_source": weather_source,
        "soil_source": soil_source,
        "resolution_km": resolution_km,
        "run_mode": effective_mode,
        "template_name": template_file.name,
        "sequence_start": int(sequence_start),
        "sequence_end": int(sequence_end),
        "treatments": trt_list,
        "save_raw_summaries": bool(save_raw_summaries),
        "require_cropland": bool(require_cropland),
        "require_placeholders": bool(require_placeholders),
        "expected_rows_per_treatment": int(expected_rows_per_treatment),
        "expected_point_ids": selected_points,
        "excluded_point_ids": excluded_points,
        "cloud_schema": CLOUD_SCHEMA,
        "output_name": output_name,
        "verify_binary_sha256": bool(verify_binary_sha256),
        "verify_fingerprint": bool(verify_fingerprint),
        "prior_fingerprints": list(prior_fingerprints),
    }
    for report in quality['files']:
        if sha256_file(report['path']) != report['sha256']:
            raise ValueError('Input changed after physical acceptance')
    manifest = {
        "input_quality": quality,
        "files": {name: _digest_item(item) for name, item in sorted(mapping.items())},
        "sources": {
            "dssat": source_revision(source_dir, allow_unversioned=allow_unversioned),
            "cropmodel": source_revision(cropmodel_root, allow_unversioned=allow_unversioned),
            "template": source_revision(templates_dir, allow_unversioned=allow_unversioned),
            **({"dssat_rust": source_revision(Path(rust_source_dir), allow_unversioned=allow_unversioned)}
               if rust_source_dir else {}),
        },
        "scenario": meta,
    }
    fingerprint = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode("utf-8")).hexdigest()
    return mapping, manifest, {**meta, "payload_fingerprint": fingerprint}


def build_tasks_payload(
    *,
    tasks: Sequence[Any] | dict[str, dict[str, Any]],
    source_dir: Path | str,
    template_dirs: dict[str, Path | str] | None = None,
    output_name: str = "cloud_tasks_results.csv",
    allow_unversioned: bool = True,
    verify_binary_sha256: bool = True,
    verify_fingerprint: bool = True,
    prior_fingerprints: Sequence[str] = (),
    rust_source_dir: Path | str | None = None,
) -> tuple[dict[str, Path | bytes], dict[str, Any], dict[str, Any]]:
    """Build a payload for executing generic RunSpec tasks (e.g. calibration draws)."""
    cloud_dir = Path(__file__).resolve().parent
    cropmodel_root = cloud_dir.parents[1]
    runtime_pkg = cropmodel_root / "packages" / "cropmodel_runtime" / "python" / "cropmodel_runtime"
    if not runtime_pkg.is_dir():
        import importlib.util
        runtime_pkg = Path(importlib.util.find_spec('cropmodel_runtime').origin).parent
    source_dir = Path(source_dir)
    if not (source_dir / "CMakeLists.txt").is_file():
        raise FileNotFoundError("Explicit DSSAT source with CMakeLists.txt is required")

    if not verify_binary_sha256 or not verify_fingerprint or prior_fingerprints:
        raise ValueError('Cloud task provenance checks cannot be disabled')
    tasks_dict: dict[str, dict[str, Any]] = {}
    if isinstance(tasks, dict):
        for tid, spec in tasks.items():
            tasks_dict[str(tid)] = dataclasses.asdict(spec) if dataclasses.is_dataclass(spec) else dict(spec)
    else:
        for spec in tasks:
            d = dataclasses.asdict(spec) if dataclasses.is_dataclass(spec) else dict(spec)
            tid = str(d["task_id"])
            tasks_dict[tid] = d

    if not tasks_dict:
        raise ValueError("At least one task is required")

    mapping: dict[str, Path | bytes] = dict(tree_files(source_dir, "dssat_source"))
    if rust_source_dir:
        mapping.update(rust_source_files(rust_source_dir))
    mapping.update(tree_files(runtime_pkg, "shared_runtime"))
    mapping.update(tree_files(runtime_pkg, "cropmodel_runtime"))
    for name in ("dssat_worker.py", "cloud_io.py", "artifact_contract.py"):
        mapping[name] = cloud_dir / name

    if template_dirs:
        for archive_prefix, local_dir in sorted(template_dirs.items()):
            mapping.update(tree_files(Path(local_dir), archive_prefix))

    physical=[path for name,path in mapping.items() if isinstance(path,Path) and path.suffix.upper() in ('.WTH','.SOL')
              and not name.startswith(('dssat_source/','rust_source/','shared_runtime/','cropmodel_runtime/'))]
    try:
        from .input_acceptance import accept_inputs
    except ImportError:
        from input_acceptance import accept_inputs
    quality=accept_inputs(physical) if physical else None
    tasks_bytes = json.dumps(tasks_dict, sort_keys=True, indent=2).encode("utf-8")
    mapping["tasks.json"] = tasks_bytes
    task_ids = sorted(tasks_dict)
    meta = {
        "run_mode": "tasks",
        "treatments": [1],
        "expected_rows_per_treatment": 1,
        "expected_point_ids": task_ids,
        "excluded_point_ids": [],
        "save_raw_summaries": False,
        "require_cropland": False,
        "cloud_schema": CLOUD_SCHEMA,
        "output_name": output_name,
        "verify_binary_sha256": bool(verify_binary_sha256),
        "verify_fingerprint": bool(verify_fingerprint),
        "prior_fingerprints": list(prior_fingerprints),
    }
    manifest = {
        "files": {name: _digest_item(item) for name, item in sorted(mapping.items())},
        "sources": {
            "dssat": source_revision(source_dir, allow_unversioned=allow_unversioned),
            "cropmodel": source_revision(cropmodel_root, allow_unversioned=allow_unversioned),
            **({"dssat_rust": source_revision(Path(rust_source_dir), allow_unversioned=allow_unversioned)}
               if rust_source_dir else {}),
        },
        "scenario": meta,
    }
    if quality is not None: manifest['input_quality']=quality
    fingerprint = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode("utf-8")).hexdigest()
    return mapping, manifest, {**meta, "payload_fingerprint": fingerprint}


def write_payload(path: Path | str, mapping: dict[str, Path | bytes], manifest: dict[str, Any], meta: dict[str, Any]) -> Path:
    """Write a deterministic, checksum-verified tar.gz payload atomically."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with tarfile.open(temp, "w:gz", compresslevel=1, format=tarfile.GNU_FORMAT) as archive:
        for name, source in sorted(mapping.items()):
            digest = _digest_item(source)
            if digest != manifest["files"][name]:
                raise ValueError(f"Input changed during packaging: {source}")
            if isinstance(source, bytes):
                info = tarfile.TarInfo(name)
                info.size = len(source)
                info.mode = 0o644
                archive.addfile(info, io.BytesIO(source))
            else:
                archive.add(source, arcname=name, recursive=False)
        for name, data in (("payload_manifest.json", manifest), ("scenario_meta.json", meta)):
            content = json.dumps(data, sort_keys=True).encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(content))
    os.replace(temp, path)
    return path


def partition_points(point_ids: Sequence[str], num_shards: int) -> list[list[str]]:
    """Split *point_ids* into up to *num_shards* balanced, non-empty, sorted shards."""
    if num_shards < 1:
        raise ValueError("num_shards must be at least 1")
    ordered = sorted(set(point_ids))
    if not ordered:
        raise ValueError("point_ids must not be empty")
    effective_shards = min(num_shards, len(ordered))
    base, extra = divmod(len(ordered), effective_shards)
    shards: list[list[str]] = []
    cursor = 0
    for idx in range(effective_shards):
        count = base + (1 if idx < extra else 0)
        shards.append(ordered[cursor:cursor + count])
        cursor += count
    return shards


def build_sharded_payloads(
    output_dir: Path | str,
    num_shards: int,
    **build_kwargs: Any,
) -> list[dict[str, Any]]:
    """Partition a study's point set across *num_shards* self-contained payload archives."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    # First discover the full point intersection without writing an archive
    _, _, full_meta = build_payload(slice_inputs=False, **build_kwargs)
    all_points = full_meta["expected_point_ids"]
    shards = partition_points(all_points, num_shards)
    base_output_name = Path(build_kwargs.get("output_name", "cloud_results.csv")).stem
    shard_records: list[dict[str, Any]] = []
    for idx, shard_points in enumerate(shards, 1):
        shard_name = f"shard_{idx:03d}_of_{len(shards):03d}"
        shard_csv = f"{base_output_name}_{shard_name}.csv"
        sub_kwargs = {**build_kwargs, "point_ids": shard_points, "output_name": shard_csv, "slice_inputs": True, "study_fingerprint": full_meta["payload_fingerprint"]}
        mapping, manifest, meta = build_payload(**sub_kwargs)
        payload_path = output_dir / f"{shard_name}_payload.tar.gz"
        write_payload(payload_path, mapping, manifest, meta)
        shard_records.append({
            "shard_index": idx,
            "shard_name": shard_name,
            "payload_path": str(payload_path),
            "payload_sha256": sha256_file(payload_path),
            "payload_fingerprint": meta["payload_fingerprint"],
            "point_ids": shard_points,
            "output_name": shard_csv,
        })
    atomic_json(output_dir / "shard_plan.json", {
        "total_points": len(all_points),
        "num_shards": len(shard_records),
        "expected_point_ids": all_points,
        "shards": shard_records,
    })
    return shard_records


def merge_shard_results(
    shard_dirs: Sequence[Path | str],
    output_csv: Path | str,
    completion_path: Path | str | None = None,
    expected_point_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Verify and merge completed shard directories into a single CSV and completion report."""
    output_csv = Path(output_csv)
    output_csv.parent.mkdir(parents=True, exist_ok=True)
    completion_path = Path(completion_path) if completion_path else output_csv.parent / "completion.json"

    point_spans: dict[str, list[tuple[Path, int, int]]] = {}
    point_owner: dict[str, int] = {}
    multi_shard_keys: dict[str, set[tuple[int, int]]] = {}
    successful_points: set[str] = set()
    expected_union: set[str] = set(expected_point_ids) if expected_point_ids is not None else set()
    failures: list[Any] = []
    treatments: list[int] | None = None
    expected_rows: int | None = None
    run_mode = "sequence"
    header_fields: list[str] | None = None
    header_bytes: bytes | None = None

    common_contract = None
    shard_fingerprints = []
    for shard_idx, sdir in enumerate(shard_dirs):
        sdir = Path(sdir)
        comp_file = sdir / "completion.json"
        if not comp_file.is_file():
            raise FileNotFoundError(f"Missing shard completion.json in {sdir}")
        comp = validate_completion(sdir)
        contract = (comp.get('study_fingerprint'),comp.get('run_mode'),tuple(comp.get('treatments',[])),
                    comp.get('expected_rows_per_treatment'),comp.get('sequence_start',1),comp.get('sequence_end',1))
        if not contract[0]: raise ValueError('Missing shared study fingerprint; regenerate shard plan')
        if common_contract is not None and contract != common_contract:
            raise ValueError('Incompatible shard scientific contracts')
        common_contract = contract
        shard_fingerprints.append(comp['fingerprint'])
        if int(comp.get("cloud_schema", 0)) != CLOUD_SCHEMA:
            raise ValueError(f"Invalid shard schema in {sdir}")
        shard_csv = sdir / comp["output_name"]
        if not shard_csv.is_file() or sha256_file(shard_csv) != comp.get("output_sha256"):
            raise ValueError(f"Shard output checksum mismatch in {sdir}")
        shard_points = set(comp.get('expected_point_ids',[]))
        if expected_point_ids is not None and not shard_points <= set(expected_point_ids):
            raise ValueError('Shard contains points outside the declared study')
        if successful_points & shard_points: raise ValueError('Duplicate row key across shards: overlapping point domains')
        expected_union.update(shard_points)
        failures.extend(comp.get("failures", []))
        treatments = comp.get("treatments", treatments)
        expected_rows = comp.get("expected_rows_per_treatment", expected_rows)
        run_mode = comp.get("run_mode", run_mode)

        shard_seen_keys: set[tuple[str, int, int]] = set()
        current_point = None
        with shard_csv.open("rb") as stream:
            raw_hdr = stream.readline()
            if not raw_hdr:
                if comp.get("successful_point_ids"):
                    raise ValueError(f"Empty shard CSV with successful points: {shard_csv}")
                continue
            cols = next(csv.reader([raw_hdr.decode("utf-8-sig")]))
            if header_fields is None:
                header_fields = cols
                header_bytes = raw_hdr.replace(b"\r\n", b"\n")
                if not header_bytes.endswith(b"\n"):
                    header_bytes += b"\n"
            elif cols != header_fields:
                raise ValueError(f"Mismatched CSV header columns across shards in {shard_csv}")

            col_idx = {name: i for i, name in enumerate(cols)}
            idx_pid = col_idx["point_id"]
            idx_status = col_idx.get("status")
            idx_schema = col_idx.get("cloud_schema")
            idx_trt = col_idx.get("treatment")
            idx_run = col_idx.get("run_number")

            while True:
                start_off = stream.tell()
                raw_line = stream.readline()
                if not raw_line:
                    break
                if not raw_line.strip():
                    continue
                end_off = stream.tell()
                vals = next(csv.reader([raw_line.decode("utf-8")]))
                status_val = vals[idx_status] if idx_status is not None else ""
                schema_val = int(vals[idx_schema]) if idx_schema is not None and vals[idx_schema] else 0
                if status_val != "SUCCESS" or schema_val != CLOUD_SCHEMA:
                    raise ValueError(f"Invalid row status/schema in {shard_csv}")
                pid = vals[idx_pid]
                trt = int(float(vals[idx_trt])) if idx_trt is not None and vals[idx_trt] else 1
                run_no = int(float(vals[idx_run])) if idx_run is not None and vals[idx_run] else 1
                if pid != current_point:
                    shard_seen_keys.clear()
                    current_point = pid
                key = (pid, trt, run_no)
                if key in shard_seen_keys:
                    raise ValueError(f"Duplicate row key across shards: {key}")
                shard_seen_keys.add(key)

                prev_owner = point_owner.get(pid)
                if prev_owner is None:
                    point_owner[pid] = shard_idx
                elif prev_owner != shard_idx:
                    # Point spans multiple shards: populate cross-shard key set lazily if needed
                    if pid not in multi_shard_keys:
                        existing: set[tuple[int, int]] = set()
                        for prev_path, s_b, e_b in point_spans.get(pid, []):
                            with prev_path.open("rb") as pstream:
                                pstream.seek(s_b)
                                block = pstream.read(e_b - s_b).decode("utf-8")
                            for pvals in csv.reader(block.splitlines()):
                                ptrt = int(float(pvals[idx_trt])) if idx_trt is not None and pvals[idx_trt] else 1
                                prun = int(float(pvals[idx_run])) if idx_run is not None and pvals[idx_run] else 1
                                existing.add((ptrt, prun))
                        multi_shard_keys[pid] = existing
                    if (trt, run_no) in multi_shard_keys[pid]:
                        raise ValueError(f"Duplicate row key across shards: {key}")
                    multi_shard_keys[pid].add((trt, run_no))

                spans = point_spans.setdefault(pid, [])
                if spans and spans[-1][0] == shard_csv and spans[-1][2] == start_off:
                    spans[-1] = (shard_csv, spans[-1][1], end_off)
                else:
                    spans.append((shard_csv, start_off, end_off))

        successful_points.update(comp.get("successful_point_ids", []))

    ordered_expected = sorted(expected_union)
    ordered_successful = sorted(successful_points)
    temp_csv = output_csv.with_name(output_csv.name + ".tmp")
    with temp_csv.open("wb") as out_stream:
        if ordered_successful and header_bytes is not None:
            out_stream.write(header_bytes)
        open_path: Path | None = None
        in_stream = None
        try:
            for pid in ordered_successful:
                spans = point_spans.get(pid, [])
                if not spans:
                    raise ValueError(f"Point {pid} marked successful but has no output rows")
                for src_path, start_off, end_off in spans:
                    if open_path != src_path:
                        if in_stream is not None:
                            in_stream.close()
                        in_stream = src_path.open("rb")
                        open_path = src_path
                    in_stream.seek(start_off)
                    remaining = end_off - start_off
                    last_byte = b"\n"
                    while remaining > 0:
                        chunk = in_stream.read(min(1024 * 1024, remaining))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                        chunk = chunk.replace(b"\r\n", b"\n")
                        last_byte = chunk[-1:]
                        out_stream.write(chunk)
                    if last_byte != b"\n":
                        out_stream.write(b"\n")
        finally:
            if in_stream is not None:
                in_stream.close()
    os.replace(temp_csv, output_csv)

    complete = (ordered_successful == ordered_expected) and bool(ordered_expected)
    merged_report = {
        "status": "SUCCESS" if complete else "INCOMPLETE",
        "cloud_schema": CLOUD_SCHEMA,
        "run_mode": run_mode,
        "treatments": treatments or [],
        "expected_rows_per_treatment": expected_rows,
        "total_points": len(ordered_expected),
        "successful_points": len(ordered_successful),
        "expected_point_ids": ordered_expected,
        "successful_point_ids": ordered_successful,
        "missing_point_ids": sorted(set(ordered_expected) - set(ordered_successful)),
        "output_sha256": sha256_file(output_csv),
        "output_name": output_csv.name,
        "num_shards": len(shard_dirs),
        "fingerprint": common_contract[0] if common_contract else None,
        "study_fingerprint": common_contract[0] if common_contract else None,
        "shard_fingerprints": shard_fingerprints,
        "sequence_start": common_contract[4] if common_contract else 1,
        "sequence_end": common_contract[5] if common_contract else 1,
        "failures": failures,
    }
    atomic_json(completion_path, merged_report)
    return merged_report


def submit_sharded_job(
    *,
    output_dir: Path | str,
    num_shards: int,
    max_concurrent_vms: int = 1,
    machine_type: str | None = None,
    project_id: str | None = None,
    region: str | None = None,
    zone: str | None = None,
    timeout_seconds: int = 7200,
    spot_retries: int = 2,
    checkpoint_interval: int = 120,
    collection_timeout_seconds: int = 600,
    weather_on_disk: bool = False,
    results_on_disk: bool = False,
    boot_disk_gb: int | None = None,
    store_results_in_cloud: bool = False,
    bucket_name: str | None = None,
    orchestrate_in_cloud: bool = False,
    orchestrator_machine_type: str | None = None,
    orchestrator_zone: str | None = None,
    orchestrator_spot: bool = False,
    orchestrator_boot_disk_gb: int | None = None,
    wait_for_orchestrator: bool = False,
    wait_for_instances_pattern: str | None = None,
    max_cpus: int | None = None,
    max_workers: int | None = None,
    provider: str = "gcp",
    compartment_id: str | None = None,
    tenancy_id: str | None = None,
    subnet_id: str | None = None,
    image_id: str | None = None,
    ocpus: int | None = None,
    memory_gb: int | None = None,
    ssh_key_file: Path | str | None = None,
    oci_config: Path | str | None = None,
    oci_profile: str | None = None,
    preemptible: bool = True,
    **build_kwargs: Any,
) -> dict[str, Any]:
    """Build sharded payloads, run them across bounded Spot/preemptible VMs, and merge outputs."""
    try:
        from .oci_provider import (
            OCI_DEFAULT_ORCHESTRATOR_MACHINE,
            OCI_DEFAULT_SHARDED_MACHINE,
            OCI_MIN_BOOT_DISK_GB,
            normalize_provider,
        )
    except ImportError:
        from oci_provider import (
            OCI_DEFAULT_ORCHESTRATOR_MACHINE,
            OCI_DEFAULT_SHARDED_MACHINE,
            OCI_MIN_BOOT_DISK_GB,
            normalize_provider,
        )
    prov = normalize_provider(provider)
    resolved_machine = machine_type or (OCI_DEFAULT_SHARDED_MACHINE if prov == "oci" else "c2d-highcpu-4")
    resolved_region = region if prov == "oci" else (region or "europe-west1")
    resolved_zone = zone if prov == "oci" else (zone or "europe-west1-b")
    resolved_boot = (OCI_MIN_BOOT_DISK_GB if prov == "oci" else 30) if boot_disk_gb is None else int(boot_disk_gb)
    resolved_orch_machine = orchestrator_machine_type or (OCI_DEFAULT_ORCHESTRATOR_MACHINE if prov == "oci" else "e2-small")
    resolved_orch_boot = (OCI_MIN_BOOT_DISK_GB if prov == "oci" else 30) if orchestrator_boot_disk_gb is None else int(orchestrator_boot_disk_gb)

    if orchestrate_in_cloud:
        try:
            from .orchestrator import submit_orchestrated_sharded_job
        except ImportError:
            from orchestrator import submit_orchestrated_sharded_job
        return submit_orchestrated_sharded_job(
            output_dir=output_dir,
            num_shards=num_shards,
            max_concurrent_vms=max_concurrent_vms,
            machine_type=resolved_machine,
            project_id=project_id,
            region=resolved_region,
            zone=resolved_zone,
            timeout_seconds=timeout_seconds,
            spot_retries=spot_retries,
            checkpoint_interval=checkpoint_interval,
            collection_timeout_seconds=collection_timeout_seconds,
            weather_on_disk=weather_on_disk,
            results_on_disk=results_on_disk,
            boot_disk_gb=resolved_boot,
            store_results_in_cloud=store_results_in_cloud,
            bucket_name=bucket_name,
            orchestrator_machine_type=resolved_orch_machine,
            orchestrator_zone=orchestrator_zone,
            orchestrator_spot=orchestrator_spot,
            orchestrator_boot_disk_gb=resolved_orch_boot,
            wait_for_orchestrator=wait_for_orchestrator,
            wait_for_instances_pattern=wait_for_instances_pattern,
            max_cpus=max_cpus,
            max_workers=max_workers,
            provider=prov,
            compartment_id=compartment_id,
            tenancy_id=tenancy_id,
            subnet_id=subnet_id,
            image_id=image_id,
            ocpus=ocpus,
            memory_gb=memory_gb,
            ssh_key_file=ssh_key_file,
            oci_config=oci_config,
            oci_profile=oci_profile,
            preemptible=preemptible,
            **build_kwargs,
        )
    try:
        from .job_controller import submit_job, validate_resources
    except ImportError:
        from job_controller import submit_job, validate_resources

    validate_resources(
        resolved_machine, max_concurrent_vms,
        max_cpus=max_cpus, max_workers=max_workers,
        provider=prov, ocpus=ocpus, memory_gb=memory_gb,
    )
    output_dir = Path(output_dir)
    staging_dir = output_dir / "shards_staging"
    shard_records = build_sharded_payloads(staging_dir, num_shards, **build_kwargs)

    shard_artifact_dirs: list[Path] = []
    errors: list[str] = []

    def _run_shard(record: dict[str, Any]) -> Path:
        s_artifacts = output_dir / "shards" / record["shard_name"]
        s_artifacts.mkdir(parents=True, exist_ok=True)
        comp_file = s_artifacts / "completion.json"
        shard_csv = s_artifacts / record["output_name"]
        if comp_file.is_file() and shard_csv.is_file():
            try:
                comp = json.loads(comp_file.read_text(encoding="utf-8"))
                if (
                    comp.get("status") == "SUCCESS"
                    and comp.get("fingerprint") == record["payload_fingerprint"]
                    and int(comp.get("cloud_schema", 0)) == CLOUD_SCHEMA
                    and sha256_file(shard_csv) == comp.get("output_sha256")
                    and sorted(comp.get("successful_point_ids", [])) == sorted(record["point_ids"])
                ):
                    validate_completion(s_artifacts, record["payload_fingerprint"], record["point_ids"])
                    return s_artifacts
            except Exception:
                pass
        extra_provider = {}
        if prov == "oci":
            extra_provider.update(
                provider=prov,
                compartment_id=compartment_id,
                tenancy_id=tenancy_id,
                subnet_id=subnet_id,
                image_id=image_id,
                ocpus=ocpus,
                memory_gb=memory_gb,
                ssh_key_file=ssh_key_file,
                oci_config=oci_config,
                oci_profile=oci_profile,
                preemptible=preemptible,
            )
        if max_cpus is not None:
            extra_provider["max_cpus"] = max_cpus
        if max_workers is not None:
            extra_provider["max_workers"] = max_workers
        code = submit_job(
            payload_path=Path(record["payload_path"]),
            run_cmd="/usr/bin/python3 dssat_worker.py",
            run_id=record["shard_name"],
            project_id=project_id,
            region=resolved_region,
            zone=resolved_zone,
            machine_type=resolved_machine,
            output_dir=s_artifacts,
            resume_dir=s_artifacts,
            poll=True,
            timeout_seconds=timeout_seconds,
            store_results_in_cloud=store_results_in_cloud,
            spot_retries=spot_retries,
            checkpoint_interval=checkpoint_interval,
            collection_timeout_seconds=collection_timeout_seconds,
            weather_on_disk=weather_on_disk,
            results_on_disk=results_on_disk,
            boot_disk_gb=resolved_boot,
            bucket_name=bucket_name,
            **extra_provider,
        )
        if code != 0:
            raise RuntimeError(f"Shard {record['shard_name']} failed with exit code {code}")
        return s_artifacts

    with ThreadPoolExecutor(max_workers=max_concurrent_vms) as pool:
        future_map = {pool.submit(_run_shard, rec): rec for rec in shard_records}
        for future in as_completed(future_map):
            rec = future_map[future]
            try:
                shard_artifact_dirs.append(future.result())
            except Exception as exc:
                errors.append(f"{rec['shard_name']}: {exc}")

    if errors:
        raise RuntimeError("One or more shards failed: " + "; ".join(errors))

    ordered_dirs = [output_dir / "shards" / rec["shard_name"] for rec in shard_records]
    final_csv = output_dir / build_kwargs.get("output_name", "cloud_results.csv")
    plan = json.loads((staging_dir / "shard_plan.json").read_text(encoding="utf-8"))
    return merge_shard_results(
        ordered_dirs,
        final_csv,
        output_dir / "completion.json",
        expected_point_ids=plan["expected_point_ids"],
    )
