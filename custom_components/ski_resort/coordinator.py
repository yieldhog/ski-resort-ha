"""Data update coordinator for the Ski Resort integration.

One coordinator per config entry (one OpenSkiMap ski area). Each refresh always
fetches free Open-Meteo weather/snow for the area's coordinates, and optionally
live lift status (self-hosted Liftie or RapidAPI skiapi) and reported depths
from snow-forecast.com. Optional sources degrade to ``None`` on failure — only a
total wipe-out (even Open-Meteo failing) raises ``UpdateFailed``. Nothing here
requires an API key, so there is no reauth flow.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    SkiResortAuthError,
    SkiResortError,
    async_avalanche_ca_areas,
    async_avalanche_ca_metadata,
    async_avalanche_map_layer,
    async_liftie,
    async_nws_alerts,
    async_open_meteo,
    async_skiapi,
    async_skimap_trailmap,
    async_snow_forecast,
    async_wikidata_item,
)
from .const import (
    CONF_AREA,
    CONF_AVALANCHE_CENTER,
    CONF_ENABLE_ALERTS,
    CONF_ENABLE_AVALANCHE,
    CONF_FORECAST_INTERVAL_HOURS,
    CONF_FORECAST_RESORT,
    CONF_LIFT_SLUG,
    CONF_LIFTIE_BASE_URL,
    CONF_RAPIDAPI_KEY,
    CONF_SCAN_INTERVAL_MINUTES,
    CONF_UNITS,
    DATA_ALERTS,
    DATA_AREA,
    DATA_AVALANCHE,
    DATA_INFO,
    DATA_LIFTS,
    DATA_SNOW,
    DATA_WEATHER,
    DEFAULT_ENABLE_ALERTS,
    DEFAULT_FORECAST_INTERVAL_HOURS,
    DEFAULT_SCAN_INTERVAL_MINUTES,
    DEFAULT_UNITS,
    DOMAIN,
    UNIT_IMPERIAL,
    WX_APPARENT,
    WX_CONDITION,
    WX_DAILY,
    WX_FREEZING_LEVEL,
    WX_FRESH_SNOW,
    WX_GUST,
    WX_HUMIDITY,
    WX_PRECIP,
    WX_SNOW_DEPTH,
    WX_TEMP,
    WX_WIND,
)
from .helpers import (
    alert_rank,
    cm_to_display,
    condition_from_wmo,
    kuchera_snow_by_day,
    kuchera_snow_next_hours,
    local_now_marker,
    parse_snow_date,
    point_in_geometry,
    sum_next_hours,
    value_at_hour,
)

if TYPE_CHECKING:
    from . import SkiResortConfigEntry

_LOGGER = logging.getLogger(__name__)

# Keep serving the last-good weather across at most this many consecutive failed
# polls before the entity goes unavailable. Scaled by the configured scan
# interval (not a fixed wall-clock), so a longer poll interval doesn't blank the
# entity during normal operation — the data is already one interval old by then.
_WEATHER_STALE_GRACE_POLLS = 3


class SkiResortDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetch and shape one ski area's weather, snow, and lift data."""

    def __init__(self, hass: HomeAssistant, entry: SkiResortConfigEntry) -> None:
        """Initialize the coordinator from the entry's area + options."""
        self.entry = entry
        self.area: dict[str, Any] = entry.data[CONF_AREA]
        self._prev_depth: float | None = None
        self._info: dict[str, Any] | None = None
        self._av_center: str | None = None  # detected avalanche center id (US, cached)
        self._av_area: str | None = None  # detected Avalanche Canada area id (cached)
        self._av_no_zone = False  # latched when the resort is in no forecast zone
        # Throttled RapidAPI snow: last-good reading + when it was last attempted.
        self._snow: dict[str, Any] | None = None
        self._snow_at: datetime | None = None
        # Last-good weather + when it was fetched, to ride over a transient
        # Open-Meteo failure instead of blanking the entity for a whole poll.
        self._weather: dict[str, Any] | None = None
        self._weather_at: datetime | None = None
        minutes = entry.options.get(
            CONF_SCAN_INTERVAL_MINUTES, DEFAULT_SCAN_INTERVAL_MINUTES
        )
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{self.area.get('name')}",
            update_interval=timedelta(minutes=minutes),
        )

    @property
    def imperial(self) -> bool:
        """Whether display units are imperial."""
        return bool(self.entry.options.get(CONF_UNITS, DEFAULT_UNITS) == UNIT_IMPERIAL)

    @property
    def alerts_enabled(self) -> bool:
        """Whether NWS weather alerts apply to this resort.

        On by default (free, keyless), but only ever for US resorts — NWS has no
        coverage elsewhere, so a non-US resort neither fetches nor exposes the
        alert entities regardless of the toggle.
        """
        enabled = self.entry.options.get(CONF_ENABLE_ALERTS, DEFAULT_ENABLE_ALERTS)
        return bool(enabled) and self.area.get("cc") == "US"

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch every section concurrently; each degrades independently.

        Weather, snow, lifts, and (once) enrichment run in parallel so one slow
        or failing source can't hold up or blank the others. Only a total
        wipe-out of the live sections raises ``UpdateFailed``.
        """
        opts = self.entry.options
        lat, lon = self.area.get("lat"), self.area.get("lon")
        forecast_resort = opts.get(CONF_FORECAST_RESORT)

        jobs: dict[str, Any] = {}
        if lat is not None and lon is not None:
            jobs[DATA_WEATHER] = self._fetch_weather(lat, lon)
        if forecast_resort and self._snow_due(opts):
            jobs[DATA_SNOW] = self._fetch_snow_forecast(forecast_resort)
        jobs[DATA_LIFTS] = self._fetch_lifts()
        if self._info is None:
            jobs[DATA_INFO] = self._fetch_info()
        if self.alerts_enabled and lat is not None and lon is not None:
            jobs[DATA_ALERTS] = self._fetch_alerts(lat, lon)
        if (
            opts.get(CONF_ENABLE_AVALANCHE)
            and lat is not None
            and lon is not None
            and not self._av_no_zone
        ):
            jobs[DATA_AVALANCHE] = self._fetch_avalanche(lat, lon)

        names = list(jobs)
        results = await asyncio.gather(*(self._safe(n, jobs[n]) for n in names))
        data = dict(zip(names, results, strict=True))

        if DATA_INFO in data and data[DATA_INFO] is not None:
            # Cache only a completed enrichment (``_fetch_info`` returns ``None``
            # on a transient failure); leaving ``self._info`` unset means the
            # next poll retries instead of latching an empty result forever.
            self._info = data[DATA_INFO]

        if DATA_SNOW in data:
            # Stamp the attempt time whether or not it succeeded, so the metered
            # RapidAPI source is hit at most once per configured interval; keep
            # the last-good reading on failure rather than blanking it.
            self._snow_at = dt_util.utcnow()
            if data[DATA_SNOW] is not None:
                self._snow = data[DATA_SNOW]

        if DATA_WEATHER in data and data[DATA_WEATHER] is not None:
            self._weather = data[DATA_WEATHER]
            self._weather_at = dt_util.utcnow()

        weather = data.get(DATA_WEATHER)
        if (
            weather is None
            and self._weather is not None
            and self._weather_at is not None
            and self.update_interval is not None
        ):
            # Open-Meteo failed this poll. Keep showing the last-good weather
            # rather than blanking the entity, but only for a few missed polls —
            # a longer outage still surfaces as unavailable.
            age = dt_util.utcnow() - self._weather_at
            if age <= self.update_interval * _WEATHER_STALE_GRACE_POLLS:
                weather = self._weather
                _LOGGER.debug(
                    "%s: Open-Meteo failed; serving last-good weather (%s old)",
                    self.area.get("name"),
                    age,
                )

        snow = self._snow
        lifts = data.get(DATA_LIFTS)
        if weather is None and snow is None and lifts is None:
            raise UpdateFailed(f"No data available for {self.area.get('name')}")

        return {
            DATA_WEATHER: weather,
            DATA_SNOW: snow,
            DATA_LIFTS: lifts,
            DATA_AREA: self.area,
            DATA_INFO: self._info or {},
            DATA_ALERTS: data.get(DATA_ALERTS),
            DATA_AVALANCHE: data.get(DATA_AVALANCHE),
        }

    async def _safe(self, label: str, coro: Any) -> Any:
        """Await a section, degrading any client failure to ``None``.

        Catches the whole ``SkiResortError`` hierarchy — including auth errors
        from an invalid RapidAPI key — because every network source here is
        optional; the core (Open-Meteo) needs no key, so nothing should ever
        raise ``ConfigEntryAuthFailed`` or blank the entire integration.
        """
        try:
            return await coro
        except SkiResortError as err:
            _LOGGER.warning(
                "%s: %s unavailable: %s", self.area.get("name"), label, err
            )
            return None

    # --- Weather (Open-Meteo) ---------------------------------------------
    async def _fetch_weather(self, lat: float, lon: float) -> dict[str, Any]:
        raw = await async_open_meteo(self.hass, lat, lon)
        current = raw.get("current") or {}
        hourly = raw.get("hourly") or {}
        daily = raw.get("daily") or {}

        # Align the hourly window to the resort's current local hour; Open-Meteo
        # arrays start at 00:00 today, so an unaligned read would total "today so
        # far" and snapshot midnight instead of now.
        times = hourly.get("time") or []
        snow_h = hourly.get("snowfall") or []
        precip_h = hourly.get("precipitation") or []
        temp_h = hourly.get("temperature_2m") or []
        now = local_now_marker(dt_util.utcnow(), raw.get("utc_offset_seconds"))
        # Snowfall is liquid precipitation x a temperature-dependent ratio, not
        # Open-Meteo's fixed-7:1 snowfall field (which reads 2-5x low in cold snow).
        fresh = kuchera_snow_next_hours(times, snow_h, precip_h, temp_h, 24, now)
        snow_by_day = kuchera_snow_by_day(times, snow_h, precip_h, temp_h)
        precip = sum_next_hours(times, precip_h, 24, now)
        depth = value_at_hour(times, hourly.get("snow_depth") or [], now)
        freezing = value_at_hour(times, hourly.get("freezing_level_height") or [], now)

        return {
            WX_TEMP: current.get("temperature_2m"),
            WX_APPARENT: current.get("apparent_temperature"),
            WX_WIND: current.get("wind_speed_10m"),
            WX_GUST: current.get("wind_gusts_10m"),
            WX_HUMIDITY: current.get("relative_humidity_2m"),
            WX_CONDITION: condition_from_wmo(current.get("weather_code")),
            WX_FRESH_SNOW: fresh,  # cm, next 24h
            WX_PRECIP: precip,  # mm liquid, next 24h
            WX_SNOW_DEPTH: depth,  # metres
            WX_FREEZING_LEVEL: freezing,  # metres
            WX_DAILY: self._shape_daily(daily, snow_by_day),
            "raw": raw,
        }

    @staticmethod
    def _shape_daily(
        daily: dict[str, Any], snow_by_day: dict[str, float] | None = None
    ) -> list[dict[str, Any]]:
        """Build a per-day forecast list (SI units + snowfall_cm).

        ``snowfall_cm`` is the Kuchera-corrected daily total (from hourly liquid +
        temperature); it falls back to Open-Meteo's ``snowfall_sum`` for any day
        the hourly window doesn't cover.
        """
        times = daily.get("time") or []
        by_day = snow_by_day or {}

        def at(key: str, i: int) -> Any:
            seq = daily.get(key) or []
            return seq[i] if i < len(seq) else None

        return [
            {
                "datetime": day,
                "condition": condition_from_wmo(at("weather_code", i)),
                "temperature": at("temperature_2m_max", i),
                "templow": at("temperature_2m_min", i),
                "apparent_temperature": at("apparent_temperature_max", i),
                "apparent_temperature_low": at("apparent_temperature_min", i),
                "wind_speed": at("wind_speed_10m_max", i),
                "precipitation": at("precipitation_sum", i),
                "snowfall_cm": by_day.get(day, at("snowfall_sum", i)),
            }
            for i, day in enumerate(times)
        ]

    # --- snow-forecast.com reported depths (optional, throttled) ----------
    def _snow_due(self, opts: Any) -> bool:
        """Whether the snow-forecast.com scrape is due for a refresh.

        Reported depths change roughly daily, so this source polls on its own,
        much slower cadence (``CONF_FORECAST_INTERVAL_HOURS``) than the main
        coordinator, keeping the scraping light.
        """
        if self._snow is None or self._snow_at is None:
            return True
        hours = opts.get(
            CONF_FORECAST_INTERVAL_HOURS, DEFAULT_FORECAST_INTERVAL_HOURS
        )
        return dt_util.utcnow() - self._snow_at >= timedelta(hours=hours)

    async def _fetch_snow_forecast(self, resort: str) -> dict[str, Any]:
        """Scrape reported depths (cm) and convert to the configured units."""
        raw = await async_snow_forecast(self.hass, resort)
        imperial = self.imperial
        return {
            "fresh": cm_to_display(raw.get("fresh"), imperial),
            "top": cm_to_display(raw.get("top"), imperial),
            "base": cm_to_display(raw.get("base"), imperial),
            "last_snow_date": parse_snow_date(raw.get("last_snow")),
        }

    # --- Lifts (Liftie or skiapi) -----------------------------------------
    async def _fetch_lifts(self) -> dict[str, Any] | None:
        opts = self.entry.options
        slug = opts.get(CONF_LIFT_SLUG)
        if not slug:
            return None
        base_url = opts.get(CONF_LIFTIE_BASE_URL)
        key = opts.get(CONF_RAPIDAPI_KEY)
        if base_url:
            raw = await async_liftie(self.hass, base_url, slug)
            stats = ((raw.get("lifts") or {}).get("stats")) or {}
            source = "liftie"
        elif key:
            raw = await async_skiapi(self.hass, key, slug)
            stats = (
                ((raw.get("data") or {}).get("lifts") or {}).get("stats")
            ) or {}
            source = "skiapi"
        else:
            return None
        return self._shape_lifts(stats, source)

    def _shape_lifts(self, stats: dict[str, Any], source: str) -> dict[str, Any] | None:
        """Normalize lift stats; total prefers OpenSkiMap's authoritative count."""

        def as_int(key: str) -> int:
            try:
                return int(stats.get(key) or 0)
            except (TypeError, ValueError):
                return 0

        counts = {k: as_int(k) for k in ("open", "hold", "scheduled", "closed")}
        if not any(counts.values()) and "open" not in stats:
            return None
        reported_total = sum(counts.values())
        osm_total = self.area.get("lifts") or 0
        total = osm_total or reported_total
        # Clamp: Liftie's open count can briefly exceed OpenSkiMap's lift total
        # (e.g. a newly added lift OpenSkiMap hasn't mapped yet), which would
        # otherwise report >100% open.
        pct = min(100, round(counts["open"] / total * 100)) if total else None
        return {**counts, "total": total, "percentage": pct, "source": source}

    # --- Enrichment (Wikidata photo/facts + skimap trail map) --------------
    async def _fetch_info(self) -> dict[str, Any] | None:
        """Best-effort static enrichment; never raises (each part is optional).

        Returns the enrichment dict once fetching *completes* — even when the
        resort simply has nothing to enrich (an empty dict is a valid, cacheable
        result). Returns ``None`` if a transient network error stopped it from
        completing, so the coordinator retries on the next poll rather than
        caching an empty result forever. Parse errors (malformed Wikidata) are
        not transient, so they don't force a retry.
        """
        info: dict[str, Any] = {}
        completed = True
        wikidata_id = self.area.get("wd")
        if wikidata_id:
            try:
                item = await async_wikidata_item(self.hass, wikidata_id)
                info.update(self._parse_wikidata(item))
            except SkiResortAuthError as err:
                # A rejection (e.g. Wikimedia 403) is not transient; retrying it
                # every poll would never succeed and, worse, would keep throwing
                # away the trail map that skimap resolved fine. Treat it as final.
                _LOGGER.debug("Wikidata fetch rejected for %s: %s", wikidata_id, err)
            except SkiResortError as err:
                _LOGGER.debug("Wikidata fetch failed for %s: %s", wikidata_id, err)
                completed = False
            except (KeyError, IndexError, TypeError, ValueError) as err:
                _LOGGER.debug("Wikidata parse failed for %s: %s", wikidata_id, err)
        skimap_id = self.area.get("sk")
        if skimap_id is not None:
            try:
                trail_map_url = await async_skimap_trailmap(self.hass, skimap_id)
                if trail_map_url:
                    info["trail_map_url"] = trail_map_url
            except SkiResortError as err:
                _LOGGER.debug("skimap enrichment failed for %s: %s", skimap_id, err)
                completed = False
        return info if completed else None

    # --- NWS weather alerts (optional) ------------------------------------
    async def _fetch_alerts(self, lat: float, lon: float) -> dict[str, Any]:
        """Fetch active NWS alerts for the resort point (US only).

        Alerts are sorted most-significant first (by severity, then urgency) so
        the entities surface the worst active alert's detail when several are in
        effect for one point.
        """
        features = await async_nws_alerts(self.hass, lat, lon)
        alerts = [a for f in features if (a := self._shape_alert(f))]
        alerts.sort(key=alert_rank, reverse=True)
        return {"count": len(alerts), "alerts": alerts}

    @staticmethod
    def _shape_alert(feature: dict[str, Any]) -> dict[str, Any] | None:
        """Normalize one NWS alert feature to the fields the entities expose.

        Keeps the full ``description`` and ``instruction`` narrative so a
        dashboard can show what the alert says and what to do; the compacting
        for the recorder happens in :func:`helpers.alert_attributes`.
        """
        props = (feature or {}).get("properties") or {}
        event = props.get("event")
        if not event:
            return None
        return {
            "event": event,
            "severity": props.get("severity"),
            "certainty": props.get("certainty"),
            "urgency": props.get("urgency"),
            "headline": props.get("headline"),
            "description": props.get("description"),
            "instruction": props.get("instruction"),
            "sender": props.get("senderName"),
            "message_type": props.get("messageType"),
            "area": props.get("areaDesc"),
            "onset": props.get("onset") or props.get("effective"),
            "expires": props.get("expires") or props.get("ends"),
        }

    # --- Avalanche danger (optional) --------------------------------------
    async def _fetch_avalanche(self, lat: float, lon: float) -> dict[str, Any] | None:
        """Dispatch to the avalanche provider for the resort's country.

        avalanche.org covers the US; Avalanche Canada covers Canada. A resort in
        an unsupported country, or in no forecast zone, latches off so we stop
        re-fetching (zone geometry is static — a clean miss won't start matching).
        A transient network error propagates instead (caught upstream), so it
        doesn't latch.
        """
        cc = self.area.get("cc")
        if cc == "US":
            zone = await self._avalanche_us(lat, lon)
        elif cc == "CA":
            zone = await self._avalanche_ca(lat, lon)
        else:
            zone = None
        if zone is None:
            self._av_no_zone = True
            _LOGGER.debug(
                "No avalanche coverage for %s; disabling avalanche polling",
                self.area.get("name"),
            )
        return zone

    async def _avalanche_us(self, lat: float, lon: float) -> dict[str, Any] | None:
        """avalanche.org: match the resort to a forecast zone and shape it.

        Uses a cached/configured center layer when known (smaller payload);
        otherwise fetches the global layer once to auto-detect the center.
        """
        center = self.entry.options.get(CONF_AVALANCHE_CENTER) or self._av_center
        raw = await async_avalanche_map_layer(self.hass, center)
        zone = self._match_zone(raw, lat, lon)
        if zone is None and center:
            # Cached/configured center didn't contain the point — widen to global.
            raw = await async_avalanche_map_layer(self.hass, None)
            zone = self._match_zone(raw, lat, lon)
        if zone is None:
            return None
        props = zone.get("properties") or {}
        self._av_center = props.get("center_id") or self._av_center
        return {
            "level": props.get("danger_level"),
            "rating": props.get("danger"),
            "zone": props.get("name"),
            "center": props.get("center"),
            "expires": props.get("end_date"),
            "advice": props.get("travel_advice"),
            "link": props.get("link"),
            "warning": bool(props.get("warning")),
        }

    async def _avalanche_ca(self, lat: float, lon: float) -> dict[str, Any] | None:
        """Avalanche Canada: match the region polygon, then read its danger.

        The region polygons (``/areas``) are static, so the matched area id is
        cached; only the small ``/metadata`` list is fetched thereafter.
        """
        area_id = self._av_area
        if area_id is None:
            areas = await async_avalanche_ca_areas(self.hass)
            feature = self._match_zone(areas, lat, lon)
            if feature is None:
                return None
            area_id = feature.get("id") or (feature.get("properties") or {}).get("id")
            self._av_area = area_id
        meta = await async_avalanche_ca_metadata(self.hass)
        entry = next(
            (m for m in meta if (m.get("area") or {}).get("id") == area_id), None
        )
        if entry is None:
            return None
        danger = entry.get("highestDanger") or {}
        level, rating = self._ca_danger(danger.get("value"))
        area = entry.get("area") or {}
        return {
            "level": level,
            "rating": rating,
            "zone": area.get("name"),
            "center": (entry.get("owner") or {}).get("display"),
            "expires": None,  # not in the metadata payload
            "advice": None,
            "link": entry.get("url"),
            "warning": False,
        }

    @staticmethod
    def _ca_danger(value: Any) -> tuple[int, str]:
        """Normalize Avalanche Canada's danger value to (level, scale word).

        Handles numeric levels ("1".."5"), rating words, and off-season states
        ("offseason", "spring", "no-rating") which map to "no rating".
        """
        words = {1: "low", 2: "moderate", 3: "considerable", 4: "high", 5: "extreme"}
        try:
            level = int(value)
        except (TypeError, ValueError):
            level = 0
        if level in words:
            return level, words[level]
        text = str(value or "").lower()
        for lvl, word in words.items():
            if word in text:
                return lvl, word
        return -1, "no rating"

    @staticmethod
    def _match_zone(
        raw: dict[str, Any], lat: float, lon: float
    ) -> dict[str, Any] | None:
        """First map-layer feature whose polygon contains (lat, lon)."""
        features: list[dict[str, Any]] = raw.get("features") or []
        for feature in features:
            if point_in_geometry(lon, lat, feature.get("geometry")):
                return feature
        return None

    @staticmethod
    def _parse_wikidata(item: dict[str, Any]) -> dict[str, Any]:
        """Pull the official website and opening year from a Wikidata item."""
        statements = item.get("statements") or {}
        out: dict[str, Any] = {}
        website = statements.get("P856")
        if website:
            out["website"] = website[0]["value"]["content"]
        inception = statements.get("P571")
        if inception:
            time = inception[0]["value"]["content"]["time"]  # "+2010-00-00T..."
            out["opening_year"] = int(time[1:5])
        return out
