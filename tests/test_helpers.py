"""Tests for pure helpers."""

from __future__ import annotations

from datetime import date

import pytest

from custom_components.ski_resort.helpers import (
    cm_to_display,
    condition_from_wmo,
    day_start_iso,
    kuchera_ratio,
    kuchera_snow_by_day,
    kuchera_snow_next_hours,
    local_now_marker,
    m_to_depth_display,
    m_to_elev_display,
    mm_to_display,
    parse_snow_date,
    parse_snow_forecast,
    point_in_geometry,
    snow_forecast_slug,
    sum_next_hours,
    value_at_hour,
)


@pytest.mark.parametrize(
    ("code", "expected"),
    [(0, "sunny"), (2, "partlycloudy"), (73, "snowy"), (95, "lightning"),
     (65, "pouring"), (999, None), (None, None), (True, None)],
)
def test_condition_from_wmo(code, expected):
    assert condition_from_wmo(code) == expected


def test_cm_to_display():
    assert cm_to_display(25.4, imperial=True) == 10.0
    assert cm_to_display(10.0, imperial=False) == 10.0
    assert cm_to_display(None, imperial=True) is None


def test_depth_and_elev_display():
    assert m_to_depth_display(1.0, imperial=False) == 100.0
    assert m_to_depth_display(2.54, imperial=True) == 100.0  # 254cm/2.54
    assert m_to_elev_display(3048, imperial=True) == 10000
    assert m_to_elev_display(1000, imperial=False) == 1000
    assert m_to_elev_display(None, imperial=True) is None


def test_parse_snow_forecast():
    html = (
        '<table class="snow-depths-table__table"><tbody>'
        "<tr><th>Top snow depth:</th><td>49&thinsp;cm</td></tr>"
        "<tr><th>Bottom snow depth:</th><td>—</td></tr>"
        "<tr><th>Fresh snowfall depth:</th><td>19 in</td></tr>"  # served inches
        "<tr><th>Last snowfall:</th><td>8 Oct 2026</td></tr>"
        "</tbody></table>"
    )
    out = parse_snow_forecast(html)
    assert out["top"] == 49.0  # cm
    assert out["base"] is None  # "—" -> no value
    assert out["fresh"] == round(19 * 2.54, 1)  # inches normalised to cm
    assert out["last_snow"] == "8 Oct 2026"
    # No table / junk degrades to all-None, never raises.
    assert parse_snow_forecast("<html>nothing here</html>") == {
        "top": None, "base": None, "fresh": None, "last_snow": None,
    }


def test_day_start_iso():
    # Bare date + resort offset -> local-midnight ISO datetime (issue #9).
    assert day_start_iso("2026-10-23", -25200) == "2026-10-23T00:00:00-07:00"
    assert day_start_iso("2026-10-23", 3600) == "2026-10-23T00:00:00+01:00"
    assert day_start_iso("2026-10-23", 0) == "2026-10-23T00:00:00+00:00"
    # Missing offset or unusable input -> None so the caller can fall back.
    assert day_start_iso("2026-10-23", None) is None
    assert day_start_iso("2026-10-23", True) is None  # bool is not an offset
    assert day_start_iso("not-a-date", -25200) is None
    assert day_start_iso(None, -25200) is None


def test_snow_forecast_slug():
    assert snow_forecast_slug("Vail") == "Vail"
    assert snow_forecast_slug("Beaver Creek") == "Beaver-Creek"
    assert snow_forecast_slug("Sölden") == "Solden"  # diacritics folded
    assert snow_forecast_slug("Jackson Hole!") == "Jackson-Hole"  # punctuation dropped
    assert snow_forecast_slug("") is None
    assert snow_forecast_slug(None) is None
    assert snow_forecast_slug("—") is None  # nothing usable


def test_parse_snow_date():
    assert parse_snow_date("25 Jan 2026") == date(2026, 1, 25)
    assert parse_snow_date("") is None
    assert parse_snow_date("junk") is None


def test_kuchera_ratio():
    # ~271.16K hinge (~12:1); colder rises, warmer falls toward wet snow, floor 5.
    # (Celsius->K via +273.15 as Kuchera uses, so -2C lands at 12.01, not exactly 12.)
    assert kuchera_ratio(-2) == pytest.approx(12.01)
    assert kuchera_ratio(-10) == pytest.approx(20.01)
    assert kuchera_ratio(0) == pytest.approx(8.02)
    assert kuchera_ratio(5) == 5.0  # floored
    assert kuchera_ratio(None) is None
    assert kuchera_ratio(True) is None  # bool is not a temperature


def test_kuchera_snow_next_hours():
    times = [f"2026-01-25T{h:02d}:00" for h in range(6)]
    snow = [1.0] * 6                      # model says snowing every hour
    precip = [0.5] * 6                    # 0.5 mm/h liquid
    temp = [-5.0] * 6                     # ratio 15:1 -> 0.5*15/10 = 0.75 cm/h
    assert kuchera_snow_next_hours(times, snow, precip, temp, 6) == 4.5
    # Rain hours (snowfall == 0) contribute nothing even with liquid.
    assert kuchera_snow_next_hours(times, [0.0]*6, precip, temp, 6) == 0.0
    # No temperature -> fall back to the model's snowfall sum (baseline).
    assert kuchera_snow_next_hours(times, snow, precip, [], 6) == 6.0
    # Snow hour with no liquid value contributes nothing.
    assert kuchera_snow_next_hours(times, snow, [None]*6, temp, 6) == 0.0
    assert kuchera_snow_next_hours([], [], [], [], 6) is None


def test_kuchera_snow_by_day():
    times = [f"2026-01-25T{h:02d}:00" for h in range(3)] + \
            [f"2026-01-26T{h:02d}:00" for h in range(2)]
    snow = [1.0, 1.0, 0.0, 1.0, 1.0]     # one rain hour on day 1
    precip = [0.5, 0.5, 0.5, 0.5, 0.5]
    temp = [-5.0] * 5                     # ratio 15 -> 0.75 cm per snow hour
    out = kuchera_snow_by_day(times, snow, precip, temp)
    assert out == {"2026-01-25": 1.5, "2026-01-26": 1.5}  # 2 snow hours each
    assert kuchera_snow_by_day([], [], [], []) == {}


def test_sum_next_hours():
    assert sum_next_hours(list(range(24)), [1.0] * 24, 24) == 24.0
    assert sum_next_hours([], [], 24) is None
    assert sum_next_hours([1], [None, None], 24) is None
    assert sum_next_hours([1, 2, 3], [1.0, 2.0, 3.0], 2) == 3.0


def test_sum_next_hours_starts_at_current_hour():
    # Open-Meteo hourly arrays begin at 00:00; snow only falls in hours 0..5.
    times = [f"2026-01-25T{h:02d}:00" for h in range(24)]
    values = [1.0] * 6 + [0.0] * 18
    # At midnight the next 24h captures all of it...
    assert sum_next_hours(times, values, 24, now="2026-01-25T00:00") == 6.0
    # ...but by 06:00 the morning snow is in the past, so "next 24h" sees none.
    assert sum_next_hours(times, values, 24, now="2026-01-25T06:00") == 0.0
    # Unknown "now" (missing offset) falls back to the start of the array.
    assert sum_next_hours(times, values, 24) == 6.0


def test_value_at_hour():
    times = [f"2026-01-25T{h:02d}:00" for h in range(24)]
    depths = [float(h) for h in range(24)]
    assert value_at_hour(times, depths, now="2026-01-25T09:00") == 9.0
    assert value_at_hour(times, depths) == 0.0  # fallback: start of array
    assert value_at_hour([], [], now="2026-01-25T09:00") is None
    assert value_at_hour(times, [None] * 24, now="2026-01-25T09:00") is None


def test_point_in_geometry():
    poly = {"type": "Polygon", "coordinates": [
        [[-107, 39], [-106, 39], [-106, 40], [-107, 40], [-107, 39]]
    ]}
    assert point_in_geometry(-106.35, 39.6, poly) is True   # Vail
    assert point_in_geometry(-108.0, 39.6, poly) is False   # west of the box
    multi = {"type": "MultiPolygon", "coordinates": [
        [[[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]]
    ]}
    assert point_in_geometry(0, 0, multi) is True
    assert point_in_geometry(5, 5, multi) is False
    # Non-polygon / junk geometry never matches.
    assert point_in_geometry(0, 0, {"type": "Point", "coordinates": [0, 0]}) is False
    assert point_in_geometry(0, 0, None) is False


def test_local_now_marker():
    from datetime import UTC, datetime

    now = datetime(2026, 1, 25, 22, 30, tzinfo=UTC)
    # UTC-7 (Denver, MST) -> 15:00 local, truncated to the top of the hour.
    assert local_now_marker(now, -7 * 3600) == "2026-01-25T15:00"
    assert local_now_marker(now, None) is None
    assert local_now_marker(now, True) is None  # bool is not a usable offset


def test_resolve_webcam_url():
    from custom_components.ski_resort.helpers import resolve_webcam_url

    assert resolve_webcam_url("https://opensnow.com/location/vail/cams/3380") == \
        "https://cams.opensnow.com/latest/3380/720.webp"
    # direct URLs pass through unchanged
    assert resolve_webcam_url("https://cam.example/x.jpg") == "https://cam.example/x.jpg"
    assert resolve_webcam_url("") == ""


def test_alert_rank_orders_by_severity_then_urgency():
    from custom_components.ski_resort.helpers import alert_rank

    extreme = {"severity": "Extreme", "urgency": "Immediate"}
    severe = {"severity": "Severe", "urgency": "Expected"}
    minor = {"severity": "Minor", "urgency": "Future"}
    unknown = {"severity": "Bogus", "urgency": None}
    ranked = sorted([minor, extreme, unknown, severe], key=alert_rank, reverse=True)
    assert [a["severity"] for a in ranked] == ["Extreme", "Severe", "Minor", "Bogus"]
    # Same severity -> urgency breaks the tie.
    a = {"severity": "Severe", "urgency": "Immediate"}
    b = {"severity": "Severe", "urgency": "Past"}
    assert alert_rank(a) > alert_rank(b)


def test_alert_attributes_surfaces_top_and_compacts_list():
    from custom_components.ski_resort.helpers import alert_attributes

    bundle = {
        "count": 2,
        "alerts": [
            {"event": "Blizzard Warning", "severity": "Extreme", "urgency": "Immediate",
             "certainty": "Observed", "headline": "Blizzard now",
             "description": "A long narrative.", "instruction": "Stay home.",
             "sender": "NWS", "area": "Eagle County", "message_type": "Alert",
             "onset": "t0", "expires": "t1"},
            {"event": "Wind Advisory", "severity": "Minor", "urgency": "Expected",
             "description": "Windy.", "instruction": "Secure objects.",
             "headline": "Wind", "onset": "t2", "expires": "t3"},
        ],
    }
    attrs = alert_attributes(bundle)
    # Top alert is surfaced in full, including the verbose text.
    assert attrs["event"] == "Blizzard Warning"
    assert attrs["description"] == "A long narrative."
    assert attrs["instruction"] == "Stay home."
    assert attrs["certainty"] == "Observed"
    assert attrs["message_type"] == "Alert"
    assert attrs["count"] == 2
    # Every alert is listed compactly, with no verbose text in the list items.
    assert len(attrs["alerts"]) == 2
    assert attrs["alerts"][1]["event"] == "Wind Advisory"
    assert "description" not in attrs["alerts"][0]
    assert "instruction" not in attrs["alerts"][0]


def test_alert_attributes_handles_empty_and_none():
    from custom_components.ski_resort.helpers import alert_attributes

    assert alert_attributes(None) is None
    # Queried OK but nothing active -> a valid, empty-list payload.
    empty = alert_attributes({"count": 0, "alerts": []})
    assert empty["count"] == 0
    assert empty["event"] is None
    assert empty["alerts"] == []


def test_mm_to_display():
    # Imperial: mm -> inches, 2 dp (rain is small; 1 dp would erase it).
    assert mm_to_display(12.0, imperial=True) == 0.47
    assert mm_to_display(4.8, imperial=True) == 0.19
    # Metric: mm as-is, 1 dp.
    assert mm_to_display(12.0, imperial=False) == 12.0
    assert mm_to_display(None, imperial=True) is None
