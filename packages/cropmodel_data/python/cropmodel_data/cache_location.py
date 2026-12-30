"""Tie converted soil/weather cache folders to the points they were made for.

Point files are named by ID only, and IDs restart at 00000001 in every study
area. Without a location check, a second area run under the same project name
silently reuses the first area's inputs. Each point set that uses a cache name is
recorded in ``<name>.points``; a set with a point elsewhere gets a name with its
key. The record also covers points without a file, such as excluded ones.
Native twin: R/cropmodeldata/R/cache_location.R.
"""
import hashlib
import math
import os
from pathlib import Path
import re
import warnings

from .provider_cache import cache_file_lock

# .SOL files store three decimals and .WTH files four, so a file written for the
# requested point can differ from it by rounding only.
COORDINATE_TOLERANCE = 0.00051

_KINDS = {"weather": (".WTH", ""), "soil": (".SOL", "_individual_SOL")}
_PAIR = r"(-?\d+\.\d+)\s*(-?\d+\.\d+)"


def _points(ids, lats, lons):
    ids = [str(i) for i in ids]
    lats, lons = [float(v) for v in lats], [float(v) for v in lons]
    if not ids or len(ids) != len(lats) or len(ids) != len(lons):
        raise ValueError("Cache location needs one ID, latitude and longitude per point")
    if len(set(ids)) != len(ids):
        raise ValueError("Cache location needs unique point IDs")
    for lat, lon in zip(lats, lons):
        if not (math.isfinite(lat) and math.isfinite(lon) and abs(lat) <= 90 and abs(lon) <= 180):
            raise ValueError(f"Invalid geographic coordinates: {lat}, {lon}")
    return dict(zip(ids, zip(lats, lons)))


def _point_text(points):
    """The text that is hashed and recorded: IDs with coordinates in 1e-6 degrees."""
    rows = [f"{i}\t{round(points[i][0] * 1e6)}\t{round(points[i][1] * 1e6)}\n" for i in sorted(points)]
    return ("point-set-v1\n" + "".join(rows)).encode("utf-8")


def point_set_key(ids, lats, lons):
    """Short key of a point set: IDs with coordinates to 1e-6 degrees, in any order."""
    return "g" + hashlib.sha256(_point_text(_points(ids, lats, lons))).hexdigest()[:15]


def _embedded_coordinates(path, kind):
    """Latitude/longitude in a .WTH or .SOL header, or None when not stated."""
    label = "INSI" if kind == "weather" else "@SITE"
    pattern = re.compile(r"^\s*\S+\s+" + _PAIR if kind == "weather" else _PAIR)
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            lines = [line for _, line in zip(range(40), stream)]
    except OSError:
        return None
    for i, line in enumerate(lines[:-1]):
        if line.startswith("@") and label in line:
            found = pattern.search(lines[i + 1])
            return (float(found.group(1)), float(found.group(2))) if found else None
    return None


def _cache_state(folder, points, kind):
    """empty, match, unknown or mismatch, with the first offending file."""
    extension = _KINDS[kind][0]
    present = [i for i in points if (folder / (i + extension)).is_file()] if folder.is_dir() else []
    state, detail = ("match" if present else "empty"), ""
    for ident in present:
        path = folder / (ident + extension)
        found = _embedded_coordinates(path, kind)
        if found is None:
            state, detail = "unknown", f"{path} states no coordinates"
        elif any(abs(a - b) > COORDINATE_TOLERANCE for a, b in zip(found, points[ident])):
            lat, lon = points[ident]
            return "mismatch", (f"{path} is for {found[0]:.4f}, {found[1]:.4f} "
                                f"but point {ident} is at {lat:.4f}, {lon:.4f}")
    return state, detail


def _recorded_elsewhere(claim, key, points):
    """The first requested point that another set recorded at another location, or ""."""
    for path in sorted(claim.glob("g*.tsv")):
        if path.stem == key:
            continue
        rows = path.read_text(encoding="utf-8").split("\n")[1:-1]
        recorded = {i: (int(lat) / 1e6, int(lon) / 1e6) for i, lat, lon in (row.split("\t") for row in rows)}
        for ident, wanted in points.items():
            found = recorded.get(ident, wanted)
            if any(abs(a - b) > COORDINATE_TOLERANCE for a, b in zip(found, wanted)):
                return (f"point {ident} was at {found[0]:.4f}, {found[1]:.4f} in this cache "
                        f"but is at {wanted[0]:.4f}, {wanted[1]:.4f}")
    return ""


def _join_cache(claim, key, points, first=False):
    """Record a set as a user of the cache; otherwise return why it cannot be one.

    ``first`` accepts the set only when no other set uses the cache.
    """
    claim.mkdir(parents=True, exist_ok=True)
    # Simultaneous runs, in either language, check and record one after the other.
    with cache_file_lock(claim / "lock"):
        if first and any(path.stem != key for path in claim.glob("g*.tsv")):
            return "it is in use for other points"
        elsewhere = _recorded_elsewhere(claim, key, points)
        path = claim / (key + ".tsv")
        if not elsewhere and not path.exists():
            # Runs without downloads read records unlocked, so they must appear complete.
            part = claim / (key + ".part")
            part.write_bytes(_point_text(points))
            os.replace(part, path)
        return elsewhere


def _claim_name(root, base_name, kind, key, points):
    """Reserve an unused cache name; False when anything already uses it."""
    extension, ending = _KINDS[kind]
    folder, claim = root / (base_name + ending), root / (base_name + ending + ".points")
    used = [root / (base_name + end) for end in (".CSV", "_unresolvable.json")]
    if folder.is_dir():
        used += [p for p in folder.iterdir()
                 if p.suffix.upper() == extension or "unresolvable" in p.name]
    # A simultaneous run of the same set records it before writing any file.
    if any(path.exists() for path in used) and not (claim / (key + ".tsv")).is_file():
        return False
    return not _join_cache(claim, key, points, first=True)


def resolve_input_cache_name(root, base_name, kind, ids, lats, lons,
                             cache_identity="", refreshable=True):
    """Return the soil or weather cache name that belongs to these points.

    ``base_name`` is returned when this point set is recorded as a user of it, when
    it is unused, or when every requested file in the folder states the requested
    coordinates. In no case may another set have recorded a requested point
    elsewhere. Otherwise the name ends in :func:`point_set_key`. A nonempty
    ``cache_identity`` means that the caller names caches; the name is then
    unchanged and other coordinates only warn. ``refreshable=False`` means that
    missing files will not be downloaded: nothing is recorded, and a folder that
    belongs to another location is an error.
    """
    if kind not in _KINDS:
        raise ValueError("kind must be 'weather' or 'soil'")
    points = _points(ids, lats, lons)
    root, ending = Path(root), _KINDS[kind][1]
    key = point_set_key(ids, lats, lons)
    state, detail = _cache_state(root / (base_name + ending), points, kind)
    if str(cache_identity or "").strip():
        if state == "mismatch":
            warnings.warn(f"The {kind} cache may belong to another location: {detail}. "
                          "It is used because cache_identity is set.", stacklevel=2)
        return base_name
    keyed, claim = base_name + "_" + key, root / (base_name + ending + ".points")
    if state == "match" or (claim / (key + ".tsv")).is_file():
        older = not claim.is_dir()
        elsewhere = (_join_cache if refreshable else _recorded_elsewhere)(claim, key, points)
        if not elsewhere:
            absent = sum(not (root / (base_name + ending) / (i + _KINDS[kind][0])).is_file() for i in points)
            if older and refreshable and absent:
                print(f"The older {kind} cache {base_name} has no file for {absent} of {len(points)} points and does "
                      "not record where they were. If the grid has changed since, set a new cache_identity.")
            return base_name
        state, detail = "mismatch", elsewhere
    keyed_exists = _cache_state(root / (keyed + ending), points, kind)[0] != "empty"
    if state == "empty" and not keyed_exists and (
            not refreshable or _claim_name(root, base_name, kind, key, points)):
        return base_name
    if refreshable or keyed_exists:
        print(f"Not using the {kind} cache name {base_name}: "
              f"{detail or 'it is in use for other points'}. Using {keyed}.")
        return keyed
    if state == "mismatch":
        raise ValueError(
            f"The {kind} cache belongs to another location: {detail}. Enable the {kind} step to "
            "build inputs for these points. To use these files on purpose, set cache_identity "
            f"and add _<cache_identity> to the cache name {base_name}.")
    warnings.warn(f"The location of the {kind} cache could not be checked: {detail}.", stacklevel=2)
    return base_name
