"""mywhoosh profile show / set: sync flags, repush, read-modify-write with the diff check, dry runs."""

import copy
import json
import sys
import time
from pathlib import Path
from datetime import date

import pytest
from mywhoosh_fakes import FakeWhoosh, jwt, resp
from typer.testing import CliRunner

import pace.cli
from pace import api, plan
from pace.api import ApiError
from pace.envelope import PaceError
from pace_mywhoosh import auth, client, profile
from pace_mywhoosh.cli import plugin

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))
from plugin_fakes import FakeEP, attached  # noqa: E402

TODAY = date(2026, 12, 1)
WK = {"name": "Ride", "sport": "cycling", "description": "d",
      "steps": [{"type": "interval", "duration": "20m", "target": {"power": "220-230"}}]}


@pytest.fixture
def wh(http) -> FakeWhoosh:
    http.route("POST", auth.LOGIN_URL,
               resp(200, json={"Success": True, "AccessToken": jwt(int(time.time()) + 86400 * 15)}))
    auth.login("a@b.test", "pw")
    http.calls.clear()
    return FakeWhoosh(http)


@pytest.fixture
def pace_values(monkeypatch):
    """pace's FTP (cyclingzones.current_ftp_w) and latest weigh-in (grams) as the tests set them."""
    state = {"ftp": None, "grams": None, "calls": []}
    monkeypatch.setattr("pace.cyclingzones.current_ftp_w", lambda data=None: state["ftp"])

    async def safe_call(fn, *args):
        state["calls"].append((fn, args))
        if state.get("err"):
            return False, None, state["err"]
        if state["grams"] is None:
            return True, {"dailyWeightSummaries": []}, None
        return True, {"dailyWeightSummaries": [{"summaryDate": "2026-11-30",
                                                "latestWeight": {"weight": state["grams"]}}]}, None

    monkeypatch.setattr(api, "safe_call", safe_call)
    return state


def _push(day: str, ftp: float | None, *, active: bool = True, workout_id: int | None = 11) -> int:
    item = {"date": day, "sport": "cycling", "title": "Ride", "intensity": "moderate", "workout": copy.deepcopy(WK)}
    with plan.transaction() as data:
        sid = plan.add_sessions(data, [item], today=TODAY)[0]["id"]
        s = next(x for x in data["sessions"] if x["id"] == sid)
        s["remote"] = {"plugin": "mywhoosh", "active": active,
                       "ids": {"workout_id": workout_id, "task_id": "t", "ftp": ftp}}
    return sid


def run(coro):
    import asyncio
    return asyncio.run(coro)


def test_show_flags(wh, pace_values) -> None:
    for mw, pc, expect in [(250, 251, False), (250.4, 250, True)]:
        wh.ftp, pace_values["ftp"], pace_values["grams"] = mw, pc, 70000
        assert run(profile.show(TODAY))["in_sync"]["ftp"] is expect
    for mw, grams, expect in [(70.0, 70100, False), (70.0, 70050, True)]:
        wh.weight, pace_values["grams"] = mw, grams
        out = run(profile.show(TODAY))
        assert out["in_sync"]["weight"] is expect
    pace_values["grams"] = 70100
    out = run(profile.show(TODAY))
    assert out["mywhoosh"] == {"ftp": 250.4, "weight_kg": 70.0}
    assert out["pace"] == {"ftp": 250, "weight_kg": 70.1, "weight_date": "2026-11-30"}
    assert pace_values["calls"][0][0] == "get_weigh_ins"
    assert pace_values["calls"][0][1] == ("2026-09-02", "2026-12-01")


def test_show_without_pace_values(wh, pace_values) -> None:
    out = run(profile.show(TODAY))
    assert out["pace"] == {"ftp": None, "weight_kg": None, "weight_date": None}
    assert out["in_sync"] == {"ftp": None, "weight": None} and out["repush"] == []


def test_latest_weight_is_newest_in_kg(pace_values, monkeypatch) -> None:
    async def safe_call(fn, *args):
        return True, {"dailyWeightSummaries": [
            {"summaryDate": "2026-11-01", "latestWeight": {"weight": 71000}},
            {"summaryDate": "2026-11-20", "latestWeight": {"weight": 70123}},
            {"summaryDate": "2026-11-10", "latestWeight": {"weight": None}}]}, None

    monkeypatch.setattr(api, "safe_call", safe_call)
    assert run(profile.latest_weight_kg(TODAY)) == (70.1, "2026-11-20")


def test_garmin_error_raises(wh, pace_values) -> None:
    pace_values["err"] = ApiError("auth_required", "no", 401)
    with pytest.raises(PaceError):
        run(profile.latest_weight_kg(TODAY))


def test_repush_uses_ftp_after_checkin(wh, pace_values) -> None:
    wh.ftp, pace_values["ftp"] = 250, 260
    old = _push("2026-12-20", 250)
    new = _push("2026-12-21", 260)
    past = _push("2026-11-20", 250)
    inactive = _push("2026-12-22", 250, active=False)
    nowid = _push("2026-12-23", 250, workout_id=None)
    out = run(profile.show(TODAY))
    assert out["repush"] == [old] and {past, inactive, nowid, new}.isdisjoint(out["repush"])
    res = run(profile.set_profile(ftp=None, weight_kg=None, dry_run=False, today=TODAY))
    assert res["changed"] == {"PlayerDataStruct.PlayerPersonalStruct.FtpPlayer": [250.0, 260.0]}
    assert res["repush"] == [old] and res["dry_run"] is False
    # in sync now: MyWhoosh's own FTP (260) is the target
    assert run(profile.show(TODAY))["repush"] == [old]


def test_repush_today_counts_as_future(wh, pace_values) -> None:
    wh.ftp = 250
    sid = _push("2026-12-01", 240)
    assert run(profile.show(TODAY))["repush"] == [sid]


def test_set_changes_only_ftp_and_weight(wh, pace_values) -> None:
    pace_values["ftp"], pace_values["grams"] = 262, 68400
    before = client.player_data(auth.session())
    res = run(profile.set_profile(ftp=None, weight_kg=None, dry_run=False, today=TODAY))
    assert res["changed"] == {"PlayerDataStruct.PlayerPersonalStruct.FtpPlayer": [250.0, 262.0],
                              "PlayerDataStruct.PlayerProfileStruct.Weight": [70.0, 68.4]}
    assert len(wh.puts) == 1
    sent = json.loads(wh.puts[0]["PlayerData"])
    expect = copy.deepcopy(before)
    expect["PlayerDataStruct"]["PlayerPersonalStruct"]["FtpPlayer"] = 262.0
    expect["PlayerDataStruct"]["PlayerProfileStruct"]["Weight"] = 68.4
    assert sent == expect


def test_set_explicit_values_only_touch_their_field(wh, pace_values) -> None:
    res = run(profile.set_profile(ftp=255, weight_kg=None, dry_run=False, today=TODAY))
    assert list(res["changed"]) == ["PlayerDataStruct.PlayerPersonalStruct.FtpPlayer"]
    assert wh.weight == 70.0


def test_set_detects_unexpected_change(wh, pace_values) -> None:
    wh.on_put = lambda rec: rec["PlayerGameData"]["Coins"].append(9)
    with pytest.raises(PaceError) as e:
        run(profile.set_profile(ftp=255, weight_kg=None, dry_run=False, today=TODAY))
    assert e.value.code == "internal" and "PlayerGameData.Coins" in e.value.message


def test_set_detects_requested_change_not_landed(wh, pace_values) -> None:
    wh.on_put = lambda rec: rec["PlayerDataStruct"]["PlayerPersonalStruct"].update(FtpPlayer=250.0)
    with pytest.raises(PaceError) as e:
        run(profile.set_profile(ftp=255, weight_kg=None, dry_run=False, today=TODAY))
    assert e.value.code == "internal" and "FtpPlayer" in e.value.message


def test_set_dry_run_sends_nothing(wh, pace_values) -> None:
    pace_values["ftp"] = 262
    sid = _push("2026-12-20", 250)
    res = run(profile.set_profile(ftp=None, weight_kg=None, dry_run=True, today=TODAY))
    assert res["dry_run"] is True and res["repush"] == [sid]
    assert res["changed"] == {"PlayerDataStruct.PlayerPersonalStruct.FtpPlayer": [250.0, 262.0]}
    assert wh.puts == [] and not [c for c in wh.http.calls if c[0] == "PUT"]


@pytest.mark.parametrize(("ftp", "weight"), [(40, None), (650, None), (None, 20), (None, 300)])
def test_set_refuses_out_of_range(wh, pace_values, ftp, weight) -> None:
    with pytest.raises(PaceError) as e:
        run(profile.set_profile(ftp=ftp, weight_kg=weight, dry_run=False, today=TODAY))
    assert e.value.code == "bad_args" and wh.puts == []


def test_set_with_nothing_out_of_sync_is_bad_args(wh, pace_values) -> None:
    for state in [(None, None), (250, 70000)]:
        pace_values["ftp"], pace_values["grams"] = state
        with pytest.raises(PaceError) as e:
            run(profile.set_profile(ftp=None, weight_kg=None, dry_run=False, today=TODAY))
        assert e.value.code == "bad_args"
    assert wh.puts == []


def test_cli_profile_show_and_set(wh, pace_values, monkeypatch) -> None:
    pace_values["ftp"] = 262
    runner = CliRunner()
    with attached(FakeEP("mywhoosh", lambda: plugin)):
        r = runner.invoke(pace.cli.app, ["mywhoosh", "profile", "show"])
        assert r.exit_code == 0, r.output
        assert json.loads(r.stdout)["data"]["in_sync"]["ftp"] is False
        r = runner.invoke(pace.cli.app, ["mywhoosh", "profile", "set", "--dry-run"])
        assert r.exit_code == 0, r.output
        assert json.loads(r.stdout)["data"]["dry_run"] is True and wh.puts == []


@pytest.mark.parametrize(("ftp", "grams"), [(900, 70000), (250, 5000), (262, 5000)])
def test_set_without_options_checks_derived_values_range(wh, pace_values, ftp, grams) -> None:
    pace_values["ftp"], pace_values["grams"] = ftp, grams
    with pytest.raises(PaceError) as e:
        run(profile.set_profile(ftp=None, weight_kg=None, dry_run=False, today=TODAY))
    assert e.value.code == "bad_args" and wh.puts == []


def test_set_writes_ftp_as_whole_number_float(wh, pace_values) -> None:
    res = run(profile.set_profile(ftp=250.6, weight_kg=None, dry_run=False, today=TODAY))
    assert res["changed"] == {"PlayerDataStruct.PlayerPersonalStruct.FtpPlayer": [250.0, 251.0]}
    sent = json.loads(wh.puts[0]["PlayerData"])["PlayerDataStruct"]["PlayerPersonalStruct"]["FtpPlayer"]
    assert isinstance(sent, float) and sent == 251.0
    pace_values["ftp"] = 262.4
    run(profile.set_profile(ftp=None, weight_kg=None, dry_run=False, today=TODAY))
    sent = json.loads(wh.puts[1]["PlayerData"])["PlayerDataStruct"]["PlayerPersonalStruct"]["FtpPlayer"]
    assert isinstance(sent, float) and sent == 262.0


def test_set_reads_again_just_before_the_put(wh, pace_values, monkeypatch) -> None:
    pace_values["ftp"], pace_values["grams"] = 262, 68400
    events: list[str] = []
    real_read, real_put, real_weight = client.player_data, client.put_player_data, profile.latest_weight_kg

    def read(sess):
        events.append("read")
        return real_read(sess)

    def put(sess, record):
        events.append("put")
        return real_put(sess, record)

    async def weight(today):
        events.append("garmin")
        return await real_weight(today)

    monkeypatch.setattr(client, "player_data", read)
    monkeypatch.setattr(client, "put_player_data", put)
    monkeypatch.setattr(profile, "latest_weight_kg", weight)
    run(profile.set_profile(ftp=None, weight_kg=None, dry_run=False, today=TODAY))
    assert events.index("put") == len(events) - 3                     # put, read-back, read after the wait
    assert events[events.index("put") - 1] == "read"                  # nothing between the read and the PUT
    assert events.index("garmin") < events.index("put") - 1


def test_set_waits_and_reads_again(wh, pace_values, monkeypatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(profile, "_sleep", lambda s: sleeps.append(s))
    run(profile.set_profile(ftp=255, weight_kg=None, dry_run=False, today=TODAY))
    assert sleeps == [2]


def test_set_detects_values_changed_back_by_the_app(wh, pace_values, monkeypatch) -> None:
    old = copy.deepcopy(client.player_data(auth.session()))

    def app_reverts(seconds):
        wh.stored = copy.deepcopy(old)   # the open app writes its own copy over ours

    monkeypatch.setattr(profile, "_sleep", app_reverts)
    with pytest.raises(PaceError) as e:
        run(profile.set_profile(ftp=255, weight_kg=None, dry_run=False, today=TODAY))
    assert e.value.code == "internal" and "changed them back" in e.value.message
    assert "app" in e.value.hint
