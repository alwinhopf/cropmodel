"""DSSAT daily fields: one separator plus a five-character numeric token."""
import math


def format_wth_value(value, decimals=1):
    """Keep the separator DSSAT's header reader skips; never clip a value.

    Nonfinite source values become the DSSAT missing marker. Reduce decimal
    precision only when rounding would fill the separator column. Values that
    cannot fit even as integers raise rather than corrupt another column.
    """
    if value is None:
        return "   -99"
    number = float(value)
    if not math.isfinite(number) or number == -99:
        return "   -99"
    for precision in range(int(decimals), -1, -1):
        token = f"{number:.{precision}f}"
        if len(token) <= 5:
            return token.rjust(6)
    raise ValueError(f"DSSAT daily value cannot fit a five-character token: {value!r}")


def wind_run(value):
    """Convert provider m/s to DSSAT km/day, preserving missing wind."""
    if value is None:
        return -99.0
    number = float(value)
    return number * 86.4 if math.isfinite(number) and number >= 0 else -99.0


# ---------------------------------------------------------------------------
# TAV / AMP climate summaries
# ---------------------------------------------------------------------------
# DSSAT reads TAV (annual mean temperature) and AMP (annual amplitude: the
# range between the warmest and coldest monthly mean, which STEMP halves
# internally). Every provider writer uses this one definition.
MIN_DAYS_PER_MONTH = 20


def tav_amp(year, month, tavg, *, min_days_per_month: int = MIN_DAYS_PER_MONTH):
    """Return ``(TAV, AMP)`` from daily mean temperatures.

    Only complete years (12 months, each with at least ``min_days_per_month``
    valid days) are used, so a partial first or last year cannot bias AMP low
    (a one-month year has a range near zero). Without a complete year the 12
    climatological monthly means are used; with fewer than 12 calendar
    months the mean per-year range of the available months is the last
    resort. Returns ``(nan, nan)`` when there is no valid temperature.
    """
    import numpy as np
    import pandas as pd

    frame = pd.DataFrame({"year": np.asarray(year), "month": np.asarray(month),
                          "tavg": pd.to_numeric(pd.Series(np.asarray(tavg, dtype=float)),
                                                errors="coerce")})
    frame = frame[np.isfinite(frame["tavg"])]
    if frame.empty:
        return float("nan"), float("nan")
    monthly = frame.groupby(["year", "month"])["tavg"].agg(["mean", "count"]).reset_index()
    valid = monthly[monthly["count"] >= int(min_days_per_month)]
    full_years = valid.groupby("year")["month"].nunique()
    full_years = full_years[full_years == 12].index
    if len(full_years):
        days = frame[frame["year"].isin(full_years)]
        ranges = valid[valid["year"].isin(full_years)].groupby("year")["mean"].agg(lambda x: x.max() - x.min())
        return float(days["tavg"].mean()), float(ranges.mean())
    climatology = valid.groupby("month")["mean"].mean()
    if len(climatology) == 12:
        return float(climatology.mean()), float(climatology.max() - climatology.min())
    ranges = monthly.groupby("year")["mean"].agg(lambda x: x.max() - x.min())
    return float(frame["tavg"].mean()), float(ranges.mean())


def tav_amp_from_frame(df, *, year="YEAR", month="MM", tmax="TMAX", tmin="TMIN", tavg=None):
    """Convenience wrapper for provider frames with year/month columns."""
    mean = df[tavg] if tavg is not None else (df[tmax] + df[tmin]) / 2.0
    return tav_amp(df[year], df[month], mean)


# ---------------------------------------------------------------------------
# Station header line
# ---------------------------------------------------------------------------
# DSSAT does not split the station line on whitespace. PARSE_HEADERS
# (Utilities/READS.for) gives each field the columns from two past the end of
# the previous header label to the end of its own label, and IPWTH reads each
# slice with a list-directed READ. A value must therefore end exactly where
# its label ends. With this header the fields are INSI 1-6, LAT 8-15,
# LONG 17-25, ELEV 27-31, TAV 33-37, AMP 39-43, REFHT 45-49 and WNDHT 51-55,
# which match "%8.4f %9.4f %5.0f %5.1f %5.1f %5.1f %5.1f" after a 7-column
# INSI prefix. LONG sits one column further right than in the classic header
# so that a 9-character longitude such as -100.1234 fits.
WTH_STATION_HEADER = "@ INSI      LAT      LONG  ELEV   TAV   AMP REFHT WNDHT"


def _station_token(value, width, decimals, name):
    if value is None:
        return "-99".rjust(width)
    number = float(value)
    if not math.isfinite(number) or number == -99:
        return "-99".rjust(width)
    token = f"{number:{width}.{decimals}f}"
    if len(token) > width:
        raise ValueError(f"DSSAT station {name} cannot fit {width} columns: {value!r}")
    return token


def format_wth_station(insi, lat, lon, elev=None, tav=None, amp=None,
                       refht=None, wndht=None):
    """Return the ``@ INSI`` header and station line, aligned for DSSAT.

    Missing or nonfinite values become -99. A value too wide for its field
    raises instead of shifting the columns DSSAT reads for later fields.
    """
    insi = str(insi)
    if not 1 <= len(insi) <= 4 or " " in insi:
        raise ValueError(f"DSSAT INSI must be 1-4 characters without spaces: {insi!r}")
    fields = [
        _station_token(lat, 8, 4, "LAT"),
        _station_token(lon, 9, 4, "LONG"),
        _station_token(elev, 5, 0, "ELEV"),
        _station_token(tav, 5, 1, "TAV"),
        _station_token(amp, 5, 1, "AMP"),
        _station_token(refht, 5, 1, "REFHT"),
        _station_token(wndht, 5, 1, "WNDHT"),
    ]
    return f"{WTH_STATION_HEADER}\n  {insi:<4s} " + " ".join(fields)


def _dssat_parse_headers(line):
    """Python port of DSSAT PARSE_HEADERS: header names and 1-based columns."""
    length = len(line.rstrip())
    if length <= 1:
        return []
    cols = [[1, 0]]
    names = []
    spaces = True
    for i in range(2, length + 1):
        ch = line[i - 1]
        if ch == "!":
            length = i - 1
            break
        if ch == " ":
            if spaces:
                continue
            cols[-1][1] = i - 1
            names.append(line[cols[-1][0] - 1:i - 1].strip())
            cols.append([i + 1, 0])
            spaces = True
        else:
            spaces = False
    cols[-1][1] = length
    names.append(line[cols[-1][0] - 1:length].strip())
    names[0] = line[1:cols[0][1]].strip()
    names = [name.rstrip(". ").upper() for name in names]
    return list(zip(names, [tuple(c) for c in cols]))


def dssat_station_fields(header_line, data_line):
    """Read a .WTH station line the way DSSAT's IPWTH does.

    Returns ``{label: value}``: INSI as text, every other field as the float
    that DSSAT's list-directed read of its column slice yields, or None when
    the slice is blank or unreadable (DSSAT then falls back to its defaults).
    """
    out = {}
    for name, (c1, c2) in _dssat_parse_headers(header_line):
        text = data_line[c1 - 1:c2]
        if not text.strip():
            out[name] = None
            continue
        if name == "INSI":
            out[name] = text.strip()
            continue
        token = text.replace(",", " ").split()[0]
        try:
            out[name] = float(token)
        except ValueError:
            out[name] = None
    return out
