"""Three-zone power time of rides: thresholds from the cycling store, one details read per ride, a call cap."""

import asyncio
from datetime import date

import pytest

from pace import cyclingzones as cz
from pace import ridebands
from pace.api import ApiError
from pace.cache import Cache, CacheTracker

TODAY = date(2026, 12, 13)
KEYS = ["directTimestamp", "directPower"]


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setattr("pace.config.PACE_HOME", tmp_path)
    monkeypatch.setattr("pace.config.CACHE_DB", tmp_path / "cache.db")


def details(*parts):
    rows, t = [], 0
    for seconds, power in parts:
        for _ in range(seconds):
            rows.append({"metrics": [1_700_000_000_000 + t * 1000, power]})
            t += 1
    return {"metricDescriptors": [{"key": k, "metricsIndex": i} for i, k in enumerate(KEYS)], "activityDetailMetrics": rows}


def row(rid, day, power=200.0, kind="road_biking"):
    return {"activityId": rid, "startTimeLocal": f"{day} 09:00:00", "activityType": {"typeKey": kind},
            "avgPower": power, "duration": 3600, "elapsedDuration": 3600}


@pytest.fixture
def garmin(monkeypatch):
    state = {"calls": [], "details": {}, "errors": {}}

    async def safe_call(method, *args, **kwargs):
        state["calls"].append((method, args, kwargs))
        if args[0] in state["errors"]:
            return False, None, state["errors"][args[0]]
        return True, state["details"][args[0]], None

    monkeypatch.setattr("pace.commands._helpers.safe_call", safe_call)
    return state


def thresholds(lt1=190, cp=257):
    with cz.transaction() as data:
        cz.add_record(data, {"date": "2026-12-01", "source": "lab", "lt1": {"hr": None, "power_w": lt1},
                             "lt2": {"hr": None, "power_w": cp}}, today=TODAY)


def bands(rows, **kw):
    cache = Cache()
    try:
        return asyncio.run(ridebands.ride_bands(rows, today=TODAY, cache=cache, tracker=CacheTracker(), refresh=False, **kw))
    finally:
        cache.close()


def test_without_thresholds_nothing_is_read(garmin) -> None:
    out = bands([row(1, "2026-12-10"), row(2, "2026-12-11", power=None)])
    assert out == {"thresholds": None, "bands": {}, "missing": [1]} and garmin["calls"] == []


def test_bands_per_ride_newest_first_with_a_cap_and_the_cache(garmin) -> None:
    thresholds()
    garmin["details"] = {1: details((600, 150), (300, 200)), 2: details((300, 300)), 3: details((60, 100))}
    garmin["errors"][3] = ApiError("network", "down", None)
    rows = [row(1, "2026-12-08"), row(2, "2026-12-10"), row(3, "2026-12-09"), row(4, "2026-12-11", power=None),
            row(5, "2026-12-11", kind="running")]
    out = bands(rows, max_calls=2)
    assert out["thresholds"] == {"lt1_w": 190, "cp_w": 257}
    assert out["bands"] == {2: {"below_lt1": 0, "lt1_cp": 0, "above_cp": 300}} and out["missing"] == [3, 1]
    assert [c[1][0] for c in garmin["calls"]] == [2, 3] and garmin["calls"][0][2] == {"maxchart": 7200}
    garmin["errors"].clear()
    garmin["calls"].clear()
    out = bands(rows, max_calls=None)
    assert out["bands"][1] == {"below_lt1": 600, "lt1_cp": 300, "above_cp": 0} and out["missing"] == []
    assert sorted(c[1][0] for c in garmin["calls"]) == [1, 3]              # ride 2 came from the cache
    assert bands(rows, max_calls=0)["missing"] == [] and len(garmin["calls"]) == 2


def test_a_throttled_or_unreachable_garmin_stops_further_calls(garmin) -> None:
    thresholds()
    garmin["details"] = {1: details((60, 100)), 2: details((60, 100)), 3: details((60, 100))}
    garmin["errors"][3] = ApiError("rate_limited", "429", 429)
    out = bands([row(1, "2026-12-08"), row(2, "2026-12-09"), row(3, "2026-12-10")], max_calls=None)
    assert out["missing"] == [3, 2, 1] and [c[1][0] for c in garmin["calls"]] == [3]
