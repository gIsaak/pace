import json
from datetime import date

import pytest
from typer.testing import CliRunner

from pace.cli import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _tmp_home(tmp_path, monkeypatch):
    # PACE_HOME too: Cache() calls ensure_home(), which would otherwise mkdir the
    # developer's real ~/.pace during a test run.
    monkeypatch.setattr("pace.config.PACE_HOME", tmp_path)
    monkeypatch.setattr("pace.config.CACHE_DB", tmp_path / "cache.db")


@pytest.fixture
def fake_api(monkeypatch):
    calls = []

    async def safe_call(method, *args, **kwargs):
        calls.append((method, args))
        return True, {"method": method, "unitSystem": "metric", "fullName": "A B"}, None

    monkeypatch.setattr("pace.commands._helpers.safe_call", safe_call)
    return calls


@pytest.mark.parametrize("argv", [
    ["wellness", "sleep", "--to", "2026-01-01"],
    ["training", "readiness", "--to", "2026-01-01"],
    ["device", "list"],
    ["goal", "personal-records"],
    ["profile", "settings"],
])
def test_groups_are_wired(fake_api, argv) -> None:
    res = runner.invoke(app, argv)
    assert res.exit_code == 0, res.stdout
    doc = json.loads(res.stdout)
    assert doc["ok"] and doc["command"] == " ".join(argv[:2])


def test_profile_show_is_composite(fake_api) -> None:
    res = runner.invoke(app, ["profile", "show"])
    doc = json.loads(res.stdout)
    assert doc["ok"] and set(doc["data"]) == {"fullName", "profile", "unitSystem"}
    assert {m for m, _ in fake_api} == {"get_full_name", "get_user_profile", "get_unit_system"}


def test_removed_commands_gone() -> None:
    for argv in (["wellness", "trend"], ["wellness", "today"], ["profile", "unit-system"], ["today"], ["browse"]):
        assert runner.invoke(app, argv).exit_code == 2



LT_LATEST = [  # Garmin's latestLactateThreshold: HR and speed can sit in different near-identical entries
    {"calendarDate": "2025-04-15T10:20:30.123", "speed": 0.35, "heartRate": None, "heartRateCycling": None},
    {"calendarDate": "2025-04-15T10:20:30.123", "speed": None, "hearRate": 165, "heartRateCycling": None},
]
LT_POWER = [{"calendarDate": "2025-04-15T10:18:00.0", "functionalThresholdPower": 300, "weight": 70.0,
             "powerToWeight": 4.285714285714286, "sport": "RUNNING"}]
LT_RANGE = {
    "speed": [{"from": "2025-03-20", "value": 0.36}, {"from": "2025-04-15T00:00:00.0", "value": 0.35}],
    "heart_rate": [{"from": "2025-03-20", "value": 162.0}, {"from": "2025-04-15", "value": 165.0}],
    "power": [{"from": "2025-03-20", "value": 310.0}, {"from": "2025-04-14", "value": 305.0},
              {"from": "2025-04-15", "value": 300.0}, "junk"],
}
LT_ROW = {"date": "2025-04-15", "hr": 165, "pace_s_per_km": 286, "pace": "4:46/km", "speed_mps": 3.5,
          "run_ftp_w": 300, "run_ftp_date": "2025-04-15", "power_to_weight": 4.29, "weight_kg": 70}


def _lt_api(monkeypatch, latest=LT_LATEST, power=LT_POWER, ranged=LT_RANGE):
    calls = []

    async def safe_call(method, *args, **kwargs):
        calls.append((method, args, kwargs))
        if method == "connectapi":
            return True, (latest if "latestLactateThreshold" in args[0] else power), None
        return True, ranged, None

    monkeypatch.setattr("pace.commands._helpers.safe_call", safe_call)
    return calls


def _lt(argv):
    res = runner.invoke(app, ["training", "lactate-threshold", *argv])
    return res.exit_code, json.loads(res.stdout)


def test_lactate_threshold_latest(monkeypatch) -> None:
    calls = _lt_api(monkeypatch)
    code, doc = _lt([])
    assert code == 0 and doc["data"] == LT_ROW
    assert [c[1][0].split("?")[0].rsplit("/", 2)[-2:] for c in calls] == [
        ["biometric", "latestLactateThreshold"], ["latest", date.today().isoformat()]]


def test_lactate_threshold_latest_cached(monkeypatch) -> None:
    calls = _lt_api(monkeypatch)
    _lt([])
    code, doc = _lt([])
    assert code == 0 and len(calls) == 2 and doc["cache"]["hit"] is True
    _lt(["--no-cache"])
    assert len(calls) == 4


@pytest.mark.parametrize("latest,power", [(None, None), ([], {}), ([{"speed": 0, "heartRate": 0}], [])])
def test_lactate_threshold_none_set_is_a_row_of_nulls(monkeypatch, latest, power) -> None:
    _lt_api(monkeypatch, latest=latest, power=power)
    code, doc = _lt([])
    assert code == 0 and doc["ok"]
    assert all(v is None for v in doc["data"].values()), doc["data"]


def test_lactate_threshold_raw(monkeypatch) -> None:
    _lt_api(monkeypatch)
    assert _lt(["--raw"])[1]["data"] == {"lactate_threshold": LT_LATEST, "power": LT_POWER}


def test_lactate_threshold_range_merges_series_by_day(monkeypatch) -> None:
    calls = _lt_api(monkeypatch)
    code, doc = _lt(["--from", "2025-03-01", "--to", "2025-04-15"])
    assert code == 0, doc
    rows = doc["data"]
    assert [r["date"] for r in rows] == ["2025-03-20", "2025-04-14", "2025-04-15"]
    assert rows[0] == {"date": "2025-03-20", "hr": 162, "pace_s_per_km": 278, "pace": "4:38/km",
                       "speed_mps": 3.6, "run_ftp_w": 310}
    assert rows[1] == {"date": "2025-04-14", "hr": None, "pace_s_per_km": None, "pace": None,
                       "speed_mps": None, "run_ftp_w": 305}
    assert rows[2]["pace"] == "4:46/km" and rows[2]["hr"] == 165
    assert calls == [("get_lactate_threshold", (), {"latest": False, "start_date": "2025-03-01",
                                                    "end_date": "2025-04-15", "aggregation": "daily"})]


def test_lactate_threshold_range_args(monkeypatch) -> None:
    calls = _lt_api(monkeypatch)
    assert _lt(["--to", "2025-04-01"])[1]["args"] == {"from": "2025-04-01", "to": "2025-04-01", "raw": False}
    assert _lt(["--days", "30"])[1]["args"]["to"] == date.today().isoformat()
    n = len(calls)
    for argv in (["--days", "0"], ["--days", "400"]):
        code, doc = _lt(argv)
        assert code == 2 and doc["error"]["code"] == "bad_args"
    assert len(calls) == n


def test_lactate_threshold_speed_conversion() -> None:
    from pace.commands.training import speed_fields

    for raw in (None, 0, -1, "0.39", True):
        assert speed_fields(raw) == {"pace_s_per_km": None, "pace": None, "speed_mps": None}
    assert speed_fields(3.5)["speed_suspect"] == 3.5 and speed_fields(3.5)["pace"] is None
    for i in range(2500, 6000, 7):  # pace from the unrounded speed: no drift from rounding speed first
        raw = i / 10000
        assert speed_fields(raw)["pace_s_per_km"] == round(1000 / (raw * 10))
