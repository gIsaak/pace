import math

import pytest

from pace.envelope import PaceError
from pace.workout import RIDE_KMH
from pace_mywhoosh import convert

FTP = 250.0

WORKOUT_KEYS = {
    "Id", "Name", "Description", "Mode", "ERGMode", "IsRecovery", "IsIntervals", "FTPMode", "IsTT", "IsTSS",
    "IsIF", "FTPMultiplier", "StressPoint", "Time", "CustomTagDescription", "CategoryId", "SubcategoryId",
    "Type", "DisplayType", "StepCount", "IsFavorite", "CompletedCount", "WorkoutStepsArray", "WorkoutSteps",
    "WorkoutstepsTMap", "WokoutAssociationId", "AuthorName", "TSS", "IF", "KJ", "IsVODAvailable",
    "Environment", "ScheduledDate",
}
STEP_KEYS = {
    "IntervalId", "StepType", "Id", "WorkoutMessage", "Rpm", "Power", "Pace", "StartPower", "EndPower", "Time",
    "IsManualGrade", "ManualGradeValue", "ShowAveragePower", "FlatRoad",
}


def dsl(steps, sport="cycling", name="Ride"):
    return {"name": name, "sport": sport, "steps": steps}


def conv(steps, ftp=FTP, name="Ride", description="Desc", sport="cycling"):
    return convert.to_mywhoosh(dsl(steps, sport), ftp=ftp, workout_id=7, name=name, description=description)


def step(kind="interval", duration="5m", **target):
    s = {"type": kind, "duration": duration}
    if target:
        s["target"] = target
    return s


def test_power_range_becomes_midpoint_fraction() -> None:
    s = conv([step(power="200-220")])["WorkoutStepsArray"][0]
    assert s["StepType"] == "E_Normal"
    assert s["Power"] == 0.84
    assert s["StartPower"] == 0 and s["EndPower"] == 0


def test_warmup_and_cooldown_ranges_become_ramps() -> None:
    w, c = conv([step("warmup", power="125-175"), step("cooldown", power="125-175")])["WorkoutStepsArray"]
    assert (w["StepType"], w["StartPower"], w["EndPower"], w["Power"]) == ("E_WarmUp", 0.5, 0.7, 0)
    assert (c["StepType"], c["StartPower"], c["EndPower"], c["Power"]) == ("E_CoolDown", 0.7, 0.5, 0)


def test_no_target_is_free_ride() -> None:
    s = conv([step("rest")])["WorkoutStepsArray"][0]
    assert s["StepType"] == "E_FreeRide"
    assert s["Rpm"] == 0 and s["Power"] == 0


def test_cadence_target_sets_rpm_on_free_ride() -> None:
    s = conv([step(cadence="85-95")])["WorkoutStepsArray"][0]
    assert s["StepType"] == "E_FreeRide"
    assert s["Rpm"] == 90


def test_hr_target_becomes_free_ride_with_message() -> None:
    a, b = conv([step(hr="140-150"), step(hr="z2")])["WorkoutStepsArray"]
    assert a["StepType"] == b["StepType"] == "E_FreeRide"
    assert "140-150" in a["WorkoutMessage"][0]["Message"]
    assert "zone 2" in b["WorkoutMessage"][0]["Message"]


def test_pace_target_becomes_free_ride_with_message() -> None:
    s = conv([step(pace="4:15-4:25")])["WorkoutStepsArray"][0]
    assert s["StepType"] == "E_FreeRide"
    assert "4:15-4:25" in s["WorkoutMessage"][0]["Message"]


def test_distance_step_converts_at_ride_speed() -> None:
    s = conv([{"type": "interval", "distance": "10km"}])["WorkoutStepsArray"][0]
    assert s["Time"] == round(10 / RIDE_KMH * 3600)
    assert "10km" in s["WorkoutMessage"][0]["Message"]


def test_repeats_expand_with_shared_interval_ids() -> None:
    out = conv([
        step("warmup", "5m"),
        {"repeat": 3, "steps": [step("interval", "5m", power="250"), step("recovery", "2m", power="100")]},
    ])
    steps = out["WorkoutStepsArray"]
    assert [s["Id"] for s in steps] == list(range(1, 8))
    assert steps[0]["IntervalId"] == 0
    ids = {s["IntervalId"] for s in steps[1:]}
    assert len(ids) == 1 and ids.pop() > 0
    assert out["IsIntervals"] is True

    nested = conv([{"repeat": 2, "steps": [
        step("rest", "1m"),
        {"repeat": 2, "steps": [step("interval", "1m", power="250"), step("recovery", "1m", power="100")]},
    ]}])["WorkoutStepsArray"]
    assert len(nested) == 2 * (1 + 4)
    outer = {nested[0]["IntervalId"]}
    inner = {nested[1]["IntervalId"]}
    assert 0 not in outer | inner and outer != inner
    assert {s["IntervalId"] for s in nested[1:3]} == inner == {s["IntervalId"] for s in nested[3:5]}
    assert {nested[0]["IntervalId"], nested[5]["IntervalId"]} == outer


def test_no_repeat_means_no_intervals() -> None:
    assert conv([step()])["IsIntervals"] is False


def test_note_becomes_message() -> None:
    s = conv([{"type": "interval", "duration": "5m", "target": {"power": "200"}, "note": "Stay smooth"}])
    assert s["WorkoutStepsArray"][0]["WorkoutMessage"] == [{"Id": 1, "Time": 0, "Message": "Stay smooth"}]


def test_text_is_ascii_and_description_never_empty() -> None:
    assert convert.ascii_text("Sweet spot – 3×12") == "Sweet spot - 3x12"
    assert convert.ascii_text("café “x” it’s") == 'cafe "x" it\'s'
    out = conv([step()], name="Sweet spot – 3×12", description="")
    assert out["Name"] == "Sweet spot - 3x12"
    assert out["Description"] == "Sweet spot - 3x12"
    out = conv([{"type": "interval", "duration": "1m", "note": "déjà"}])
    assert out["WorkoutStepsArray"][0]["WorkoutMessage"][0]["Message"] == "deja"


def test_totals() -> None:
    out = conv([step("warmup", "10m", power="125-175"), step("interval", "20m", power="250"),
                step("cooldown", "5m")])
    assert out["Time"] == 35 * 60
    assert out["StepCount"] == 3
    for key in ("TSS", "IF", "KJ"):
        assert math.isfinite(out[key]) and out[key] > 0
    assert out["Id"] == 7 and out["AuthorName"] == "pace"


def test_metrics_values() -> None:
    steps = [{"StepType": "E_Normal", "Time": 3600, "Power": 1.0}]
    m = convert.metrics(steps, 250)
    assert m == {"TSS": 100.0, "IF": 1.0, "KJ": 900.0}


def test_json_has_every_reference_key() -> None:
    out = conv([step("warmup", "5m", power="125-175"), step(power="200"), step(cadence="90")])
    assert set(out) == WORKOUT_KEYS
    for s in out["WorkoutStepsArray"]:
        assert set(s) == STEP_KEYS
    assert out["WorkoutSteps"] == {str(s["Id"]): s for s in out["WorkoutStepsArray"]}
    assert out["WorkoutstepsTMap"] == []
    assert (out["Mode"], out["ERGMode"], out["FTPMode"], out["Type"], out["DisplayType"]) == (
        "E_Ride", "E_ON", "E_NoFTP", "E_Custom", "E_byWatts")
    assert (out["CategoryId"], out["SubcategoryId"], out["FTPMultiplier"], out["Environment"]) == (
        1, 0, 1, "E_Outside")


def _refused(steps, **kw) -> PaceError:
    with pytest.raises(PaceError) as e:
        if "sport" in kw:
            conv(steps, sport=kw["sport"])
        else:
            conv(steps, **kw)
    assert e.value.code == "bad_args" and e.value.hint
    return e.value


def test_convert_refuses_open_step() -> None:
    e = _refused([{"type": "interval", "open": True}])
    assert "duration" in e.hint


def test_convert_refuses_bad_ftp() -> None:
    for bad in (None, 0, 700):
        _refused([step()], ftp=bad)


def test_convert_refuses_power_over_4x_ftp() -> None:
    _refused([step(power="900-1100")])
    conv([step(power="1000")])  # exactly 4x is allowed


def test_convert_refuses_non_cycling() -> None:
    _refused([step()], sport="running")


def test_convert_refuses_zero_time() -> None:
    _refused([{"type": "interval", "distance": "0m"}])


def test_round_trip_watts() -> None:
    planned = {"200-220": 210, "150": 150, "300-340": 320}
    for rng, watts in planned.items():
        s = conv([step(power=rng)])["WorkoutStepsArray"][0]
        assert round(s["Power"] * FTP) == watts
