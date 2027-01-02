# File: soil_sda_batch.py
# Python twin of R/cropmodeldata/R/soil_sda_batch.R
"""Batched USDA Soil Data Access (SDA) lookups for the SSURGO-family providers.

Prefetch only. A batch that fails, looks malformed or may have been cut off at
SDA's row limit is left out of the result, and the provider then runs its own
per-point query, which owns the retries and the failure reasons. An empty answer
is kept apart from a missing one: a key or point that SDA answered with no rows
IS in the result, with no rows.
"""
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

POINTS_PER_BLOCK = 1_000   # points prefetched before their .SOL files are written
POINTS_PER_QUERY = 100
KEYS_PER_QUERY = 500       # about 13 horizon rows per map unit, far below the limit
MAX_CONNECTIONS = 4
SDA_ROW_LIMIT = 100_000    # SDA returns at most this many rows per query

BEDROCK_SQL = "SELECT mukey, brockdepmin FROM muaggatt WHERE mukey IN {keys}"
HORIZON_SQL = (
    "SELECT component.mukey, component.cokey, component.comppct_r, "
    "chorizon.hzdept_r, chorizon.hzdepb_r, chorizon.claytotal_r, "
    "chorizon.sandtotal_r, chorizon.om_r, chorizon.dbthirdbar_r, "
    "chorizon.wfifteenbar_r, chorizon.wthirdbar_r, chorizon.wtenthbar_r, chorizon.wsatiated_r "
    "FROM component INNER JOIN chorizon ON component.cokey = chorizon.cokey "
    "WHERE component.mukey IN {keys}"
)
MAPUNIT_NAME_SQL = "SELECT mukey, muname FROM mapunit WHERE mukey IN {keys}"


def sql_in(keys) -> str:
    return "(" + ",".join("'" + str(k).replace("'", "''") + "'" for k in keys) + ")"


def point_mukey_sql(lat, lon, ssurgo=True, statsgo=False) -> str:
    """SELECT of the map unit keys at a point.

    SDA's intersection function searches the SSURGO polygons only. The national
    STATSGO2 map is a table of its own, which also holds the state-clipped copies.
    """
    parts = []
    if ssurgo:
        parts.append(f"SELECT mukey FROM SDA_Get_Mukey_from_intersection_with_WktWgs84('POINT({lon} {lat})')")
    if statsgo:
        parts.append("SELECT mukey FROM gsmmupolygon WHERE mupolygongeo.STIntersects("
                     f"geometry::STGeomFromText('POINT({lon} {lat})', 4326)) = 1 AND clipareasymbol = 'US'")
    return " UNION ".join(parts)


def blocks(items, size):
    return [items[i:i + size] for i in range(0, len(items), size)]


def _run(queries, query, columns):
    """Return one frame per query, or None where the batch cannot be trusted."""
    def one(sql):
        result = query(sql)
        if not result["ok"]:
            return None
        frame = result["data"]
        if frame is None or frame.empty:
            return pd.DataFrame(columns=columns)
        if not set(columns) <= set(frame.columns) or len(frame) >= SDA_ROW_LIMIT:
            return None
        return frame

    if len(queries) < 2:
        return [one(sql) for sql in queries]
    with ThreadPoolExecutor(max_workers=min(MAX_CONNECTIONS, len(queries))) as pool:
        return list(pool.map(one, queries))


def point_mukeys(points, query) -> dict:
    """Map the position of each (lat, lon) in *points* to its list of SSURGO mukeys.

    Positions whose batch failed are absent; a point outside coverage maps to [].
    """
    batches = blocks(list(enumerate(points)), POINTS_PER_QUERY)
    queries = [
        " UNION ALL ".join(
            f"SELECT {i} AS pid, mukey FROM "
            f"SDA_Get_Mukey_from_intersection_with_WktWgs84('POINT({lon} {lat})')"
            for i, (lat, lon) in batch)
        for batch in batches
    ]
    found = {}
    for batch, frame in zip(batches, _run(queries, query, ["pid", "mukey"])):
        if frame is None:
            continue
        hits = {i: [] for i, _ in batch}
        for pid, mukey in zip(frame["pid"], frame["mukey"]):
            if pd.notna(mukey) and str(mukey) not in hits[int(pid)]:
                hits[int(pid)].append(str(mukey))
        found.update(hits)
    return found


def rows_by_key(keys, sql, key_column, query) -> dict:
    """Map each key to its rows of *sql*, a template with a ``{keys}`` IN list.

    Keys whose batch failed are absent; an answered key without rows maps to an
    empty frame.
    """
    batches = blocks(sorted({str(k) for k in keys}), KEYS_PER_QUERY)
    found = {}
    for batch, frame in zip(batches, _run([sql.format(keys=sql_in(b)) for b in batches], query, [key_column])):
        if frame is None:
            continue
        groups = dict(tuple(frame.groupby(frame[key_column].astype(str), sort=False)))
        empty = frame.iloc[0:0]
        found.update({key: groups[key].reset_index(drop=True) if key in groups else empty for key in batch})
    return found


def rows_for(prefetched, table, keys):
    """Prefetched rows of *table* for *keys*, or None unless every key was answered."""
    answered = (prefetched or {}).get(table, {})
    keys = [str(k) for k in keys]
    if not keys or any(k not in answered for k in keys):
        return None
    frames = [answered[k] for k in keys]
    return frames[0] if len(frames) == 1 else pd.concat(frames, ignore_index=True)


def mapunit_tables(mukeys, query) -> dict:
    """Bedrock depth, horizons and (where there are no horizons) names by mukey."""
    horizons = rows_by_key(mukeys, HORIZON_SQL, "mukey", query)
    bare = [key for key, rows in horizons.items() if rows.empty]
    return {
        "bedrock": rows_by_key(mukeys, BEDROCK_SQL, "mukey", query),
        "horizons": horizons,
        "names": rows_by_key(bare, MAPUNIT_NAME_SQL, "mukey", query),
    }
