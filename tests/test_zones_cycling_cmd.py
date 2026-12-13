"""`pace zones --sport cycling`: the estimate orchestrator (methods doc section 12) and the commands (Garmin faked)."""

import asyncio
import json
from datetime import date, timedelta

import pytest
from typer.testing import CliRunner

from pace import cyclingzones as cz
from pace import zones
from pace.api import ApiError
from pace.cli import app
from pace.commands import zones as ze
from pace.commands import zones_cycling as zc
from pace.envelope import PaceError

runner = CliRunner()
TODAY = date.today()
HR_PATH, POWER_PATH = "/biometric-service/heartRateZones", zc.GARMIN_POWER_PATH
KEYS = ["directTimestamp", "directPower", "directHeartRate", "directBikeCadence"]


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setattr("pace.config.PACE_HOME", tmp_path)
    monkeypatch.setattr("pace.config.CACHE_DB", tmp_path / "cache.db")
    monkeypatch.setattr("pace.config.CONFIG_FILE", tmp_path / "config.toml")
    from pace.config import load_config
    load_config.cache_clear()
    yield tmp_path
    load_config.cache_clear()


def day(n: int) -> str:
    return (TODAY - timedelta(days=n)).isoformat()


def details(*parts, hr=None):
    """get_activity_details payload at 1 Hz from (seconds, power) parts; a 60 s pause separates the parts when
    `hr` is None (best-effort rides), else the parts are contiguous and hr(t) gives the HR."""
    rows, t = [], 0
    for seconds, power in parts:
        for _ in range(seconds):
            rows.append({"metrics": [1_700_000_000_000 + t * 1000, power, hr(t) if hr else None, 85]})
            t += 1
        if hr is None:
            t += 60
    return {"metricDescriptors": [{"key": k, "metricsIndex": i} for i, k in enumerate(KEYS)], "activityDetailMetrics": rows}


def efforts(p180, p420, p720):
    return details((720, p720), (420, p420), (180, p180))


def steady(powers, line=lambda p: 80 + 0.30 * p):
    spans, t = [], 600
    for p in powers:
        spans.append((t, t + 360, p))
        t += 360
    return details((600, 100), *[(360, p) for p in powers],
                   hr=lambda t: next((line(p) for a, b, p in spans if a <= t < b), 100))


def long_steady(power, hr1, hr2, seconds=3600):
    half = 900 + seconds // 2
    return details((900, 100), (seconds, power), hr=lambda t: hr1 if t < half else hr2)


def row(rid, days_ago, *, kind="road_biking", dur=5400, power=180.0, hr=135.0, curve=(None, None, None), **kw):
    r = {"activityId": rid, "startTimeLocal": f"{day(days_ago)} 09:00:00", "startTimeGMT": f"{day(days_ago)} 08:00:00",
         "activityType": {"typeKey": kind}, "duration": dur, "elapsedDuration": dur, "avgPower": power, "averageHR": hr, **kw}
    for key, v in zip(("maxAvgPower_120", "maxAvgPower_300", "maxAvgPower_600"), curve, strict=True):
        if v is not None:
            r[key] = v
    return {k: v for k, v in r.items() if v is not None}


STRAP = {"metadataDTO": {"sensors": [{"antplusDeviceType": "HEART_RATE"}, {"antplusDeviceType": "BIKE_POWER"}]}}


class FakeFetcher:
    """In-memory cache per read; a miss is one call; at the cap a miss raises Deferred."""

    def __init__(self, rows, payloads, *, wrist=(), errors=None):
        self.rows, self.payloads, self.wrist, self.errors = rows, payloads, set(wrist), errors or {}
        self.cache, self.calls, self.max_calls, self.log = {}, 0, None, []

    async def _read(self, key, make):
        if key in self.cache:
            return self.cache[key]
        if self.max_calls is not None and self.calls >= self.max_calls:
            raise ze.Deferred(str(key))
        self.calls += 1
        self.log.append(key)
        if key in self.errors:
            raise PaceError(self.errors[key], f"injected {self.errors[key]}")
        self.cache[key] = value = make()
        return value

    async def list_rows(self, start, end):
        return await self._read(("list",), lambda: [r for r in self.rows
                                                    if start.isoformat() <= r["startTimeLocal"][:10] <= end.isoformat()])

    async def activity(self, rid):
        return await self._read(("activity", rid), lambda: {} if rid in self.wrist else STRAP)

    async def details(self, rid, *, maxchart):
        assert 0 < maxchart <= 20000
        return await self._read(("details", rid), lambda: self.payloads[rid])


def estimate(fetcher, data=None, **kw):
    data = cz.load() if data is None else data
    return asyncio.run(zc.run_estimate(fetcher, data, today=TODAY, **kw)), data


# --- orchestrator ---

def test_estimate_examines_only_the_rides_that_can_hold_a_best_effort() -> None:
    rows = [row(1, 10, dur=1500, curve=(335, 292, 276)), row(2, 20, dur=1500, curve=(300, 280, 260)),
            row(3, 30, dur=1500, curve=(250, 240, 230)), row(4, 5, power=None),
            row(5, 6, kind="running", curve=(400, 400, 400))]
    f = FakeFetcher(rows, {1: efforts(330, 290, 275), 2: efforts(295, 270, 255)})
    out, data = estimate(f)
    assert [k for k in f.log if k[0] == "details"] == [("details", 1)]         # 2 and 3 cannot beat ride 1's efforts
    assert out["methods"]["C1"]["power_w"] == 257 and out["lt2"] == {
        "status": "ok", "power_w": 257, "hr": None, "method": "C1", "confidence": "low", "lower_bound": True,
        "notes": ["no HR-power line: LT2 HR unknown"], "reasons": ["efforts are not declared maximal: CP is a lower bound"]}
    assert out["lt1"]["method"] == "C3" and out["lt1"]["power_w"] == 180 and out["lt1"]["proxy"] is True
    assert out["lt1"]["suggest"] == {"test": "CF1", "power_w": 180}
    assert out["sport"] == "cycling" and out["extended"] is False and out["deferred"] == []
    assert out["rides_used"] == [{"id": 1, "date": day(10), "env": "outdoor", "hr_source": "strap", "groups": ["effort", "steady"]}]
    s = data["estimates"][-1]
    assert (s["lt2_power"], s["lt1_power"], s["p_420"], s["p_720"], s["partial"]) == (257, 180, 290.0, 275.0, False)
    rec = out["record"]
    assert rec["source"] == "estimate" and rec["method"] == "lt1 C3, lt2 C1" and rec["confidence"] == "low"
    assert rec["lt1"] == {"hr": None, "power_w": 180} and rec["lt2"] == {"hr": None, "power_w": 257}
    assert rec["cp_w"] == pytest.approx(256.6, abs=0.05) and rec["w_prime_j"] == 13515 and rec["activities"] == [1]
    assert rec["details"]["lt1"]["proxy"] is True and rec["details"]["c1"]["lower_bound"] is True


def test_estimate_reads_hr_line_and_drift_bounds() -> None:
    rows = [row(1, 10, curve=(335, 292, 276)),
            row(11, 12, kind="virtual_ride"), row(12, 14, kind="virtual_ride"), row(13, 16),
            row(21, 3, dur=5000), row(22, 8, dur=5000), row(23, 18, dur=5000), row(24, 22, dur=5000),
            row(30, 4, kind="running", dur=3000, aerobicTrainingEffect=4.5, startTimeLocal=f"{day(4)} 10:00:00")]
    payloads = {1: efforts(330, 290, 275), 11: steady([120, 150, 180]), 12: steady([200, 220, 240]),
                13: steady([130, 170, 210]),
                21: long_steady(170, 130, 132), 22: long_steady(180, 134, 137),
                23: long_steady(205, 146, 157), 24: long_steady(215, 150, 163)}
    out, data = estimate(FakeFetcher(rows, payloads))
    c2 = out["methods"]["C2"]
    assert c2["status"] == "ok" and c2["n"] >= 9
    assert out["lt2"]["method"] == "C1+C2" and out["lt2"]["hr"] is not None
    c5 = out["methods"]["C5"]
    assert c5["n"] == 3 and [r["id"] for r in c5["rides"]] == [22, 23, 24]     # ride 21 starts 23 h after a hard run
    assert {r["id"] for r in c5["rejected"]} == {1, 11, 12, 13}                # candidates by duration, no long segment
    assert out["lt1"]["method"] == "C5" and out["lt1"]["proxy"] is False and 134 <= out["lt1"]["hr"] <= 146
    assert "suggest" not in out["lt1"]
    assert data["hr_max"]["bpm"] == 163 and data["hr_max"]["activity"] == 24
    assert out["record"]["method"] == "lt1 C5, lt2 C1+C2" and out["record"]["details"]["c2"]["n"] == c2["n"]
    assert {u["id"]: u["env"] for u in out["rides_used"]}[11] == "indoor"


def test_estimate_cap_defers_and_is_partial() -> None:
    rows = [row(1, 10, curve=(335, 292, 276)), row(2, 20, curve=(340, 300, 280))]
    f = FakeFetcher(rows, {1: efforts(330, 290, 275), 2: efforts(338, 298, 279)})
    out, data = estimate(f, max_calls=2)       # the list read and one ride
    assert out["calls"] == 2 and out["summary"]["partial"] is True and data["estimates"][-1]["partial"] is True
    assert {"kind": "ride", "id": 1, "group": "effort"} in out["deferred"]
    again, _ = estimate(f, data)               # the cache serves what was read; the rest is read now
    assert again["summary"]["partial"] is False and again["methods"]["C1"]["status"] == "ok"


def test_estimate_extends_the_window_and_suggests_the_cp_test() -> None:
    rows = [row(1, 80, curve=(335, 292, 276))]                                  # older than 8 weeks
    out, _ = estimate(FakeFetcher(rows, {1: efforts(330, 290, 275)}))
    assert out["extended"] is True and out["methods"]["C1"]["status"] == "ok"
    none, _ = estimate(FakeFetcher([row(2, 5, power=None)], {}))
    assert none["methods"]["C1"]["status"] == "insufficient_data" and none["methods"]["C1"]["suggest"] == {"test": "CF2"}
    assert none["record"] is None and none["lt1"]["status"] == "insufficient_data"


def test_estimate_uses_stored_efforts_and_wrist_rule() -> None:
    data = cz.load()
    for d, p in ((180, 330.0), (420, 290.0), (720, 275.0)):
        cz.add_effort(data, {"activity": 9, "date": day(5), "duration_s": d, "power_w": p})
    rows = [row(9, 5, dur=1500, curve=(335, 292, 276)), row(1, 10, dur=1500, curve=(300, 270, 262)),
            row(21, 3, dur=5000), row(22, 8, dur=5000)]
    payloads = {1: efforts(298, 268, 260), 21: long_steady(170, 130, 132), 22: long_steady(205, 146, 157)}
    f = FakeFetcher(rows, payloads, wrist={21, 22})
    out, _ = estimate(f, data)
    c1 = out["methods"]["C1"]
    assert c1["lower_bound"] is False and out["lt2"]["confidence"] == "medium" and ("details", 9) not in f.log
    assert [r["rejected"] for r in out["methods"]["C5"]["rejected"]] == [zc.cy.WRIST_REASON] * 2
    wrist, _ = estimate(FakeFetcher(rows, payloads, wrist={21, 22}), data, include_wrist=True)
    assert wrist["methods"]["C5"]["n"] == 2


def test_estimate_network_error_stops_further_calls() -> None:
    rows = [row(1, 10, curve=(335, 292, 276)), row(2, 20, curve=(340, 300, 280))]
    f = FakeFetcher(rows, {1: efforts(330, 290, 275)}, errors={("details", 2): "network"})
    out, _ = estimate(f)
    assert {"kind": "ride", "id": 2, "group": "effort", "error": "network"} in out["deferred"]
    assert out["summary"]["partial"] is True and ("details", 1) not in f.log


# --- commands ---

@pytest.fixture
def garmin(monkeypatch):
    state = {"calls": [], "rows": [], "hr": [], "power": [], "details": {}, "errors": {}, "splits": {}, "zone_times": {},
             "activity": {**STRAP, "activityTypeDTO": {"typeKey": "virtual_ride"},
                          "summaryDTO": {"startTimeLocal": f"{day(3)}T08:00:00.0", "elapsedDuration": 6000.0}}}

    def payload(method, args, kwargs):
        if method in state["errors"]:
            return state["errors"][method]
        if method == "get_activities_by_date":
            return [r for r in state["rows"] if args[0] <= r["startTimeLocal"][:10] <= args[1]]
        if method == "connectapi":
            if kwargs.get("method") == "PUT":
                return state["errors"].get(("PUT", args[0]))
            return state["hr"] if args[0] == HR_PATH else state["power"] if args[0] == POWER_PATH else None
        if method == "get_activity":
            return state["activity"]
        if method == "get_activity_splits":
            return state["splits"]
        if method == "get_activity_details":
            return state["details"][args[0]]
        if method in zc.ZONE_TIME_METHODS.values():
            return state["zone_times"].get((method, args[0]), [])
        return []

    async def safe_call(method_name, *args, **kwargs):
        state["calls"].append((method_name, args, kwargs))
        p = payload(method_name, args, kwargs)
        return (False, None, p) if isinstance(p, ApiError) else (True, p, None)

    monkeypatch.setattr("pace.commands._helpers.safe_call", safe_call)
    monkeypatch.setattr("pace.api.safe_call", safe_call)
    monkeypatch.setattr("pace.writes.safe_call", safe_call)
    return state


def invoke(*args):
    res = runner.invoke(app, ["zones", *args])
    assert res.stdout.count("\n") == 1, res.stdout
    return res.exit_code, json.loads(res.stdout)


def run(*args):
    code, doc = invoke(*args)
    assert code == 0 and doc["ok"], doc
    return doc["data"]


def test_add_accept_remove_use_the_cycling_store(garmin, _home) -> None:
    out = run("add", "--sport", "cycling", "--source", "lab", "--lt1-hr", "134", "--lt1-power", "190",
              "--lt2-hr", "157", "--lt2-power", "257", "--w-prime", "13515", "--max-hr", "185")
    assert out["record"]["lt2"] == {"hr": 157, "power_w": 257.0} and out["record"]["w_prime_j"] == 13515.0
    assert out["current"]["lt1"]["id"] == 1 and not (_home / "zones.json").exists()
    est = run("add", "--sport", "cycling", "--source", "estimate", "--lt2-power", "262")
    assert run("accept", "2", "--sport", "cycling", "--only", "lt2")["current"]["lt2"]["id"] == est["record"]["id"]
    code, doc = invoke("remove", "2", "--sport", "cycling")
    assert code == 2 and "is current for lt2" in doc["error"]["message"]
    assert run("remove", "2", "--sport", "cycling", "--force")["current"]["lt2"] is None
    code, doc = invoke("accept", "1")                         # the running store has no record 1
    assert code != 0 and doc["error"]["code"] == "not_found"
    assert garmin["calls"] == []


def test_add_refuses_the_other_sports_flags(garmin) -> None:
    code, doc = invoke("add", "--sport", "cycling", "--source", "lab", "--lt2-pace", "4:10")
    assert code == 2 and "--lt2-pace is not for cycling records" in doc["error"]["message"]
    code, doc = invoke("add", "--source", "lab", "--lt2-hr", "170", "--lt2-power", "257")
    assert code == 2 and "--lt2-power is not for running records" in doc["error"]["message"]
    code, doc = invoke("show", "--sport", "rowing")
    assert code == 2 and "--sport must be one of running, cycling" in doc["error"]["message"]


def test_config_sport_is_the_default(garmin, _home) -> None:
    (_home / "config.toml").write_text('sport = "cycling"\n')
    from pace.config import load_config
    load_config.cache_clear()
    assert run("show")["sport"] == "cycling"
    assert "sport" not in run("show", "--sport", "running")                     # the running view is unchanged
    (_home / "config.toml").write_text('sport = "golf"\n')
    load_config.cache_clear()
    code, doc = invoke("show")
    assert code == 2 and "`sport` in" in doc["error"]["message"]


def test_show_reads_both_garmin_zone_sets(garmin) -> None:
    run("add", "--sport", "cycling", "--source", "lab", "--lt1-hr", "134", "--lt1-power", "190",
        "--lt2-hr", "157", "--lt2-power", "257", "--w-prime", "13515", "--max-hr", "185")
    garmin["hr"] = [{"sport": "DEFAULT", "zone1Floor": 96, "zone2Floor": 115, "zone3Floor": 134, "zone4Floor": 153, "zone5Floor": 172}]
    garmin["power"] = [{"sport": "CYCLING", "functionalThresholdPower": 250.0, "zone1Floor": 0.0, "zone2Floor": 138.0,
                        "zone3Floor": 188.0, "zone4Floor": 225.0, "zone5Floor": 263.0, "zone6Floor": 300.0, "zone7Floor": 375.0}]
    garmin["rows"] = [row(1, 3, curve=(300, 280, 260)), row(2, 2, kind="running")]
    out = run("show", "--sport", "cycling")
    assert out["garmin"]["hr"]["sport"] == "DEFAULT" and out["garmin"]["power"]["functionalThresholdPower"] == 250.0
    assert out["in_sync"] == {"hr": False, "power": False}
    assert [out["zones"]["power_floors"][k] for k in cz.POWER_FLOOR_KEYS] == [0, 141, 193, 231, 270, 308, 386]
    assert out["due"]["estimate"] is True and out["due"]["field_test"] == {"lt1": False, "lt2": False}
    assert sorted({c[1][0] for c in garmin["calls"] if c[0] == "connectapi"}) == sorted([HR_PATH, POWER_PATH])
    garmin["errors"]["connectapi"] = ApiError("network", "down", None)
    offline = run("show", "--sport", "cycling", "--no-cache")
    assert offline["garmin"] == {"hr": None, "power": None} and offline["zones"]["power_floors"] is not None


def test_estimate_command_saves_a_cycling_record(garmin, _home) -> None:
    garmin["rows"] = [row(1, 10, curve=(335, 292, 276))]
    garmin["details"] = {1: efforts(330, 290, 275)}
    out = run("estimate", "--sport", "cycling", "--save")
    assert out["saved"]["id"] == 1 and out["saved"]["lt2"] == {"hr": None, "power_w": 257} and out["save_refused"] is None
    stored = json.loads((_home / "zones-cycling.json").read_text())
    assert len(stored["estimates"]) == 1 and stored["current"] == {"lt1": None, "lt2": None}   # an estimate is not current
    assert not (_home / "zones.json").exists()
    assert zones.load()["estimates"] == []
    code, doc = invoke("estimate", "--sport", "cycling", "--retry-h4")
    assert code == 2 and "--retry-h4 is for running" in doc["error"]["message"]


def lap_dtos(*lengths):
    out, t = [], 0
    for n in lengths:
        out.append({"startTimeGMT": f"2026-12-01T{7 + t // 3600:02d}:{(t % 3600) // 60:02d}:{t % 60:02d}", "duration": float(n)})
        t += n
    return {"lapDTOs": out}


def test_analyze_drift_saves_an_lt1_record(garmin, _home) -> None:
    half = 900 + 1800
    garmin["details"] = {7: details((900, 120), (3600, 190), (600, 100), hr=lambda t: 134 if t < half else 140)}
    garmin["splits"] = lap_dtos(900, 3600, 600)
    out = run("analyze", "7", "--sport", "cycling", "--test", "drift", "--save")
    assert out["verdict"] == "at LT1" and out["env"] == "indoor" and out["hr_source"] == "strap" and out["sport"] == "cycling"
    rec = out["saved"]
    assert rec["method"] == "CF1" and rec["source"] == "field_test" and rec["lt1"] == {"hr": 134, "power_w": 190}
    assert rec["confidence"] == "medium" and rec["details"]["drift_pct"] == pytest.approx(4.48, abs=0.01)
    stored = json.loads((_home / "zones-cycling.json").read_text())
    assert stored["hr_max"]["bpm"] == 140 and stored["current"]["lt1"] is None       # a field test is accepted by the user
    garmin["details"] = {7: details((900, 120), (3600, 170), hr=lambda t: 126)}
    low = run("analyze", "7", "--sport", "cycling", "--test", "drift", "--save", "--no-cache")
    assert low["saved"] is None and "below LT1 (drift 0.0%); next test at 180 W" in low["save_refused"]


def test_analyze_cp_stores_the_efforts_and_reads_hr_off_the_stored_line(garmin, _home) -> None:
    with cz.transaction() as data:
        cz.log_estimate(data, {"date": day(9), "partial": False, "c2": {"a": 80.0, "b": 0.30, "p_min": 120.0, "p_max": 240.0}})
    garmin["details"] = {8: details((1200, 120), (720, 275), (1800, 100), (420, 290), (1800, 100), (180, 330), hr=lambda t: 150)}
    garmin["splits"] = lap_dtos(1200, 720, 1800, 420, 1800, 180)
    out = run("analyze", "8", "--sport", "cycling", "--test", "cp", "--save")
    assert out["power_w"] == 257 and out["saved"]["method"] == "CF2" and out["saved"]["lt2"] == {"hr": 157, "power_w": 257}
    assert out["saved"]["w_prime_j"] == 13515 and [e["duration_s"] for e in out["efforts_saved"]] == [180, 420, 720]
    assert len(cz.load()["efforts"]) == 3
    garmin["rows"] = [row(8, 3, dur=6000, curve=(335, 292, 276))]                     # the test ride, in the list
    est = run("estimate", "--sport", "cycling")
    assert est["methods"]["C1"]["lower_bound"] is False and est["lt2"]["confidence"] == "medium"


def test_analyze_race_and_refusals(garmin) -> None:
    garmin["details"] = {9: details((600, 120), (420, 300), (600, 100), hr=lambda t: 150)}
    garmin["splits"] = lap_dtos(600, 420, 600)
    out = run("analyze", "9", "--sport", "cycling", "--test", "race", "--laps", "2", "--save")
    assert out["class"] == "effort" and out["saved"] is None and "one effort gives no record" in out["save_refused"]
    assert out["efforts_saved"] == [{"activity": 9, "date": day(3), "duration_s": 420, "power_w": 300.0}]
    for args, text in ((("--test", "ramp"), "must be one of drift, cp, race for cycling"),
                       (("--test", "drift", "--treadmill"), "--treadmill is for running"),
                       (("--test", "cp", "--laps", "1-2"), "--laps applies to --test race only")):
        code, doc = invoke("analyze", "9", "--sport", "cycling", *args)
        assert code == 2 and text in doc["error"]["message"], doc
    garmin["details"] = {9: {"metricDescriptors": [{"key": "directTimestamp", "metricsIndex": 0}],
                             "activityDetailMetrics": [{"metrics": [1_700_000_000_000]}]}}
    code, doc = invoke("analyze", "9", "--sport", "cycling", "--test", "drift", "--no-cache")
    assert code == 2 and "has no power samples" in doc["error"]["message"]


def test_test_workout_targets_come_from_the_record_then_the_estimate(garmin) -> None:
    feel = run("test-workout", "drift", "--sport", "cycling")["workout"]
    assert feel["sport"] == "cycling" and "target" not in feel["steps"][2]
    with cz.transaction() as data:
        cz.log_estimate(data, {"date": day(2), "partial": False, "lt1_power": 178})
    est = run("test-workout", "drift", "--sport", "cycling")["workout"]
    assert est["steps"][2]["target"] == {"power": "173-183"} and "from an estimate" in est["steps"][2]["note"]
    run("add", "--sport", "cycling", "--source", "lab", "--lt1-power", "190", "--lt1-hr", "134")
    assert run("test-workout", "drift", "--sport", "cycling")["workout"]["steps"][2]["target"] == {"power": "185-195"}
    assert len(run("test-workout", "cp", "--sport", "cycling")["workout"]["steps"]) == 7
    code, doc = invoke("test-workout", "ramp", "--sport", "cycling")
    assert code == 2 and "one of drift, cp" in doc["error"]["message"]
    assert run("test-workout", "drift")["workout"]["sport"] == "running"


# --- push ---

G_DEFAULT = {"trainingMethod": "HR_MAX", "zone1Floor": 96, "zone2Floor": 115, "zone3Floor": 134, "zone4Floor": 153,
             "zone5Floor": 172, "maxHeartRateUsed": 191, "sport": "DEFAULT", "changeState": "UNCHANGED"}
G_POWER = {"sport": "CYCLING", "functionalThresholdPower": 250.0, "zone1Floor": 0.0, "zone2Floor": 138.0, "zone3Floor": 188.0,
           "zone4Floor": 225.0, "zone5Floor": 263.0, "zone6Floor": 300.0, "zone7Floor": 375.0, "userLocalTime": None}
G_ROWING = {**G_POWER, "sport": "ROWING", "functionalThresholdPower": 194.0}
HR_FLOORS = {"zone1Floor": 107, "zone2Floor": 121, "zone3Floor": 134, "zone4Floor": 157, "zone5Floor": 171}
POWER_FLOORS = {"zone1Floor": 0, "zone2Floor": 141, "zone3Floor": 193, "zone4Floor": 231, "zone5Floor": 270, "zone6Floor": 308,
                "zone7Floor": 386, "functionalThresholdPower": 257}
PUT_POWER_PATH = "/biometric-service/powerZones/all"


def lab():
    run("add", "--sport", "cycling", "--source", "lab", "--lt1-hr", "134", "--lt1-power", "190",
        "--lt2-hr", "157", "--lt2-power", "257", "--max-hr", "185")


def puts(garmin):
    return [c for c in garmin["calls"] if c[0] == "connectapi" and c[2].get("method") == "PUT"]


def test_push_dry_run_reads_live_and_writes_nothing(garmin, _home) -> None:
    lab()
    garmin["hr"], garmin["power"] = [dict(G_DEFAULT)], [dict(G_ROWING), dict(G_POWER)]
    run("show", "--sport", "cycling")                      # caches both zone reads
    garmin["hr"] = [{**G_DEFAULT, "zone2Floor": 116}]      # changed in the app since: the body must be built on it
    garmin["calls"].clear()
    out = run("push", "--sport", "cycling", "--dry-run")
    made = {**G_DEFAULT, "zone2Floor": 116, **HR_FLOORS, "sport": "CYCLING", "changeState": "CHANGED"}
    assert out["dry_run"] is True and out["skipped"] == {} and set(out["payload"]) == {"hr", "power"}
    assert out["payload"]["hr"] == {"before": None, "after": made, "created": True,
                                    "body": [{**G_DEFAULT, "zone2Floor": 116}, made]}
    after = {**G_POWER, **{k: float(v) for k, v in POWER_FLOORS.items()}}
    assert out["payload"]["power"] == {"before": G_POWER, "after": after, "body": [G_ROWING, after]}
    assert puts(garmin) == [] and len(garmin["calls"]) == 2 and cz.load()["pushed"] == {}


def test_push_writes_both_sets_and_records_them(garmin, _home) -> None:
    lab()
    garmin["hr"], garmin["power"] = [dict(G_DEFAULT)], [dict(G_POWER)]
    run("show", "--sport", "cycling")
    garmin["calls"].clear()
    out = run("push", "--sport", "cycling")
    assert out == {"action": "update", "resource": "cycling_zones", "id": None, "echo": {
        "hr": {"floors": HR_FLOORS, "created": True, "max_hr": 191}, "power": {"floors": POWER_FLOORS}, "skipped": {}}}
    hr_put, power_put = puts(garmin)
    assert hr_put[1] == (HR_PATH,) and [e["sport"] for e in hr_put[2]["json"]] == ["DEFAULT", "CYCLING"]
    assert hr_put[2]["json"][0] == G_DEFAULT                                    # sent as read: the PUT replaces the list
    assert power_put[1] == (PUT_POWER_PATH,) and power_put[2]["json"][0]["functionalThresholdPower"] == 257.0
    pushed = cz.load()["pushed"]
    assert pushed["hr"]["floors"] == HR_FLOORS and pushed["power"]["floors"] == POWER_FLOORS
    garmin["calls"].clear()
    run("show", "--sport", "cycling")
    assert len([c for c in garmin["calls"] if c[0] == "connectapi"]) == 2       # both cached zone reads were dropped


def test_push_only_skipped_and_refusals(garmin, _home) -> None:
    code, doc = invoke("push", "--sport", "cycling")
    assert code == 2 and "no cycling zones to push" in doc["error"]["message"] and garmin["calls"] == []
    run("add", "--sport", "cycling", "--source", "estimate", "--lt2-power", "257")
    run("accept", "1", "--sport", "cycling")
    garmin["hr"], garmin["power"] = [dict(G_DEFAULT)], [dict(G_POWER)]
    out = run("push", "--sport", "cycling")                # no HR thresholds: the power set alone
    assert set(out["echo"]) == {"power", "skipped"} and "both with HR" in out["echo"]["skipped"]["hr"]
    assert [c[1] for c in puts(garmin)] == [(PUT_POWER_PATH,)]
    code, doc = invoke("push", "--sport", "cycling", "--only", "hr")
    assert code == 2 and "hr needs a current LT1" in doc["error"]["message"]
    assert invoke("push", "--sport", "cycling", "--only", "pace")[0] == 2
    code, doc = invoke("push", "--sport", "running", "--only", "hr")
    assert code == 2 and "--only applies to --sport cycling" in doc["error"]["message"]
    garmin["power"] = [dict(G_ROWING)]
    code, doc = invoke("push", "--sport", "cycling", "--only", "power")
    assert code != 0 and doc["error"]["code"] == "endpoint_unavailable"


def test_push_failure_after_the_first_write_says_what_landed(garmin, _home) -> None:
    lab()
    garmin["hr"], garmin["power"] = [dict(G_DEFAULT)], [dict(G_POWER)]
    garmin["errors"][("PUT", PUT_POWER_PATH)] = ApiError("network", "down", None)
    code, doc = invoke("push", "--sport", "cycling")
    assert code != 0 and "the hr zones were written before this failed" in doc["error"]["message"]
    assert set(cz.load()["pushed"]) == {"hr"}
    run("push", "--sport", "cycling", "--only", "hr", "--dry-run")


def test_show_reports_whether_pushed_floors_were_applied(garmin, _home) -> None:
    lab()
    garmin["hr"], garmin["power"] = [dict(G_DEFAULT)], [dict(G_POWER)]
    assert run("show", "--sport", "cycling")["applied"] is None
    run("push", "--sport", "cycling")
    with cz.transaction() as data:                         # as if pushed two days ago
        for stamp in data["pushed"].values():
            stamp["at"] = f"{day(2)} 00:00:00"
    assert run("show", "--sport", "cycling", "--no-cache")["applied"]["hr"]["rides"] == []
    garmin["rows"] = [row(1, 3, manufacturer="GARMIN", deviceId=7), row(2, 1, manufacturer="GARMIN", deviceId=7),
                      row(3, 0, kind="virtual_ride", manufacturer="ZWIFT", deviceId=9)]

    def rows(floors):
        return [{"zoneNumber": i, "secsInZone": 60.0, "zoneLowBoundary": f} for i, f in enumerate(floors, 1)]
    garmin["zone_times"] = {
        ("get_activity_hr_in_timezones", 2): rows(HR_FLOORS.values()),
        ("get_activity_hr_in_timezones", 3): rows([96, 115, 134, 153, 172]),
        ("get_activity_power_in_timezones", 2): rows([POWER_FLOORS[k] for k in cz.POWER_FLOOR_KEYS])}
    garmin["calls"].clear()
    out = run("show", "--sport", "cycling", "--no-cache")["applied"]
    assert [(r["activity"], r["source"], r["virtual"], r["applied"]) for r in out["hr"]["rides"]] == [
        (3, "zwift", True, False), (2, "garmin", False, True)]
    assert [(r["activity"], r["applied"]) for r in out["power"]["rides"]] == [(3, None), (2, True)]
    assert len([c for c in garmin["calls"] if c[0] in zc.ZONE_TIME_METHODS.values()]) == 4


def test_cp_test_reads_no_hr_past_the_line_and_stores_no_efforts_of_a_rejected_fit(garmin, _home) -> None:
    with cz.transaction() as data:
        cz.log_estimate(data, {"date": day(9), "partial": False, "c2": {"a": 80.0, "b": 0.30, "p_min": 120.0, "p_max": 180.0}})
    garmin["details"] = {8: details((1200, 120), (720, 275), (1800, 100), (420, 290), (1800, 100), (180, 330), hr=lambda t: 150)}
    garmin["splits"] = lap_dtos(1200, 720, 1800, 420, 1800, 180)
    out = run("analyze", "8", "--sport", "cycling", "--test", "cp", "--save")
    assert out["saved"]["lt2"] == {"hr": None, "power_w": 257} and len(out["efforts_saved"]) == 3   # the line stops at 180 W
    garmin["details"] = {9: details((1200, 120), (720, 270), (1800, 100), (420, 275), (1800, 100), (180, 280), hr=lambda t: 150)}
    flat = run("analyze", "9", "--sport", "cycling", "--test", "cp", "--save", "--no-cache")
    assert flat["status"] == "rejected" and flat["saved"] is None and flat["efforts_saved"] == []
    assert {e["activity"] for e in cz.load()["efforts"]} == {8}
