"""Which day the forecast is about.

At 00:13 on 2026-09-04 POLICY 3 raised both stops to 57.0 for "99% daylight
cloud". That was the 5th's forecast: `tomorrow` was the calendar day after
the instant, and fourteen minutes past midnight the calendar had already
turned. The 6:59 pm plan the same night had read the 4th at 38% and held.

The day the night in progress is charging for is the day the sun next comes
up on, which is what these tests pin: before midnight it is tomorrow, after
midnight it is today, and in daylight it is tomorrow again.
"""

from datetime import datetime, timedelta

import pytest

import history
import policy
import sun
import weather

# The forecast that produced the fault: a fair Friday, then a storm on
# Saturday. Cloud per local day, and the site's own hours of daylight.
CLOUD = {"2026-09-03": 10, "2026-09-04": 38, "2026-09-05": 99}
DAYLIGHT_HOURS = range(7, 19)


@pytest.fixture
def forecast(monkeypatch):
    """Three days of hourly rows, in the shape Open-Meteo returns them."""
    time, cloud, radiation, temp = [], [], [], []
    for day, pct in CLOUD.items():
        for hour in range(24):
            time.append(f"{day}T{hour:02d}:00")
            cloud.append(pct)
            # Thick cloud, so the sun falls with it: the 10% day is a clear
            # one and the 99% day delivers about a third of it.
            radiation.append(650.0 * (1 - 0.7 * pct / 100.0)
                             if hour in DAYLIGHT_HOURS else 0.0)
            temp.append(24.0)
    data = {"hourly": {"time": time, "cloud_cover": cloud,
                       "shortwave_radiation": radiation,
                       "temperature_2m": temp}}
    monkeypatch.setattr(weather, "fetch", lambda *a, **k: data)
    return data


def ts_at(cfg, day, hour, minute=0):
    return int(datetime.strptime(day, "%Y-%m-%d")
               .replace(hour=hour, minute=minute,
                        tzinfo=history.tzinfo(cfg)).timestamp())


def facts_at(cfg, now):
    """What agent.gather puts in front of POLICY 3, for one instant."""
    wx = weather.summary(cfg, now=now)
    return {"now": now,
            "next_daylight_cloud": weather.cloud_of(wx.get("next_daylight")),
            "next_daylight_sun_pct": weather.sun_of(wx.get("next_daylight")),
            "next_daylight_date": wx.get("next_daylight_date"),
            "next_daylight_label": wx.get("next_daylight_label"),
            "sunrise_ts": wx.get("next_sunrise_ts"),
            "sunset_ts": wx.get("sunset_ts"),
            "thresholds": {"mep_start": 52.0, "mep_stop": 54.5,
                           "kub_start": 52.0, "kub_stop": 54.5}}


# --- the day the forecast is about ------------------------------------------

def test_the_evening_and_the_small_hours_are_the_same_night(cfg, forecast):
    """19:00 on the 3rd and 00:13 on the 4th are one night, and the day they
    are charging for is the 4th at both."""
    evening = weather.summary(cfg, now=ts_at(cfg, "2026-09-03", 19, 0))
    small_hours = weather.summary(cfg, now=ts_at(cfg, "2026-09-04", 0, 13))
    assert evening["next_daylight_date"] == "2026-09-04"
    assert small_hours["next_daylight_date"] == "2026-09-04"
    assert (weather.cloud_of(evening["next_daylight"])
            == weather.cloud_of(small_hours["next_daylight"]) == 38)


def test_a_daytime_forecast_is_tomorrows(cfg, forecast):
    """Once the sun is up, the next sunrise is tomorrow's."""
    wx = weather.summary(cfg, now=ts_at(cfg, "2026-09-04", 14, 0))
    assert wx["next_daylight_date"] == "2026-09-05"
    assert weather.cloud_of(wx["next_daylight"]) == 99


def test_the_day_is_named_where_it_is_quoted(cfg, forecast):
    wx = weather.summary(cfg, now=ts_at(cfg, "2026-09-04", 0, 13))
    assert wx["next_daylight_label"] == "Fri Sep 4"


def test_next_daylight_is_the_date_of_the_next_sunrise(cfg, forecast):
    """The rule stated once, against the sun itself, every hour of two days."""
    start = ts_at(cfg, "2026-09-03", 0, 0)
    for step in range(0, 48):
        now = start + step * 3600
        wx = weather.summary(cfg, now=now)
        assert wx["next_daylight_date"] == history.local_day(
            sun.next_sunrise(cfg, now), cfg), history.stamp(now, cfg)


def test_tomorrow_is_still_readable_for_one_release(cfg, forecast):
    wx = weather.summary(cfg, now=ts_at(cfg, "2026-09-04", 0, 13))
    assert wx["tomorrow"] is wx["next_daylight"]


# --- POLICY 3 on that forecast ----------------------------------------------

def test_the_storm_rule_reads_one_forecast_all_night(cfg, forecast):
    """The bug, as a test: at 6:59 pm the rule held on the 4th's 38%, and at
    12:13 am it raised both stops to 57.0 on the 5th's 99%. Both instants
    are the same night and must read the same day."""
    evening = policy.storm_stop(cfg, facts_at(cfg, ts_at(cfg, "2026-09-03", 18, 59)))
    small_hours = policy.storm_stop(cfg, facts_at(cfg, ts_at(cfg, "2026-09-04", 0, 13)))
    assert evening["day"] == small_hours["day"] == "next daylight (Fri Sep 4)"
    assert not evening["fires"] and not small_hours["fires"]
    assert ("forecast sun 80% of a clear day (38% cloud) > 50%"
            in small_hours["detail"])


def test_the_storm_rule_fires_on_the_night_before_the_storm(cfg, forecast):
    """The same 99% forecast, read from the night it actually belongs to."""
    r = policy.storm_stop(cfg, facts_at(cfg, ts_at(cfg, "2026-09-04", 20, 0)))
    assert r["fires"] and r["day"] == "next daylight (Sat Sep 5)"
    assert r["proposal"]["mep_stop"] == 57.0 and r["proposal"]["kub_stop"] == 57.0


def test_a_daytime_evaluation_is_held_and_still_names_tomorrow(cfg, forecast):
    """Held until sunset, as a stop for tonight must be - and saying which
    day's forecast it was looking at when it held."""
    r = policy.storm_stop(cfg, facts_at(cfg, ts_at(cfg, "2026-09-04", 14, 0)))
    assert not r["fires"] and r["held"]
    assert r["day"] == "next daylight (Sat Sep 5)"
    assert r["detail"].startswith(
        "next daylight (Sat Sep 5) forecast sun 33% of a clear day "
        "(99% cloud);")


# --- how much sun, not how much cloud ---------------------------------------
#
# 2026-11-21, 4:12 am: both stops raised to 57.0 on 89% daylight cloud. The
# cloud was mid and high, and the same forecast gave the day 3,908 Wh/m2,
# which is a clear day. Sunday the 22nd was 82% cloud, all of it low, and
# 1,619 Wh/m2. The numbers below are the ones Open-Meteo returned.

NOV = {"2026-11-21": (63, 3908.0), "2026-11-22": (82, 1619.0)}


@pytest.fixture
def november(monkeypatch):
    """Two days of hourly rows whose daily sun is the live forecast's."""
    time, cloud, radiation, temp = [], [], [], []
    for day, (pct, wh) in NOV.items():
        for hour in range(24):
            time.append(f"{day}T{hour:02d}:00")
            cloud.append(pct)
            # Sun in the rows stamped 07:00 to 17:00, eleven of them.
            radiation.append(wh / 11 if 7 <= hour <= 17 else 0.0)
            temp.append(18.0)
    data = {"hourly": {"time": time, "cloud_cover": cloud,
                       "shortwave_radiation": radiation,
                       "temperature_2m": temp}}
    monkeypatch.setattr(weather, "fetch", lambda *a, **k: data)
    return data


def test_a_clear_day_is_what_the_geometry_says(cfg):
    """Haurwitz at this latitude: about 3.9 kWh/m2 in late November, and more
    than twice that at midsummer."""
    assert 3700 < sun.clear_sky(cfg, "2026-11-21") < 4000
    assert 8300 < sun.clear_sky(cfg, "2026-06-21") < 8900
    assert sun.clear_sky(cfg, "2026-12-21") < sun.clear_sky(cfg, "2026-11-21")


def test_high_cloud_is_a_lot_of_cloud_and_all_of_the_sun(cfg, november):
    wx = weather.summary(cfg, now=ts_at(cfg, "2026-11-21", 4, 12))
    day = wx["next_daylight"]
    assert wx["next_daylight_date"] == "2026-11-21"
    assert weather.cloud_of(day) == 63
    assert 98 <= weather.sun_of(day) <= 104


def test_low_cloud_takes_the_sun_with_it(cfg, november):
    wx = weather.summary(cfg, now=ts_at(cfg, "2026-11-21", 20, 0))
    assert wx["next_daylight_date"] == "2026-11-22"
    assert 40 <= weather.sun_of(wx["next_daylight"]) <= 44


def test_a_day_already_under_way_has_no_sun_fraction(cfg, november):
    """At noon the morning is not in the rows, and half a day's sun over a
    whole clear day is not a forecast of anything."""
    wx = weather.summary(cfg, now=ts_at(cfg, "2026-11-21", 12, 0))
    assert weather.sun_of(wx["today"]) is None
    assert weather.sun_of(wx["next_daylight"]) is not None


def test_the_sunny_saturday_does_not_raise_the_stops(cfg, november):
    """The fault, as a test: 4:12 am on the 21st, before a full day of sun."""
    r = policy.storm_stop(cfg, facts_at(cfg, ts_at(cfg, "2026-11-21", 4, 12)))
    assert not r["fires"] and r["day"] == "next daylight (Sat Nov 21)"
    assert "of a clear day (63% cloud) > 50%" in r["detail"]


def test_the_grey_sunday_does(cfg, november):
    r = policy.storm_stop(cfg, facts_at(cfg, ts_at(cfg, "2026-11-21", 20, 0)))
    assert r["fires"] and r["day"] == "next daylight (Sun Nov 22)"
    assert "(82% cloud) ≤ 50%" in r["detail"]
    assert r["proposal"]["mep_stop"] == 57.0 and r["proposal"]["kub_stop"] == 57.0
