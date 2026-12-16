"""Cycling zone store, derivation and due rule (methods doc sections 11 and 13)."""

import json
from datetime import UTC, date, datetime

import pytest

from pace import cyclingzones as cz
from pace import zones
from pace.envelope import PaceError

TODAY = date(2026, 12, 13)


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setattr("pace.config.PACE_HOME", tmp_path)
    return tmp_path


def rec(day="2026-12-01", source="estimate", lt1=None, lt2=None, **kw):
    return {"date": day, "source": source, "lt1": lt1, "lt2": lt2, **kw}


def test_store_is_its_own_file_and_running_is_untouched(_home) -> None:
    with zones.transaction() as data:
        zones.add_record(data, {"date": "2026-12-01", "source": "lab", "lt1": {"hr": 150, "pace_s_per_km": 300},
                                "lt2": {"hr": 170, "pace_s_per_km": 250}}, today=TODAY)
    before = (_home / "zones.json").read_text()
    with cz.transaction() as data:
        cz.add_record(data, rec(source="lab", lt1={"hr": 135, "power_w": 190}, lt2={"hr": 160, "power_w": 257},
                                cp_w=256.6, w_prime_j=13515, max_hr=185), today=TODAY)
    assert (_home / "zones.json").read_text() == before
    stored = json.loads((_home / "zones-cycling.json").read_text())
    r = stored["records"][0]
    assert r["lt1"] == {"hr": 135, "power_w": 190} and r["cp_w"] == 256.6 and "cs_mps" not in r
    assert stored["current"] == {"lt1": 1, "lt2": 1} and stored["hr_max"]["bpm"] == 185
    assert cz.load()["efforts"] == [] and zones.load()["hr_max"] is None      # no max HR crosses over


def test_add_record_validation() -> None:
    data = cz.load()
    with pytest.raises(PaceError, match="LT1 power"):
        cz.add_record(data, rec(lt1={"power_w": 260}, lt2={"power_w": 257}), today=TODAY)
    with pytest.raises(PaceError, match="positive number of watts"):
        cz.add_record(data, rec(lt2={"power_w": -5}), today=TODAY)
    with pytest.raises(PaceError, match="at least one threshold"):
        cz.add_record(data, rec(), today=TODAY)
    with pytest.raises(PaceError, match="LT1 HR"):
        cz.add_record(data, rec(lt1={"hr": 165}, lt2={"hr": 160}), today=TODAY)
    est = cz.add_record(data, rec(lt2={"hr": None, "power_w": 257}), today=TODAY)
    assert est["lt2"] == {"hr": None, "power_w": 257} and data["current"] == {"lt1": None, "lt2": None}


def test_accept_checks_power_order_across_records() -> None:
    data = cz.load()
    a = cz.add_record(data, rec(lt2={"power_w": 257}), today=TODAY)
    b = cz.add_record(data, rec(lt1={"power_w": 270}), today=TODAY)
    cz.accept(data, a["id"])
    with pytest.raises(PaceError, match="LT1 power"):
        cz.accept(data, b["id"])
    assert data["current"] == {"lt1": None, "lt2": 1}


def test_efforts_one_per_activity_and_duration() -> None:
    data = cz.load()
    for d, p in ((720, 275.0), (180, 330.0), (180, 335.0)):
        cz.add_effort(data, {"activity": 9, "date": "2026-12-01", "duration_s": d, "power_w": p, "extra": 1})
    assert data["efforts"] == [{"activity": 9, "date": "2026-12-01", "duration_s": 180, "power_w": 335.0},
                               {"activity": 9, "date": "2026-12-01", "duration_s": 720, "power_w": 275.0}]


def test_power_floors_worked_example() -> None:
    f = cz.power_floors(256.56)
    assert [f[k] for k in cz.POWER_FLOOR_KEYS] == [0, 141, 193, 231, 270, 308, 386]
    assert f["functionalThresholdPower"] == 257 and cz.power_floor_errors(f) == []
    garmin = cz.power_floors(250)                 # Garmin's own default floors at FTP 250 (halves round up)
    assert [garmin[k] for k in cz.POWER_FLOOR_KEYS] == [0, 138, 188, 225, 263, 300, 375]
    assert cz.power_floors(None) is None
    bad = cz.power_floors(3)                      # floors 0, 2, 2, 3, 3, 4, 5
    assert cz.power_floor_errors(bad) == ["zone2Floor 2 is not below zone3Floor 2 (floors must be strictly increasing)",
                                          "zone4Floor 3 is not below zone5Floor 3 (floors must be strictly increasing)"]


def test_derive_hr_and_power_each_on_their_own() -> None:
    lt1 = {"lt1": {"hr": 134, "power_w": 190}}
    lt2 = {"lt2": {"hr": 157, "power_w": 257}, "w_prime_j": 13515}
    d = cz.derive(lt1, lt2, hr_max=185)
    assert d["rule"] == "lt-5z-v1" and d["power_rule"] == "coggan-7z-v1"
    assert [d["floors"][k] for k in zones.FLOOR_KEYS] == [107, 121, 134, 157, 171]
    assert d["three_power"] == [{"zone": 1, "power_min": None, "power_max": 189},
                                {"zone": 2, "power_min": 190, "power_max": 256},
                                {"zone": 3, "power_min": 257, "power_max": None}]
    assert d["power_floors"]["zone5Floor"] == 270 and d["floor_errors"] == [] and d["power_floor_errors"] == []
    only_power = cz.derive({"lt1": {"hr": None, "power_w": 180}}, {"lt2": {"hr": None, "power_w": 257}}, hr_max=None)
    assert only_power["floors"] is None and only_power["three_hr"] is None and only_power["power_floors"]["zone3Floor"] == 193
    no_lt1 = cz.derive(None, {"lt2": {"hr": None, "power_w": 257}}, hr_max=None)      # the floors need CP alone
    assert no_lt1["three_power"] is None and no_lt1["power_floors"]["zone5Floor"] == 270
    assert cz.derive(None, None, hr_max=None)["power_floors"] is None


def ride(day, **kw):
    return {"startTimeLocal": f"{day} 09:00:00", **kw}


def test_due_estimate_rules() -> None:
    data = cz.load()
    assert cz.due(data, today=TODAY, rides_since=[])["reasons"] == ["no complete estimate yet"]
    cz.log_estimate(data, {"date": "2026-12-01", "lt2_power": 257, "p_420": 290.0, "p_720": 275.0, "partial": False})
    quiet = [ride("2026-11-30", maxAvgPower_300=400), ride("2026-12-05", maxAvgPower_300=280, maxAvgPower_600=270)]
    assert cz.due(data, today=TODAY, rides_since=quiet)["estimate"] is False       # the ride before the estimate does not count
    beat = cz.due(data, today=TODAY, rides_since=[ride("2026-12-05", maxAvgPower_600=281)])
    assert beat["estimate"] is True and "maxAvgPower_600 above 275 W" in beat["reasons"][0]
    race = cz.due(data, today=TODAY, rides_since=[ride("2026-12-05", eventType={"typeKey": "race"})])
    assert race["reasons"] == ["estimate: a race since the last estimate"]
    old = cz.due(data, today=date(2026, 12, 29), rides_since=[])
    assert old["reasons"] == ["estimate: last complete one is 28 days old"]


def test_due_field_tests_and_proxy() -> None:
    data = cz.load()
    cz.log_estimate(data, {"date": "2026-12-12", "partial": False})
    r = cz.add_record(data, rec(method="lt1 C3, lt2 C1", lt1={"hr": None, "power_w": 180}, lt2={"hr": None, "power_w": 257}),
                      today=TODAY)
    cz.accept(data, r["id"])
    out = cz.due(data, today=TODAY, rides_since=[])
    assert out["field_test"] == {"lt1": True, "lt2": True} and out["estimate"] is False
    t = cz.add_record(data, rec(day="2026-12-10", source="field_test", method="CF2", lt2={"hr": 158, "power_w": 262}), today=TODAY)
    cz.accept(data, t["id"])
    assert cz.due(data, today=TODAY, rides_since=[])["field_test"] == {"lt1": True, "lt2": False}
    for p in (275, 272):       # two estimates 3 % or more above the current LT2 power
        cz.log_estimate(data, {"date": "2026-12-13", "lt2_power": p, "partial": False})
    assert "lt2: the last two estimates both differ from the current record" in cz.due(data, today=TODAY, rides_since=[])["reasons"]


def test_status_reads_the_cycling_entries_and_sync() -> None:
    data = cz.load()
    r = cz.add_record(data, rec(source="lab", lt1={"hr": 134, "power_w": 190}, lt2={"hr": 157, "power_w": 257},
                                w_prime_j=13515, max_hr=185), today=TODAY)
    floors = {"zone1Floor": 107, "zone2Floor": 121, "zone3Floor": 134, "zone4Floor": 157, "zone5Floor": 171}
    default = {"sport": "DEFAULT", **floors}
    power = {"sport": "CYCLING", "functionalThresholdPower": 257.0, "zone1Floor": 0.0, "zone2Floor": 141.0, "zone3Floor": 193.0,
             "zone4Floor": 231.0, "zone5Floor": 270.0, "zone6Floor": 308.0, "zone7Floor": 386.0}
    out = cz.status(data, today=TODAY, garmin_zones=[default], garmin_power=[{"sport": "RUNNING"}, power], rides_since=[])
    assert out["sport"] == "cycling" and out["current"]["lt2"]["id"] == r["id"]
    assert out["garmin"]["hr"]["sport"] == "DEFAULT" and out["in_sync"] == {"hr": False, "power": True}   # DEFAULT is not the ride entry
    synced = cz.status(data, today=TODAY, garmin_zones=[default, {"sport": "CYCLING", **floors}],
                       garmin_power=[{**power, "functionalThresholdPower": 250.0}], rides_since=[])
    assert synced["garmin"]["hr"]["sport"] == "CYCLING" and synced["in_sync"] == {"hr": True, "power": False}
    none = cz.status(data, today=TODAY, garmin_zones=None, garmin_power=None, rides_since=[])
    assert none["garmin"] == {"hr": None, "power": None} and none["in_sync"] == {"hr": None, "power": None}


# --- Garmin write and applied check ---

HR_FLOORS = {"zone1Floor": 107, "zone2Floor": 121, "zone3Floor": 134, "zone4Floor": 157, "zone5Floor": 171}
DEFAULT = {"trainingMethod": "HR_MAX", "restingHeartRateUsed": 45, "zone1Floor": 96, "zone2Floor": 115, "zone3Floor": 134,
           "zone4Floor": 153, "zone5Floor": 172, "maxHeartRateUsed": 191, "sport": "DEFAULT", "changeState": "UNCHANGED"}


def test_push_body_creates_the_cycling_entry_from_default_and_keeps_the_rest() -> None:
    running = {**DEFAULT, "sport": "RUNNING"}
    plan = cz.push_body([DEFAULT, running], HR_FLOORS, hr_max=185)
    made = {**DEFAULT, **HR_FLOORS, "sport": "CYCLING", "changeState": "CHANGED"}      # Garmin's higher max HR is kept
    assert plan == {"before": None, "after": made, "created": True, "body": [DEFAULT, running, made]}
    held = {**DEFAULT, "sport": "CYCLING", "maxHeartRateUsed": 180}
    plan = cz.push_body([DEFAULT, held], HR_FLOORS, hr_max=185)
    assert plan["created"] is False and plan["before"] == held and plan["body"][0] == DEFAULT
    assert plan["after"] == {**held, **HR_FLOORS, "maxHeartRateUsed": 185, "changeState": "CHANGED"}
    with pytest.raises(PaceError) as err:
        cz.push_body([{**DEFAULT, "sport": "RUNNING"}], HR_FLOORS, hr_max=185)
    assert err.value.code == "endpoint_unavailable"
    with pytest.raises(PaceError) as err:
        cz.push_body([{**DEFAULT, "maxHeartRateUsed": 171}], HR_FLOORS, hr_max=None)
    assert err.value.code == "bad_args" and "zone5Floor 171 is not below the max HR to send 171" in err.value.message


def test_power_push_body_writes_the_cycling_entry_only() -> None:
    cycling = {"sport": "CYCLING", "functionalThresholdPower": 250.0, "zone1Floor": 0.0, "zone2Floor": 138.0, "zone3Floor": 188.0,
               "zone4Floor": 225.0, "zone5Floor": 263.0, "zone6Floor": 300.0, "zone7Floor": 375.0, "userLocalTime": None}
    rowing = {**cycling, "sport": "ROWING", "functionalThresholdPower": 194.0}
    plan = cz.power_push_body([rowing, cycling], cz.power_floors(257))
    after = {**cycling, "functionalThresholdPower": 257.0, "zone2Floor": 141.0, "zone3Floor": 193.0, "zone4Floor": 231.0,
             "zone5Floor": 270.0, "zone6Floor": 308.0, "zone7Floor": 386.0}
    assert plan == {"before": cycling, "after": after, "body": [rowing, after]}
    assert all(isinstance(after[k], float) for k in (*cz.POWER_FLOOR_KEYS, "functionalThresholdPower"))
    with pytest.raises(PaceError) as err:
        cz.power_push_body([rowing], cz.power_floors(257))
    assert err.value.code == "endpoint_unavailable"


def zone_rows(floors):
    return [{"zoneNumber": i, "secsInZone": 60.0, "zoneLowBoundary": f} for i, f in enumerate(floors, 1)]


def test_applied_compares_the_newest_ride_of_each_source_with_the_pushed_floors(_home) -> None:
    data = cz.load()
    assert cz.applied(data, {}, {}) is None                              # pace never pushed
    cz.stamp_push(data, "hr", HR_FLOORS, at=datetime(2026, 12, 10, 12, 0, tzinfo=UTC))
    assert data["pushed"]["hr"] == {"at": "2026-12-10 12:00:00", "floors": HR_FLOORS}

    def ride(rid, start, maker="GARMIN", device=7, kind="road_biking", **kw):
        return {"activityId": rid, "startTimeGMT": start, "startTimeLocal": start, "manufacturer": maker, "deviceId": device,
                "activityType": {"typeKey": kind}, "averageHR": 140.0, "avgPower": 200.0, **kw}
    rows = [ride(1, "2026-12-10 11:00:00"), ride(2, "2026-12-11 08:00:00"), ride(3, "2026-12-12 08:00:00"),
            ride(4, "2026-12-12 18:00:00", maker="ZWIFT", device=9, kind="virtual_ride"),
            ride(5, "2026-12-13 08:00:00", device=8, averageHR=None),
            ride(6, "2026-12-13 09:00:00", kind="trail_running")]                # a newer run on the same device: not a ride
    since = cz.rides_since_push(data, rows)
    assert [r["activityId"] for r in since["hr"]] == [4, 3] and "power" not in since   # before the push, older, no HR: out
    out = cz.applied(data, since, {("hr", 4): zone_rows([96, 115, 134, 153, 172]), ("hr", 3): zone_rows(HR_FLOORS.values())})
    assert out["power"] is None and out["hr"]["pushed_at"] == "2026-12-10 12:00:00"
    assert out["hr"]["rides"] == [
        {"activity": 4, "date": "2026-12-12", "source": "zwift", "device_id": 9, "virtual": True, "applied": False},
        {"activity": 3, "date": "2026-12-12", "source": "garmin", "device_id": 7, "virtual": False, "applied": True}]
    assert [r["applied"] for r in cz.applied(data, since, {})["hr"]["rides"]] == [None, None]   # zone times unreadable
    assert cz.applied(data, {"hr": []}, {})["hr"]["rides"] == []         # no ride since the push
    with cz.transaction() as stored:
        cz.stamp_push(stored, "power", cz.power_floors(257), at=datetime(2026, 12, 10, 12, 0, tzinfo=UTC))
    assert cz.load()["pushed"]["power"]["floors"]["functionalThresholdPower"] == 257
    (_home / "zones-cycling.json").write_text(json.dumps({**cz.EMPTY, "pushed": {"hr": {"at": 5}}}))
    with pytest.raises(PaceError):
        cz.load()


def test_lt2_field_test_is_a_cp_test_or_a_recent_effort_set_not_a_time_trial_hr() -> None:
    data = cz.load()
    r = cz.add_record(data, rec(method="lt1 C3, lt2 C1", lt1={"hr": None, "power_w": 180}, lt2={"hr": None, "power_w": 257}),
                      today=TODAY)
    cz.accept(data, r["id"])
    cz.add_record(data, rec(day="2026-12-05", source="field_test", method="tt", lt2={"hr": 160, "power_w": None}), today=TODAY)
    assert cz.field_tests(data, "lt2", TODAY) == [] and cz.due(data, today=TODAY, rides_since=[])["field_test"]["lt2"] is True
    for d, p in ((180, 330.0), (420, 290.0)):
        cz.add_effort(data, {"activity": 9, "date": "2026-12-01", "duration_s": d, "power_w": p})
    assert cz.field_tests(data, "lt2", TODAY) == []                       # two efforts cannot carry the fit
    cz.add_effort(data, {"activity": 8, "date": "2026-11-20", "duration_s": 720, "power_w": 275.0})
    assert cz.field_tests(data, "lt2", TODAY) == [{"date": "2026-12-01"}]
    assert cz.due(data, today=TODAY, rides_since=[])["field_test"]["lt2"] is False
    assert cz.field_tests(data, "lt2", date(2027, 1, 20)) == []            # the oldest effort is past 8 weeks
    assert cz.field_tests(data, "lt1", TODAY) == []



def test_current_ftp_w() -> None:
    with cz.transaction() as data:
        cz.add_record(data, rec(source="lab", lt1={"hr": 135, "power_w": 190}, lt2={"hr": 160, "power_w": 251.6},
                                cp_w=251.6, w_prime_j=13515, max_hr=185), today=TODAY)
    assert cz.current_ftp_w() == 252
    assert cz.current_ftp_w(cz.load()) == 252
    assert cz.current_ftp_w({"records": [], "current": {"lt1": None, "lt2": None}}) is None
