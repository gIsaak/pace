import json
from datetime import date, timedelta

import pytest
from typer.testing import CliRunner

from pace.cli import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setattr("pace.config.PACE_HOME", tmp_path)
    monkeypatch.setattr("pace.config.CACHE_DB", tmp_path / "cache.db")
    return tmp_path


def _invoke(*args, input=None):
    res = runner.invoke(app, ["plan", *args], input=input)
    assert res.stdout.count("\n") == 1, res.stdout
    return res.exit_code, json.loads(res.stdout)


def _run(*args, input=None):
    code, doc = _invoke(*args, input=input)
    assert code == 0 and doc["ok"], doc
    return doc


def _s(day, title="Easy run", **kw):
    return {"date": day, "sport": "running", "title": title, "intensity": "easy", **kw}


def test_add_show_set_remove_round_trip(tmp_path) -> None:
    f = tmp_path / "s.json"
    f.write_text(json.dumps([_s("2026-11-20"), _s("2026-12-05", "Long")]))
    doc = _run("add", str(f))
    assert [s["id"] for s in doc["data"]["sessions"]] == [1, 2]
    doc = _run("show", "--from", "2026-11-20", "--to", "2026-11-30")
    assert doc["command"] == "plan show"
    assert [s["id"] for s in doc["data"]["sessions"]] == [1]
    assert doc["data"]["blocks"] == []
    doc = _run("set", "1", "--duration", "50m", "--distance", "10km", "--elevation", "120")
    assert doc["data"]["session"]["target"] == {"duration_s": 3000, "distance_m": 10000.0, "elevation_m": 120.0}
    doc = _run("set", "1", "--duration", "none")
    assert doc["data"]["session"]["target"]["duration_s"] is None
    assert doc["data"]["session"]["target"]["distance_m"] == 10000.0
    doc = _run("remove", "1", "2")
    assert [s["id"] for s in doc["data"]["removed"]] == [1, 2]
    assert _run("show", "--from", "2026-01-01", "--to", "2027-01-01")["data"]["sessions"] == []


def test_show_without_file_is_empty(tmp_path) -> None:
    doc = _run("show")
    assert doc["data"] == {"plan": {}, "blocks": [], "sessions": []}
    assert not (tmp_path / "plan.json").exists()


def test_show_default_range_uses_past_and_ahead(tmp_path) -> None:
    today = date.today()
    days = [today + timedelta(days=d) for d in (-8, -7, 28, 29)]
    f = tmp_path / "s.json"
    f.write_text(json.dumps([_s(d.isoformat()) for d in days]))
    _run("add", str(f))
    got = [s["date"] for s in _run("show")["data"]["sessions"]]
    assert got == [days[1].isoformat(), days[2].isoformat()]
    got = [s["date"] for s in _run("show", "--past", "9", "--ahead", "0")["data"]["sessions"]]
    assert got == [days[0].isoformat(), days[1].isoformat()]


def test_show_inverted_range_is_bad_args() -> None:
    code, doc = _invoke("show", "--from", "2026-12-01", "--to", "2026-11-01")
    assert code == 2 and doc["error"]["code"] == "bad_args"


def test_add_from_stdin_list() -> None:
    doc = _run("add", "-", input=json.dumps([_s("2026-11-20"), _s("2026-11-21")]))
    assert len(doc["data"]["sessions"]) == 2


def test_new_archives_returns_path(tmp_path) -> None:
    doc = _run("new", "--name", "Spring", "--goal", "half", "--event-date", "2027-03-01")
    assert doc["data"]["archived"] is None
    assert doc["data"]["plan"]["name"] == "Spring"
    _run("add", "-", input=json.dumps(_s("2026-11-20")))
    doc = _run("new", "--name", "Autumn")
    archived = doc["data"]["archived"]
    assert archived and (tmp_path / "plans").exists()
    assert json.loads(open(archived).read())["plan"]["name"] == "Spring"


def test_meta_and_blocks(tmp_path) -> None:
    _run("new", "--name", "P")
    assert _run("meta", "goal", "sub 1:45")["data"]["plan"]["goal"] == "sub 1:45"
    doc = _run("block", "add", "--name", "Base", "--phase", "base", "--start", "2026-11-01", "--end", "2026-11-30")
    assert doc["data"]["block"]["id"] == "b1"
    doc = _run("block", "set", "b1", "--focus", "aerobic")
    assert doc["data"]["block"]["focus"] == "aerobic"
    _run("add", "-", input=json.dumps(_s("2026-11-20")))
    assert _run("set", "1", "--block", "b1")["data"]["session"]["block"] == "b1"
    assert _run("set", "1", "--block", "none")["data"]["session"]["block"] is None
    assert _run("block", "remove", "b1")["data"]["removed"]["id"] == "b1"


def test_set_workout_file_and_clear(tmp_path) -> None:
    _run("add", "-", input=json.dumps(_s("2026-11-20")))
    f = tmp_path / "w.json"
    f.write_text(json.dumps({"name": "Easy", "sport": "running", "steps": [{"type": "interval", "duration": "30m"}]}))
    doc = _run("set", "1", "--workout", str(f))
    assert doc["data"]["session"]["workout"]["name"] == "Easy"
    assert _run("set", "1", "--workout", "none")["data"]["session"]["workout"] is None


def test_set_status_and_fields() -> None:
    _run("add", "-", input=json.dumps(_s("2026-11-20")))
    doc = _run("set", "1", "--status", "skipped", "--title", "T", "--notes", "n", "--activity", "123")
    s = doc["data"]["session"]
    assert (s["status"], s["title"], s["notes"], s["activity_id"]) == ("skipped", "T", "n", 123)
    assert _run("set", "1", "--activity", "none")["data"]["session"]["activity_id"] is None
    code, doc = _invoke("set", "1", "--status", "pushed")
    assert code == 2


def test_set_without_changes_is_bad_args() -> None:
    _run("add", "-", input=json.dumps(_s("2026-11-20")))
    code, doc = _invoke("set", "1")
    assert code == 2 and doc["error"]["code"] == "bad_args"


def test_bad_session_is_bad_args_exit_2() -> None:
    code, doc = _invoke("add", "-", input=json.dumps({"date": "2026-11-20", "sport": "running"}))
    assert code == 2 and doc["error"]["code"] == "bad_args"
    code, doc = _invoke("add", "-", input="not json")
    assert code == 2 and doc["error"]["code"] == "bad_args"


@pytest.fixture
def status_api(monkeypatch):
    state = {"calls": [], "rows": []}

    async def safe_call(method, *args, **kwargs):
        state["calls"].append((method, args, kwargs))
        if method == "get_activities_by_date":
            return True, state["rows"], None
        if method == "get_activity":
            return True, {"activityId": args[0], "summaryDTO": {"directWorkoutRpe": 60, "directWorkoutFeel": 75}}, None
        raise AssertionError(method)

    monkeypatch.setattr("pace.commands._helpers.safe_call", safe_call)
    return state


def _row(i, day):
    return {"activityId": i, "activityType": {"typeKey": "running"}, "startTimeLocal": f"{day} 07:00:00",
            "duration": 3000.0, "movingDuration": 3000.0, "distance": 10000.0}


def _methods(state):
    return [c[0] for c in state["calls"]]


def test_status_clips_to_today_and_fetches_effort(status_api) -> None:
    today = date.today()
    status_api["rows"] = [_row(10, today.isoformat()), _row(11, today.isoformat())]
    doc = _run("status", "--past", "3", "--ahead", "5")
    first = status_api["calls"][0]
    assert first == ("get_activities_by_date", ((today - timedelta(days=3)).isoformat(), today.isoformat(), None), {})
    assert _methods(status_api).count("get_activity") == 2
    un = doc["data"]["days"][0]["unplanned"]
    assert [u["activity_id"] for u in un] == [10, 11] and un[0]["rpe"] is not None
    assert doc["cache"] is not None


def test_status_no_effort_and_future_range(status_api) -> None:
    today = date.today()
    status_api["rows"] = [_row(10, today.isoformat())]
    doc = _run("status", "--past", "0", "--ahead", "0", "--no-effort")
    assert _methods(status_api) == ["get_activities_by_date"]
    assert doc["data"]["days"][0]["unplanned"][0]["rpe"] is None
    status_api["calls"].clear()
    doc = _run("status", "--from", (today + timedelta(days=2)).isoformat(), "--to", (today + timedelta(days=5)).isoformat())
    assert status_api["calls"] == [] and doc["data"]["days"] == []


def test_status_survives_one_failed_effort_fetch(status_api, monkeypatch) -> None:
    from pace.api import ApiError

    async def safe_call(method, *args, **kwargs):
        status_api["calls"].append((method, args, kwargs))
        if method == "get_activities_by_date":
            return True, status_api["rows"], None
        if args[0] == 10:
            return False, None, ApiError("network", "boom", 503)
        return True, {"activityId": args[0], "summaryDTO": {"directWorkoutRpe": 60, "directWorkoutFeel": 75}}, None

    monkeypatch.setattr("pace.commands._helpers.safe_call", safe_call)
    today = date.today().isoformat()
    status_api["rows"] = [_row(10, today), _row(11, today)]
    un = {u["activity_id"]: u for u in _run("status", "--past", "0", "--ahead", "0")["data"]["days"][0]["unplanned"]}
    assert (un[10]["rpe"], un[10]["feel"]) == (None, None) and un[11]["rpe"] is not None


def test_status_adds_power_bands_for_rides_with_power(monkeypatch) -> None:
    from pace import cyclingzones as cz
    today = date.today()
    calls = []
    ride = {"activityId": 20, "startTimeLocal": f"{today.isoformat()} 08:00:00", "activityType": {"typeKey": "road_biking"},
            "duration": 900.0, "elapsedDuration": 900.0, "distance": 8000.0, "avgPower": 200.0}

    async def safe_call(method, *args, **kwargs):
        calls.append(method)
        if method == "get_activities_by_date":
            return True, [ride, {**ride, "activityId": 21, "activityType": {"typeKey": "running"}, "avgPower": None}], None
        rows = [{"metrics": [1_700_000_000_000 + t * 1000, 150 if t < 600 else 300]} for t in range(900)]
        return True, {"metricDescriptors": [{"key": "directTimestamp", "metricsIndex": 0}, {"key": "directPower", "metricsIndex": 1}],
                      "activityDetailMetrics": rows}, None

    monkeypatch.setattr("pace.commands._helpers.safe_call", safe_call)
    un = _run("status", "--past", "0", "--ahead", "0", "--no-effort")["data"]["days"][0]["unplanned"]
    assert [u["power_bands_s"] for u in un] == [None, None] and calls == ["get_activities_by_date"]   # no thresholds yet
    with cz.transaction() as data:
        cz.add_record(data, {"date": today.isoformat(), "source": "lab", "lt1": {"hr": None, "power_w": 178},
                             "lt2": {"hr": None, "power_w": 254}}, today=today)
    un = {u["activity_id"]: u for u in _run("status", "--past", "0", "--ahead", "0", "--no-effort")["data"]["days"][0]["unplanned"]}
    assert un[20]["power_bands_s"] == {"below_lt1": 600, "lt1_cp": 0, "above_cp": 300} and un[21]["power_bands_s"] is None
    assert calls.count("get_activity_details") == 1
    calls.clear()
    un = _run("status", "--past", "0", "--ahead", "0", "--no-effort", "--no-bands")["data"]["days"][0]["unplanned"]
    assert un[0]["power_bands_s"] is None and "get_activity_details" not in calls


def test_plan_show_sessions_carry_pushed_to(tmp_path) -> None:
    f = tmp_path / "s.json"
    f.write_text(json.dumps([_s("2026-11-20"), _s("2026-11-21")]))
    _run("add", str(f))
    data = json.loads((tmp_path / "plan.json").read_text())
    data["sessions"][1]["remote"] = {"plugin": "mywhoosh", "active": True, "ids": {}}
    (tmp_path / "plan.json").write_text(json.dumps(data))
    doc = _run("show", "--from", "2026-11-20", "--to", "2026-11-30")
    assert [s["pushed_to"] for s in doc["data"]["sessions"]] == [None, "mywhoosh"]
