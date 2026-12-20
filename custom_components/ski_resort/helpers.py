"""Pure helpers (no Home Assistant imports) for the Ski Resort integration."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")

# WMO weather code -> Home Assistant condition string. Open-Meteo returns WMO
# codes; HA weather cards understand this fixed vocabulary.
_WMO_TO_CONDITION = {
    0: "sunny",
    1: "partlycloudy",
    2: "partlycloudy",
    3: "cloudy",
    45: "fog",
    48: "fog",
    51: "rainy",
    53: "rainy",
    55: "rainy",
    56: "snowy-rainy",
    57: "snowy-rainy",
    61: "rainy",
    63: "rainy",
    65: "pouring",
    66: "snowy-rainy",
    67: "snowy-rainy",
    71: "snowy",
    73: "snowy",
    75: "snowy",
    77: "snowy",
    80: "rainy",
    81: "rainy",
    82: "pouring",
    85: "snowy",
    86: "snowy",
    95: "lightning",
    96: "lightning-rainy",
    99: "lightning-rainy",
}

_CM_PER_INCH = 2.54
_MM_PER_INCH = 25.4
_M_PER_FOOT = 0.3048


def condition_from_wmo(code: object) -> str | None:
    """Map a WMO weather code to a Home Assistant condition, or ``None``."""
    if not isinstance(code, (int, float)) or isinstance(code, bool):
        return None
    return _WMO_TO_CONDITION.get(int(code))


def cm_to_display(value: float | None, imperial: bool) -> float | None:
    """Convert a centimetre value to inches when imperial; round sensibly."""
    if value is None:
        return None
    return round(value / _CM_PER_INCH, 1) if imperial else round(value, 1)


def mm_to_display(value: float | None, imperial: bool) -> float | None:
    """Convert a millimetre (liquid precip) value to inches when imperial."""
    if value is None:
        return None
    return round(value / _MM_PER_INCH, 2) if imperial else round(value, 1)


def m_to_depth_display(value: float | None, imperial: bool) -> float | None:
    """Convert a metre snow-depth to inches or centimetres for display."""
    if value is None:
        return None
    cm = value * 100.0
    return round(cm / _CM_PER_INCH, 1) if imperial else round(cm, 1)


def m_to_elev_display(value: float | None, imperial: bool) -> float | None:
    """Convert a metre elevation to feet (imperial) or metres."""
    if value is None:
        return None
    return round(value / _M_PER_FOOT) if imperial else round(value)


_SF_TABLE_RE = re.compile(r"snow-depths-table__table.*?</table>", re.S)
_SF_ROW_RE = re.compile(r"<tr.*?</tr>", re.S)
_SF_TH_RE = re.compile(r"<th[^>]*>(.*?)</th>", re.S)
_SF_TD_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def _clean_cell(html: str) -> str:
    """Strip tags/entities/whitespace from a table cell's inner HTML."""
    text = _TAG_RE.sub("", html)
    for entity, repl in (("&thinsp;", " "), ("&nbsp;", " "), ("&ndash;", "-")):
        text = text.replace(entity, repl)
    return " ".join(text.split()).strip()


def _depth_cm(text: str) -> float | None:
    """Parse a depth cell ("49 cm", "19 in", "—") to centimetres, or ``None``."""
    match = _NUMBER_RE.search(text)
    if not match:
        return None  # "—"/empty: no reported value
    value = float(match.group())
    if re.search(r"\bin\b", text):  # page served inches -> normalise to cm
        value *= 2.54
    return round(value, 1)


def parse_snow_forecast(html: str) -> dict[str, Any]:
    """Parse a snow-forecast.com ``/<slug>/6day/top`` page.

    Reads the snow-depths table into reported top/base/fresh depth (in cm, the
    page's native unit, normalised if it served inches) and the last-snowfall
    date string. Missing values (an em dash) become ``None``, and any field not
    found simply stays ``None`` — so a layout change degrades gracefully rather
    than raising.
    """
    out: dict[str, Any] = {"top": None, "base": None, "fresh": None, "last_snow": None}
    table = _SF_TABLE_RE.search(html)
    if not table:
        return out
    for row in _SF_ROW_RE.findall(table.group(0)):
        th = _SF_TH_RE.search(row)
        td = _SF_TD_RE.search(row)
        if not th or not td:
            continue
        label = _clean_cell(th.group(1)).lower()
        cell = _clean_cell(td.group(1))
        if "top snow depth" in label:
            out["top"] = _depth_cm(cell)
        elif "bottom snow depth" in label:
            out["base"] = _depth_cm(cell)
        elif "fresh snowfall" in label:
            out["fresh"] = _depth_cm(cell)
        elif "last snowfall" in label:
            out["last_snow"] = cell or None
    return out


def snow_forecast_slug(name: str | None) -> str | None:
    """Derive a candidate snow-forecast.com slug from a resort name.

    snow-forecast.com paths look like ``/resorts/Beaver-Creek/`` — each word
    capitalised and joined by hyphens, with diacritics folded to ASCII (so
    "Sölden" -> "Solden"). This mirrors that: fold accents, keep alphanumeric
    runs, join with ``-``. It's only a *candidate* — callers validate it against
    the live site before trusting it — so imperfect cases (apostrophes, a
    "Glacier" suffix) simply fail validation and fall back to a manual entry.
    Returns ``None`` when nothing usable remains.
    """
    if not name:
        return None
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    words = re.findall(r"[A-Za-z0-9]+", folded)
    return "-".join(words) or None


def day_start_iso(date_str: Any, utc_offset_seconds: Any) -> str | None:
    """ISO datetime at local midnight for a ``YYYY-MM-DD`` date + a UTC offset.

    Open-Meteo (``timezone=auto``) returns each daily forecast's date as a bare
    ``YYYY-MM-DD`` string in the *resort's* local time. Passed straight to HA's
    ``Forecast.datetime`` that is read as UTC midnight, so west of UTC every day
    is labelled under the previous weekday. Anchoring it to local midnight with
    the resort's offset (e.g. ``2026-10-23T00:00:00-06:00``) makes it
    unambiguous. Returns ``None`` when the date is unparseable or the offset is
    missing, so the caller can fall back.
    """
    if not isinstance(date_str, str):
        return None
    try:
        day = date.fromisoformat(date_str)
    except ValueError:
        return None
    if not isinstance(utc_offset_seconds, (int, float)) or isinstance(
        utc_offset_seconds, bool
    ):
        return None
    tz = timezone(timedelta(seconds=int(utc_offset_seconds)))
    return datetime.combine(day, time(), tzinfo=tz).isoformat()


def parse_snow_date(value: object) -> date | None:
    """Parse a "25 Jan 2026" snow-forecast.com date to a ``date``, or ``None``."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.strptime(value.strip(), "%d %b %Y").date()
    except ValueError:
        return None


_OPENSNOW_CAM_RE = re.compile(r"opensnow\.com/location/[^/]+/cams/(\d+)", re.IGNORECASE)


def resolve_webcam_url(url: str) -> str:
    """Normalize a configured webcam URL to a direct still-image URL.

    A convenience for OpenSnow: pasting a cam *page* URL like
    ``https://opensnow.com/location/vail/cams/3380`` is rewritten to that cam's
    direct latest-frame image (``https://cams.opensnow.com/latest/3380/720.webp``).
    Any other URL is returned unchanged.
    """
    match = _OPENSNOW_CAM_RE.search(url or "")
    if match:
        return f"https://cams.opensnow.com/latest/{match.group(1)}/720.webp"
    return url


def local_now_marker(now_utc: datetime, utc_offset_seconds: object) -> str | None:
    """Resort-local hour marker ("YYYY-MM-DDTHH:00") for aligning hourly arrays.

    Open-Meteo (``timezone=auto``) returns naive hourly timestamps in the
    resort's local time; ``utc_offset_seconds`` in the same response gives the
    shift from UTC. This converts ``now_utc`` to that local wall clock, truncated
    to the top of the hour, so it can be compared against the hourly ``time``
    keys. Returns ``None`` when the offset is missing/unusable, in which case
    callers fall back to the start of the array.
    """
    if not isinstance(utc_offset_seconds, (int, float)) or isinstance(
        utc_offset_seconds, bool
    ):
        return None
    local = now_utc + timedelta(seconds=int(utc_offset_seconds))
    return local.strftime("%Y-%m-%dT%H:00")


def _start_index(times: list[Any], now: str | None) -> int:
    """Index of the first timestamp at/after ``now`` (0 if unknown/not found)."""
    if not now or not isinstance(times, list):
        return 0
    for i, moment in enumerate(times):
        if isinstance(moment, str) and moment >= now:
            return i
    return 0


def _point_in_ring(x: float, y: float, ring: list[Any]) -> bool:
    """Ray-casting point-in-polygon for a single GeoJSON ring ([[lon, lat], ...])."""
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        # The (yi > y) != (yj > y) guard also rules out yi == yj, so the divide
        # below can't hit a zero denominator.
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


def point_in_geometry(lon: float, lat: float, geometry: Any) -> bool:
    """Whether (lon, lat) is inside a GeoJSON Polygon/MultiPolygon exterior ring.

    Used to find the avalanche-forecast zone a resort falls in. Holes are
    ignored (zones rarely have them, and a false positive is harmless here).
    """
    if not isinstance(geometry, dict):
        return False
    coords = geometry.get("coordinates") or []
    try:
        if geometry.get("type") == "Polygon":
            return bool(coords) and _point_in_ring(lon, lat, coords[0])
        if geometry.get("type") == "MultiPolygon":
            return any(poly and _point_in_ring(lon, lat, poly[0]) for poly in coords)
    except (TypeError, IndexError, ValueError):
        return False
    return False


def sum_next_hours(
    times: list[Any], values: list[Any], hours: int, now: str | None = None
) -> float | None:
    """Sum ``hours`` hourly values starting at the current hour.

    Open-Meteo returns aligned ``time``/value arrays beginning at 00:00 of the
    current local day, so a plain ``values[:hours]`` would total *today so far*
    rather than the *next* ``hours``. Given ``now`` (from :func:`local_now_marker`)
    the window starts at the current hour; without it, it falls back to the start
    of the array. Returns ``None`` if there is nothing usable.
    """
    if not isinstance(values, list) or not values:
        return None
    start = _start_index(times, now)
    total = 0.0
    seen = False
    for value in values[start : start + hours]:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            total += value
            seen = True
    return round(total, 2) if seen else None


def value_at_hour(
    times: list[Any], values: list[Any], now: str | None = None
) -> float | None:
    """The hourly value at the current hour, or the first value as fallback.

    Aligns to ``now`` (from :func:`local_now_marker`) the same way as
    :func:`sum_next_hours`, so snapshot readings (snow depth, freezing level)
    reflect the current hour rather than midnight. Returns ``None`` if the
    aligned value is missing or non-numeric.
    """
    if not isinstance(values, list) or not values:
        return None
    start = _start_index(times, now)
    value = values[start] if start < len(values) else None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


# --- Snowfall from liquid + temperature (Kuchera) --------------------------
# Open-Meteo's `snowfall` field bakes in a fixed 7:1 snow:water ratio, which
# reads far too low for cold mountain snow (validated ~2-5x low). Instead we take
# the model's liquid `precipitation` on hours it calls snow and apply a
# temperature-dependent ratio (Kuchera), which lifts cold powder and leaves warm
# wet snow roughly unchanged. Single model, hourly 2 m temperature only.
def kuchera_ratio(temp_c: Any) -> float | None:
    """Snow-to-liquid ratio for an air temperature in C (min 5), or None.

    Kuchera: 12 + (271.16 - T_K) when at/below 271.16 K (-2 C), rising as it gets
    colder; above that it falls by 2x toward wet snow. Floored at 5:1.
    """
    if not isinstance(temp_c, (int, float)) or isinstance(temp_c, bool):
        return None
    tk = temp_c + 273.15
    slr = 12 + 2 * (271.16 - tk) if tk > 271.16 else 12 + (271.16 - tk)
    return max(slr, 5.0)


def _kuchera_hour_cm(snowfall_cm: Any, precip_mm: Any, temp_c: Any) -> float:
    """Corrected snow (cm) for a single hour; 0 unless the model calls it snow."""
    if not (isinstance(snowfall_cm, (int, float)) and not isinstance(snowfall_cm, bool)):
        return 0.0
    if snowfall_cm <= 0:  # not a snow hour (rain, or dry) -> no snow
        return 0.0
    ratio = kuchera_ratio(temp_c)
    if ratio is None or not (
        isinstance(precip_mm, (int, float)) and not isinstance(precip_mm, bool)
    ):
        return 0.0
    return precip_mm * ratio / 10  # mm liquid x (cm/mm ratio) -> cm snow


def kuchera_snow_next_hours(
    times: list[Any],
    snowfall: list[Any],
    precip: list[Any],
    temp: list[Any],
    hours: int,
    now: str | None = None,
) -> float | None:
    """Corrected snowfall (cm) over the next ``hours``, aligned like sum_next_hours.

    Falls back to the model's own ``snowfall`` sum when liquid or temperature is
    unavailable, so the sensor still reports something if a field is missing.
    """
    if not isinstance(snowfall, list) or not snowfall:
        return None
    if not (isinstance(precip, list) and precip and isinstance(temp, list) and temp):
        return sum_next_hours(times, snowfall, hours, now)
    start = _start_index(times, now)
    end = start + hours
    total = 0.0
    seen = False
    for s, p, t in zip(
        snowfall[start:end], precip[start:end], temp[start:end], strict=False
    ):
        total += _kuchera_hour_cm(s, p, t)
        seen = True
    return round(total, 2) if seen else None


def kuchera_snow_by_day(
    times: list[Any], snowfall: list[Any], precip: list[Any], temp: list[Any]
) -> dict[str, float]:
    """Map each local date (``YYYY-MM-DD``) to corrected snowfall (cm)."""
    out: dict[str, float] = {}
    if not all(isinstance(x, list) for x in (times, snowfall, precip, temp)):
        return out
    for i, ts in enumerate(times):
        if not isinstance(ts, str) or len(ts) < 10:
            continue
        day = ts[:10]
        s = snowfall[i] if i < len(snowfall) else None
        p = precip[i] if i < len(precip) else None
        t = temp[i] if i < len(temp) else None
        out[day] = round(out.get(day, 0.0) + _kuchera_hour_cm(s, p, t), 2)
    return out


# --- NWS weather alerts ----------------------------------------------------
# NWS CAP severity/urgency vocabularies, ranked so the most significant alert
# sorts first when several are active for one point.
_SEVERITY_RANK = {"extreme": 4, "severe": 3, "moderate": 2, "minor": 1}
_URGENCY_RANK = {"immediate": 4, "expected": 3, "future": 2, "past": 1}

# Fields carried per alert in the compact ``alerts`` attribute list. The verbose
# ``description``/``instruction`` are deliberately excluded here (only the top
# alert exposes them, above) to keep the state's attributes under HA's recorder
# size limit when many alerts are active at once.
_ALERT_SUMMARY_KEYS = ("event", "severity", "urgency", "headline", "onset", "expires")


def alert_rank(alert: dict[str, Any]) -> tuple[int, int]:
    """Sort key (severity, urgency) for an alert; higher is more significant."""
    severity = _SEVERITY_RANK.get(str(alert.get("severity") or "").lower(), 0)
    urgency = _URGENCY_RANK.get(str(alert.get("urgency") or "").lower(), 0)
    return (severity, urgency)


def alert_attributes(bundle: dict[str, Any] | None) -> dict[str, Any] | None:
    """Shape the alert bundle into entity state attributes.

    The most significant alert (``alerts[0]``, pre-sorted by the coordinator)
    is surfaced in full — including its ``description`` and ``instruction`` — so
    a dashboard can show what the alert says and what to do. Every active alert
    is also listed compactly under ``alerts`` (no long text) so the whole
    attributes payload stays within the recorder's per-state size limit.
    Returns ``None`` when the NWS query itself did not return.
    """
    if not bundle:
        return None
    items = bundle.get("alerts") or []
    top = items[0] if items else {}
    return {
        "count": bundle.get("count", 0),
        "event": top.get("event"),
        "severity": top.get("severity"),
        "certainty": top.get("certainty"),
        "urgency": top.get("urgency"),
        "headline": top.get("headline"),
        "description": top.get("description"),
        "instruction": top.get("instruction"),
        "sender": top.get("sender"),
        "area": top.get("area"),
        "onset": top.get("onset"),
        "expires": top.get("expires"),
        "message_type": top.get("message_type"),
        "alerts": [{k: a.get(k) for k in _ALERT_SUMMARY_KEYS} for a in items],
    }
