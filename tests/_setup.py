"""Shared setup helper for the Ski Resort test suite."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ski_resort.const import (
    CONF_AREA,
    CONF_NAME,
    CONF_OPENSKIMAP_ID,
    CONF_UNITS,
    DOMAIN,
    UNIT_IMPERIAL,
)

AREA = {
    "id": "vailid", "name": "Vail", "country": "United States",
    "region": "Colorado", "cc": "US", "lat": 39.6, "lon": -106.35,
    "status": "operating", "lifts": 32,
    "liftTypes": {"chair_lift": 20, "gondola": 2},
    "runs": 241, "runKm": 204.9, "byDiff": {"easy": 45, "advanced": 110},
    "snowKm": 0.0, "vMin": 2451.7, "vMax": 3516.7,
    "web": "https://www.vail.com", "wd": "Q14685139", "sk": 507,
    "poly": True, "nordic": False,
}

WIKIDATA = {"statements": {
    "P18": [{"value": {"content": "Vail.jpg"}}],
    "P856": [{"value": {"content": "https://www.vail.com"}}],
    "P571": [{"value": {"content": {"time": "+1962-00-00T00:00:00Z"}}}],
}}
TRAIL_MAP_URL = "https://files.skimap.org/trailmap507"

OPEN_METEO = {
    "utc_offset_seconds": -25200,  # MST (UTC-7); Open-Meteo timezone=auto
    "current": {
        "temperature_2m": -5.0, "apparent_temperature": -12.0,
        "relative_humidity_2m": 80, "weather_code": 73,
        "wind_speed_10m": 12.0, "wind_gusts_10m": 25.0, "snowfall": 0.7,
    },
    "hourly": {
        # 48h over two local days so the per-day Kuchera snowfall is exercised.
        "time": [f"2026-01-25T{h:02d}:00" for h in range(24)]
        + [f"2026-01-26T{h:02d}:00" for h in range(24)],
        "snowfall": [1.0] * 48,
        "precipitation": [0.5] * 48,  # mm/h -> 12 mm over 24h
        "temperature_2m": [-5.0] * 48,  # Kuchera ratio 15:1 -> 0.5mm*15/10 = 0.75cm/h
        "snow_depth": [1.2] * 48,
        "freezing_level_height": [2500.0] * 48,
    },
    "daily": {
        "time": ["2026-01-25", "2026-01-26"],
        "weather_code": [73, 3],
        "temperature_2m_max": [-2.0, -1.0],
        "temperature_2m_min": [-8.0, -7.0],
        "apparent_temperature_max": [-9.0, -8.0],
        "apparent_temperature_min": [-15.0, -14.0],
        "snowfall_sum": [12.0, 3.0],
        "precipitation_sum": [8.0, 2.0],
        "wind_speed_10m_max": [20.0, 15.0],
        "wind_gusts_10m_max": [40.0, 30.0],
        "sunrise": ["2026-01-25T07:20", "2026-01-26T07:19"],
        "sunset": ["2026-01-25T17:00", "2026-01-26T17:01"],
    },
}
LIFTIE = {"lifts": {"stats": {
    "open": 10, "hold": 1, "scheduled": 2, "closed": 3,
    "percentage": {"open": 63},
}}}
SKIAPI = {"data": {"lifts": {"stats": {
    "open": 10, "hold": 1, "scheduled": 2, "closed": 3,
    "percentage": {"open": 63},
}}}}
# Parsed snow-forecast.com depths (cm) as async_snow_forecast returns them;
# the coordinator converts to display units. 210.82/101.6/12.7 cm = 83/40/5 in.
SNOW = {
    "top": 210.82, "base": 101.6, "fresh": 12.7, "last_snow": "25 Jan 2026",
}
ALERTS = [
    {"properties": {
        "event": "Winter Storm Warning", "severity": "Severe", "urgency": "Expected",
        "certainty": "Likely", "messageType": "Alert",
        "headline": "Winter Storm Warning until 6 PM MST", "areaDesc": "Eagle County",
        "description": "Heavy snow expected. Total accumulations 12 to 18 inches.",
        "instruction": "Travel could be very difficult. Avoid travel if possible.",
        "senderName": "NWS Grand Junction CO",
        "onset": "2026-01-25T00:00:00-07:00", "expires": "2026-01-25T18:00:00-07:00",
    }}
]
# A Canadian ski area (for the Avalanche Canada path).
AREA_CA = {**AREA, "id": "banffid", "name": "Sunshine Village", "country": "Canada",
           "region": "Alberta", "cc": "CA", "lat": 51.0, "lon": -116.0}
# Avalanche Canada region polygons + metadata (joined by area id).
AVALANCHE_CA_AREAS = {
    "type": "FeatureCollection",
    "features": [{
        "type": "Feature", "id": "ca-area-1",
        "geometry": {"type": "MultiPolygon", "coordinates": [
            [[[-117, 50], [-115, 50], [-115, 52], [-117, 52], [-117, 50]]]
        ]},
        "properties": {"id": "ca-area-1"},
    }],
}
AVALANCHE_CA_META = [{
    "area": {"id": "ca-area-1", "name": "Banff Yoho Kootenay"},
    "highestDanger": {"value": "3", "display": "Considerable", "colour": "orange"},
    "owner": {"display": "Parks Canada"},
    "url": "https://avalanche.ca/forecasts/x",
}]

# A single zone polygon that contains Vail (lat 39.6, lon -106.35).
AVALANCHE = {
    "type": "FeatureCollection",
    "features": [{
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [
            [[-107, 39], [-106, 39], [-106, 40], [-107, 40], [-107, 39]]
        ]},
        "properties": {
            "name": "Vail & Summit County", "center": "Colorado Avalanche Information Center",
            "center_id": "CAIC", "danger_level": 3, "danger": "considerable",
            "color": "#ffa500", "start_date": "2026-01-25T06:00:00",
            "end_date": "2026-01-26T06:00:00",
            "travel_advice": "Dangerous avalanche conditions.",
            "link": "https://avalanche.state.co.us/x", "warning": None,
        },
    }],
}


async def setup_area(hass: HomeAssistant, options=None, *, om=OPEN_METEO,
                     liftie=LIFTIE, skiapi=SKIAPI, snow=SNOW, area=None,
                     om_error=None, lifts_error=None,
                     wikidata=WIKIDATA, trail_map=TRAIL_MAP_URL, info_error=None,
                     alerts=ALERTS, avalanche=AVALANCHE,
                     avalanche_ca_areas=AVALANCHE_CA_AREAS,
                     avalanche_ca_meta=AVALANCHE_CA_META):
    """Set up a ski-area entry with all api calls mocked; return (entry, mocks)."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="vailid",
        title="Vail",
        data={CONF_OPENSKIMAP_ID: "vailid", CONF_NAME: "Vail",
              CONF_AREA: area or AREA},
        options={CONF_UNITS: UNIT_IMPERIAL, **(options or {})},
    )
    entry.add_to_hass(hass)
    with patch("custom_components.ski_resort.coordinator.async_open_meteo",
               new=AsyncMock(return_value=om, side_effect=om_error)) as m_om, \
         patch("custom_components.ski_resort.coordinator.async_liftie",
               new=AsyncMock(return_value=liftie, side_effect=lifts_error)) as m_l, \
         patch("custom_components.ski_resort.coordinator.async_skiapi",
               new=AsyncMock(return_value=skiapi, side_effect=lifts_error)) as m_s, \
         patch("custom_components.ski_resort.coordinator.async_snow_forecast",
               new=AsyncMock(return_value=snow)) as m_snow, \
         patch("custom_components.ski_resort.coordinator.async_wikidata_item",
               new=AsyncMock(return_value=wikidata, side_effect=info_error)) as m_wd, \
         patch("custom_components.ski_resort.coordinator.async_skimap_trailmap",
               new=AsyncMock(return_value=trail_map, side_effect=info_error)) as m_tm, \
         patch("custom_components.ski_resort.coordinator.async_nws_alerts",
               new=AsyncMock(return_value=alerts)) as m_al, \
         patch("custom_components.ski_resort.coordinator.async_avalanche_map_layer",
               new=AsyncMock(return_value=avalanche)) as m_av, \
         patch("custom_components.ski_resort.coordinator.async_avalanche_ca_areas",
               new=AsyncMock(return_value=avalanche_ca_areas)) as m_caa, \
         patch("custom_components.ski_resort.coordinator.async_avalanche_ca_metadata",
               new=AsyncMock(return_value=avalanche_ca_meta)) as m_cam:
        mocks = {"om": m_om, "liftie": m_l, "skiapi": m_s, "snow": m_snow,
                 "wikidata": m_wd, "trail_map": m_tm, "alerts": m_al,
                 "avalanche": m_av, "avalanche_ca_areas": m_caa,
                 "avalanche_ca_meta": m_cam}
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry, mocks
