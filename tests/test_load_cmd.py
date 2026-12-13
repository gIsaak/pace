import json

import pytest
from typer.testing import CliRunner

from pace.cli import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setattr("pace.config.PACE_HOME", tmp_path)
    monkeypatch.setattr("pace.config.CACHE_DB", tmp_path / "cache.db")


@pytest.fixture
def api(monkeypatch):
    calls = []

    async def safe_call(method, *args, **kwargs):
        calls.append((method, args))
        return True, [{"activityId": 1, "startTimeLocal": "2026-11-16 07:00:00", "activityType":
                       {"typeKey": "running"}, "distance": 10000, "movingDuration": 3600}], None

    monkeypatch.setattr("pace.commands._helpers.safe_call", safe_call)
    return calls


def _run(*args):
    res = runner.invoke(app, ["load", *args])
    assert res.stdout.count("\n") == 1, res.stdout
    return res.exit_code, json.loads(res.stdout)


def test_one_activities_call_clipped_to_today(api) -> None:
    from datetime import date, timedelta
    code, doc = _run("--weeks", "2", "--weeks-ahead", "1")
    assert code == 0 and doc["command"] == "load"
    start = date.fromisoformat(doc["data"]["range"]["from"])
    assert api == [("get_activities_by_date", ((start - timedelta(days=6)).isoformat(), date.today().isoformat(), None))]
    assert doc["data"]["sport"] == "running" and doc["data"]["weeks"]


@pytest.mark.parametrize("args", [["--sport", "bogus"], ["--weeks", "0"], ["--weeks-ahead", "-1"]])
def test_bad_args(api, args) -> None:
    code, doc = _run(*args)
    assert code == 2 and doc["error"]["code"] == "bad_args" and api == []


def _plan(sessions):
    from pace import plan as plan_store
    from pace.store import save_json
    save_json(plan_store.plan_path(), {**plan_store.EMPTY, "sessions": sessions})


def _sess(i, d, **kw):
    return {"id": i, "date": d, "title": f"S{i}", "sport": "running", "intensity": "easy", "status": "planned",
            "target": {"duration_s": 3600, "distance_m": 10000}, "garmin": None, "activity_id": None, **kw}


def test_export_shape_and_remaining(api, tmp_path) -> None:
    from datetime import date, datetime, timedelta
    today = date.today()
    mon = today - timedelta(days=today.weekday())
    _plan([_sess(1, (mon + timedelta(days=14)).isoformat())])
    out = tmp_path / "x" / "dash.json"
    code, doc = _run("--weeks", "2", "--export", str(out))
    assert code == 0 and doc["data"]["path"] == str(out)
    f = json.loads(out.read_text())
    assert f["rows"] and doc["data"]["rows"] == len(f["rows"])
    assert [m["label"] for m in f["meta"]] == ["Generated", "Command"]
    assert f["meta"][1]["value"] == "pace load --export"
    assert datetime.fromisoformat(f["meta"][0]["value"]).utcoffset() is not None
    assert doc["args"]["sport"] is None
    weeks = [r for r in f["rows"] if r["table"] == "week"]
    assert {r["sport"] for r in weeks} == {"running", "cycling", "all"}
    assert all("actual_kj" in r for r in weeks)
    run = [r for r in weeks if r["sport"] == "running"]
    assert run[0]["remaining_km"] == 0 and run[0]["planned_km"] is None
    cur = next(r for r in run if r["start"] == mon.isoformat())
    assert cur["remaining_km"] == round(cur["projected_km"] - cur["actual_km"], 2)
    fut = run[-1]
    assert fut["start"] == (mon + timedelta(days=14)).isoformat()
    assert fut["remaining_km"] == fut["projected_km"] == 10.0 and fut["actual_km"] is None
    assert fut["missing_km"] == 0
    days = [r for r in f["rows"] if r["table"] == "day" and r["sport"] == "running"]
    assert all(r["projected"] == (r["date"] > today.isoformat()) for r in days)
    assert [r for r in f["rows"] if r["table"] == "next"][0]["title"] == "S1"


def test_export_next_skips_rest_skipped_and_done_today(api, tmp_path) -> None:
    from datetime import date, timedelta
    today = date.today()
    nxt = lambda: [r for r in json.loads(out.read_text())["rows"] if r["table"] == "next"]  # noqa: E731
    out = tmp_path / "d.json"
    tomorrow = (today + timedelta(days=1)).isoformat()
    _plan([_sess(1, today.isoformat(), intensity="rest"), _sess(2, today.isoformat(), status="skipped"),
           _sess(3, today.isoformat(), activity_id=1), _sess(4, tomorrow, title="Tomorrow")])
    _run("--weeks", "1", "--export", str(out))
    got = nxt()
    assert len(got) == 1 and got[0]["title"] == "Tomorrow"
    _plan([_sess(1, today.isoformat(), intensity="rest")])
    _run("--weeks", "1", "--export", str(out))
    assert nxt() == []


def test_export_done_today_by_activity(monkeypatch, tmp_path) -> None:
    from datetime import date, timedelta
    today = date.today()

    async def safe_call(method, *args, **kwargs):
        return True, [{"activityId": 7, "startTimeLocal": f"{today.isoformat()} 07:00:00",
                       "activityType": {"typeKey": "running"}, "distance": 10000, "movingDuration": 3600}], None

    monkeypatch.setattr("pace.commands._helpers.safe_call", safe_call)
    _plan([_sess(1, today.isoformat(), title="Done"), _sess(2, (today + timedelta(days=1)).isoformat(), title="Next")])
    out = tmp_path / "e.json"
    _run("--weeks", "1", "--export", str(out))
    nxt = [r for r in json.loads(out.read_text())["rows"] if r["table"] == "next"]
    assert [r["title"] for r in nxt] == ["Next"]


def test_export_rejects_sport(api, tmp_path) -> None:
    code, doc = _run("--export", str(tmp_path / "a.json"), "--sport", "all")
    assert code == 2 and doc["error"]["code"] == "bad_args" and api == []
    assert not (tmp_path / "a.json").exists()


def test_rows_returns_the_export_rows(api, tmp_path) -> None:
    code, doc = _run("--weeks", "2", "--rows")
    _, exp = _run("--weeks", "2", "--export", str(tmp_path / "l.json"))
    assert code == 0 and doc["data"] == json.loads((tmp_path / "l.json").read_text())["rows"]
    assert {r["table"] for r in doc["data"]} >= {"week", "day"}


@pytest.mark.parametrize("extra", [["--sport", "all"], ["--export", "x.json"]])
def test_rows_refuses_sport_and_export(api, extra) -> None:
    code, doc = _run("--rows", *extra)
    assert code == 2 and doc["error"]["code"] == "bad_args"


def test_cycling_load_reads_three_zone_power_time_within_the_cap(monkeypatch) -> None:
    from datetime import date, timedelta

    from pace import cyclingzones as cz
    today = date.today()
    calls = []

    def ride(rid, days_ago, power=200.0):
        day = (today - timedelta(days=days_ago)).isoformat()
        return {"activityId": rid, "startTimeLocal": f"{day} 07:00:00", "activityType": {"typeKey": "road_biking"},
                "distance": 30000, "movingDuration": 3600, "duration": 3600, "elapsedDuration": 3600, "avgPower": power}

    async def safe_call(method, *args, **kwargs):
        calls.append((method, args[0]))
        if method == "get_activities_by_date":
            return True, [ride(1, 2), ride(2, 1), ride(3, 0, power=None)], None
        rows = [{"metrics": [1_700_000_000_000 + t * 1000, 150 if t < 600 else 300]} for t in range(900)]
        return True, {"metricDescriptors": [{"key": "directTimestamp", "metricsIndex": 0}, {"key": "directPower", "metricsIndex": 1}],
                      "activityDetailMetrics": rows}, None

    monkeypatch.setattr("pace.commands._helpers.safe_call", safe_call)
    code, doc = _run("--sport", "cycling", "--weeks", "2")
    assert code == 0 and doc["data"]["power_thresholds"] is None and len(calls) == 1       # no thresholds: nothing is read
    assert sum(w["power_bands_missing"] for w in doc["data"]["weeks"]) == 2
    with cz.transaction() as data:
        cz.add_record(data, {"date": today.isoformat(), "source": "lab", "lt1": {"hr": None, "power_w": 178},
                             "lt2": {"hr": None, "power_w": 254}}, today=today)
    code, doc = _run("--sport", "cycling", "--weeks", "2", "--max-calls", "1")
    data = doc["data"]
    assert code == 0 and data["power_thresholds"] == {"lt1_w": 178, "cp_w": 254} and doc["args"]["max_calls"] == 1
    assert [c for c in calls if c[0] == "get_activity_details"] == [("get_activity_details", 2)]      # newest first, capped
    assert sum(w["actual"]["kj"] for w in data["weeks"]) == 1440
    assert sum(w["power_bands_missing"] for w in data["weeks"]) == 1
    got = [w["power_bands_s"] for w in data["weeks"] if w.get("power_bands_s")]
    assert {k: sum(g[k] for g in got) for k in got[0]} == {"below_lt1": 600, "lt1_cp": 0, "above_cp": 300}
    assert _run("--max-calls", "5")[0] == 2 and _run("--sport", "cycling", "--rows")[0] == 2
