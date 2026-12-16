"""mywhoosh push / unpush: state saved after every landed step, polls, slots, dry runs, the push lock."""

import asyncio
import contextlib
import copy
import io
import json
import os
import sys
import time
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import requests
from mywhoosh_fakes import jwt, resp
from typer.testing import CliRunner

import pace.cli
from pace import plan, planpush
from pace.envelope import PaceError
from pace_mywhoosh import auth, push
from pace_mywhoosh.cli import plugin

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))
from plugin_fakes import FakeEP, attached  # noqa: E402

TODAY = date(2026, 12, 1)
DAY = "2026-12-20"

PLAYER_URL = "https://services.mywhoosh.com/http-service/v1/player/player-data"
UPLOAD_URL = "https://coaching.mywhoosh.com/api/v2/client/custom-workout-upload"
LIST_URL = "https://coaching.mywhoosh.com/api/v2/client/custom-workout-upload/0"
CREDITS_URL = "https://coaching.mywhoosh.com/api/v2/client/my-credits"
TASK_CREATE_URL = "https://service14.mywhoosh.com/v1/task/create"
TASK_URL = "https://service14.mywhoosh.com/v1/task/"
ZIP_URL = "https://cdn.example.test/workouts.zip"

WK = {"name": "Sweet spot", "sport": "cycling", "description": "Two blocks",
      "steps": [{"type": "warmup", "duration": "10m", "target": {"power": "125-175"}},
                {"type": "interval", "duration": "20m", "target": {"power": "220-230"}}]}


def _zip(workouts: list[dict]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for w in workouts:
            z.writestr(f"{w['Id']}.json", json.dumps(w))
    return buf.getvalue()


def _bytes(body: bytes) -> requests.Response:
    r = requests.Response()
    r.status_code = 200
    r._content = body
    return r


class FakeWhoosh:
    """A tiny MyWhoosh: workouts, credits, calendar tasks and the player FTP, served through the fake HTTP."""

    def __init__(self, http, *, ftp: float = 250.0, credits: int = 10) -> None:
        self.http = http
        self.ftp, self.credits = ftp, credits
        self.workouts: dict[int, dict] = {}
        self.tasks: dict[str, dict] = {}
        self.uploads: list[dict] = []
        self.lag_after_write = 0      # list calls that still show the state from before a write
        self.ignore_deletes = False   # a lost async delete: answered, never applied
        self.on_upload = None         # callable(workout) run before the upload answers
        self.upload_answer = None     # callable(workout) -> Response/exception overriding the answer
        self.task_answer = None       # callable(body) -> Response/exception overriding the answer
        self._views: list[list[dict]] = []
        self._zips: dict[str, bytes] = {}
        self._next_task = 1
        http.route("POST", PLAYER_URL, self._player)
        http.route("GET", CREDITS_URL, lambda *a, **k: resp(200, json={"data": {"CurrentCredits": self.credits}}))
        http.route("POST", UPLOAD_URL, self._upload)
        http.route("GET", LIST_URL, self._list)
        http.route("GET", ZIP_URL, lambda m, url, **k: _bytes(self._zips[url]))
        http.route("DELETE", LIST_URL + "/", self._delete_workout)
        http.route("POST", TASK_CREATE_URL, self._create_task)
        http.route("DELETE", TASK_URL, self._delete_task)

    def _player(self, method, url, **kw):
        body = kw["json"]
        assert body["Action"] == 1052 and body["WhooshId"] == "u1" and body["Authorization"] == ""
        assert body["DeviceId"] == auth.device_id() and body["CorrelationId"]
        return resp(200, json={"PlayerDataStruct": {"PlayerPersonalStruct": {"FtpPlayer": self.ftp}},
                               "PlayerGameData": {}})

    def _snapshot(self) -> None:
        state = [copy.deepcopy(w) for w in self.workouts.values()]
        self._views.extend([state] * self.lag_after_write)

    def _upload(self, method, url, **kw):
        body = kw["json"]
        assert body["SportsModeType"] == 0 and len(body["WorkoutsData"]) == 1
        w = body["WorkoutsData"][0]
        self.uploads.append(copy.deepcopy(w))
        if self.on_upload:
            self.on_upload(w)
        if self.upload_answer:
            answer = self.upload_answer(w)
            if answer is not None:
                return answer
        return self.store(w)

    def store(self, w):
        if w["Id"] not in self.workouts:
            if self.credits <= 0:
                return resp(201, json={"status": False, "message": "Not enough credits"})
            self.credits -= 1
        self._snapshot()
        self.workouts[w["Id"]] = copy.deepcopy(w)
        return resp(201, json={"status": True, "message": "Custom workout is being uploaded."})

    def _list(self, method, url, **kw):
        shown = self._views.pop(0) if self._views else list(self.workouts.values())
        if not shown:
            return resp(400, json={"message": "No workouts found"})
        key = f"{ZIP_URL}?v={len(self._zips)}"
        self._zips[key] = _zip(shown)
        return resp(200, json={"data": {"workoutCount": len(shown), "workoutZipUrl": key}})

    def _delete_workout(self, method, url, **kw):
        wid = int(url.rsplit("/", 1)[1])
        if wid not in self.workouts:
            return resp(404, json={"status": False, "message": "Workout not found"})
        if not self.ignore_deletes:
            self._snapshot()
            del self.workouts[wid]
            self.credits += 1
        return resp(200, json={"status": True, "message": "Custom workout is being deleted."})

    def _create_task(self, method, url, **kw):
        body = kw["json"]
        if self.task_answer:
            answer = self.task_answer(body)
            if answer is not None:
                return answer
        tid = f"task-{self._next_task}"
        self._next_task += 1
        self.tasks[tid] = copy.deepcopy(body)
        return resp(200, json={"data": {**body, "TaskId": tid}})

    def _delete_task(self, method, url, **kw):
        tid = url.rsplit("/", 1)[1]
        if tid not in self.tasks:
            return resp(404, json={"status": False, "message": "TASK_NOT_FOUND_TASK_DELETION"})
        del self.tasks[tid]
        return resp(200, json={"status": True, "data": {"id": tid}})

    def kinds(self) -> list[str]:
        out = []
        for method, url, _ in self.http.calls:
            if url == PLAYER_URL:
                out.append("player")
            elif url == CREDITS_URL:
                out.append("credits")
            elif method == "POST" and url == UPLOAD_URL:
                out.append("upload")
            elif method == "GET" and url == LIST_URL:
                out.append("list")
            elif url.startswith(ZIP_URL):
                out.append("zip")
            elif method == "DELETE" and url.startswith(LIST_URL + "/"):
                out.append("delete_workout")
            elif url == TASK_CREATE_URL:
                out.append("create_task")
            elif method == "DELETE" and url.startswith(TASK_URL):
                out.append("delete_task")
            else:
                out.append(f"{method} {url}")
        return out


WRITES = {"upload", "delete_workout", "create_task", "delete_task"}


@pytest.fixture
def wh(http) -> FakeWhoosh:
    http.route("POST", auth.LOGIN_URL,
               resp(200, json={"Success": True, "AccessToken": jwt(int(time.time()) + 86400 * 15)}))
    auth.login("a@b.test", "pw")
    http.calls.clear()
    return FakeWhoosh(http)


def _add(day: str = DAY, **kw) -> int:
    item = {"date": day, "sport": "cycling", "title": "Sweet spot", "intensity": "moderate",
            "workout": copy.deepcopy(WK), **kw}
    with plan.transaction() as data:
        return plan.add_sessions(data, [item], today=TODAY)[0]["id"]


def _set(sid: int, **fields) -> None:
    with plan.transaction() as data:
        s = next(x for x in data["sessions"] if x["id"] == sid)
        s.update(copy.deepcopy(fields))
        s["stale"] = plan.is_stale(s)


def _session(sid: int) -> dict:
    return next(s for s in json.loads(plan.plan_path().read_text())["sessions"] if s["id"] == sid)


def _on_mywhoosh(wh: FakeWhoosh, sid: int, *, ftp: float = 250.0, wid: int = 1700000000, task: bool = True,
                 status: str = "pushed", active: bool = True, keep_workout: bool = True) -> dict:
    """Make `sid` look pushed at `ftp`, with its workout (and task) present on the fake MyWhoosh."""
    s = _session(sid)
    w = push.convert_session(s, ftp=ftp, workout_id=wid)
    task_id = None
    if task:
        task_id = "task-old"
        wh.tasks[task_id] = {"TaskTypeId": str(wid)}
    if keep_workout:
        wh.workouts[wid] = w
    ids = {"workout_id": wid if keep_workout else None, "task_id": task_id, "ftp": ftp}
    _set(sid, remote={"plugin": "mywhoosh", "active": active, "ids": ids}, status=status,
         pushed_as={"date": s["date"], "workout": s["workout"]})
    return ids


def _push(ids, *, dry_run=False, force=False) -> dict:
    return asyncio.run(push.push_sessions(ids, dry_run=dry_run, force=force, today=TODAY))


def _unpush(ids, *, dry_run=False) -> dict:
    return asyncio.run(push.unpush_sessions(ids, dry_run=dry_run, today=TODAY))


def _powers(w: dict) -> list[float]:
    return [s["Power"] for s in w["WorkoutStepsArray"]]


# --- push ---------------------------------------------------------------------------------------


def test_push_saves_id_then_uploads_then_schedules(wh) -> None:
    sid = _add()
    seen = {}

    def check_plan(w):
        s = _session(sid)
        seen["remote"] = s["remote"]
        seen["status"] = s["status"]
        seen["id"] = w["Id"]

    wh.on_upload = check_plan
    out = _push([sid])
    assert seen["remote"]["ids"]["workout_id"] == seen["id"] and seen["remote"]["active"] is True
    assert seen["status"] == "planned"
    r = out["results"][0]
    assert r["ok"] is True and r["action"] == "pushed" and out["done"] == 1
    s = _session(sid)
    assert s["status"] == "pushed" and s["remote"]["plugin"] == "mywhoosh" and s["remote"]["active"] is True
    assert set(s["remote"]["ids"]) == {"workout_id", "task_id", "ftp"}
    assert s["remote"]["ids"]["workout_id"] == seen["id"]
    assert s["remote"]["ids"]["task_id"] in wh.tasks and s["remote"]["ids"]["ftp"] == 250.0
    assert s["pushed_as"] == {"date": DAY, "workout": WK} and s["stale"] is False
    assert r["remote"] == s["remote"]
    kinds = [k for k in wh.kinds() if k in WRITES]
    assert kinds == ["upload", "create_task"]
    assert wh.kinds().index("create_task") > max(i for i, k in enumerate(wh.kinds()) if k == "list")
    w = wh.uploads[0]
    assert w["Name"] == "Sweet spot" and w["Description"] == "Two blocks" and w["AuthorName"] == "pace"


def test_push_dry_run_sends_nothing(wh) -> None:
    sid = _add()
    before = plan.plan_path().read_bytes()
    out = _push([sid], dry_run=True)
    assert out["dry_run"] is True
    r = out["results"][0]
    assert r["ok"] is True and r["action"] == "pushed"
    assert not set(wh.kinds()) & WRITES
    p = r["preview"]
    assert set(p) == {"workout", "task", "ftp", "free_slots"}
    assert p["ftp"] == 250.0 and p["free_slots"] == 10
    assert p["workout"]["Name"] == "Sweet spot" and p["task"]["TaskTypeId"] == str(p["workout"]["Id"])
    assert plan.plan_path().read_bytes() == before


def test_dry_run_previews_move_from_garmin(wh) -> None:
    sid = _add()
    _set(sid, garmin={"workout_id": 11, "schedule_id": 12}, status="pushed",
         pushed_as={"date": DAY, "workout": WK})
    out = _push([sid], dry_run=True)
    r = out["results"][0]
    assert r["ok"] is True and r["moves_from"] == "garmin" and "preview" in r
    with pytest.raises(PaceError) as exc:
        _push([sid])
    assert exc.value.code == "bad_args" and f"pace plan unpush {sid}" in exc.value.hint
    assert not set(wh.kinds()) & WRITES


def test_push_refused_when_no_slot(wh) -> None:
    for i in range(10):
        wh.workouts[100 + i] = {"Id": 100 + i, "Name": "Other", "Time": 60, "WorkoutStepsArray": []}
    wh.credits = 0
    sid = _add()
    with pytest.raises(PaceError) as exc:
        _push([sid])
    assert exc.value.code == "bad_args" and "10" in exc.value.message
    assert "unpush" in exc.value.hint
    assert "upload" not in wh.kinds()
    assert _session(sid)["remote"] is None


def test_repush_needs_no_slot(wh) -> None:
    sid = _add()
    ids = _on_mywhoosh(wh, sid)
    wh.credits = 0
    _set(sid, date="2026-12-21")  # moved: stale
    seen = {}
    wh.on_upload = lambda w: seen.update(s=_session(sid), tasks=dict(wh.tasks))
    out = _push([sid])
    assert out["results"][0]["ok"] is True
    assert seen["s"]["status"] == "planned" and seen["s"]["remote"]["ids"]["task_id"] is None
    assert "task-old" not in seen["tasks"]
    assert wh.uploads[0]["Id"] == ids["workout_id"]
    assert "delete_workout" not in wh.kinds()
    kinds = [k for k in wh.kinds() if k in WRITES]
    assert kinds == ["delete_task", "upload", "create_task"]
    s = _session(sid)
    assert s["status"] == "pushed" and s["stale"] is False and s["pushed_as"]["date"] == "2026-12-21"
    assert s["remote"]["ids"]["task_id"] not in (None, "task-old")


def test_ftp_change_repushes_without_force(wh) -> None:
    sid = _add()
    ids = _on_mywhoosh(wh, sid, ftp=250.0)
    wh.ftp = 260.0
    out = _push([sid])
    r = out["results"][0]
    assert r["ok"] is True and r["action"] == "pushed"
    w = wh.uploads[0]
    assert w["Id"] == ids["workout_id"]
    assert w["WorkoutStepsArray"][1]["Power"] == round(225 / 260, 6)
    assert w["WorkoutStepsArray"][0]["StartPower"] == round(125 / 260, 6)
    assert _session(sid)["remote"]["ids"]["ftp"] == 260.0


def test_cleaned_session_not_repushed_for_ftp(wh) -> None:
    sid = _add()
    _on_mywhoosh(wh, sid, ftp=250.0, active=False, keep_workout=False)
    wh.ftp = 260.0
    out = _push([sid])
    assert out["results"][0]["action"] == "skipped"
    assert not set(wh.kinds()) & WRITES


def test_failed_repush_is_retried_without_force(wh) -> None:
    sid = _add()
    _on_mywhoosh(wh, sid, ftp=250.0, task=False, status="planned")
    out = _push([sid])
    r = out["results"][0]
    assert r["ok"] is True and r["action"] == "pushed"
    assert [k for k in wh.kinds() if k in WRITES] == ["upload", "create_task"]
    assert _session(sid)["status"] == "pushed"


def test_unchanged_pushed_session_skipped_unless_force(wh) -> None:
    sid = _add()
    ids = _on_mywhoosh(wh, sid)
    out = _push([sid])
    assert out["results"][0]["action"] == "skipped" and out["results"][0]["ok"] is True
    assert not set(wh.kinds()) & WRITES
    out = _push([sid], force=True)
    assert out["results"][0]["action"] == "pushed"
    assert wh.uploads[0]["Id"] == ids["workout_id"]
    assert _session(sid)["status"] == "pushed"


def test_cleaned_session_repush_needs_slot(wh) -> None:
    sid = _add()
    _on_mywhoosh(wh, sid, active=False, keep_workout=False, task=False)
    _set(sid, date="2026-12-22")
    wh.credits = 0
    with pytest.raises(PaceError) as exc:
        _push([sid])
    assert exc.value.code == "bad_args"
    assert "upload" not in wh.kinds()


def test_lost_upload_answer_retry_overwrites(wh) -> None:
    sid = _add()

    def lost(w):
        wh.store(w)
        return requests.Timeout("read timed out")

    wh.upload_answer = lost
    with pytest.raises(PaceError) as exc:
        _push([sid])
    assert exc.value.code == "network"
    assert "push again" in exc.value.hint
    s = _session(sid)
    first = wh.uploads[0]["Id"]
    assert s["remote"]["ids"]["workout_id"] == first and s["status"] == "planned"
    wh.upload_answer = None
    credits = wh.credits
    out = _push([sid])
    assert out["results"][0]["ok"] is True
    assert wh.uploads[1]["Id"] == first and wh.credits == credits
    assert _session(sid)["status"] == "pushed"


def test_upload_waits_for_new_content(wh) -> None:
    sid = _add()
    _on_mywhoosh(wh, sid, ftp=250.0)
    wh.ftp = 260.0
    wh.lag_after_write = 2
    marks = []
    wh.on_upload = lambda w: marks.append(len(wh.http.calls))
    out = _push([sid])
    assert out["results"][0]["ok"] is True
    kinds = wh.kinds()
    up = marks[0] - 1
    create = kinds.index("create_task")
    assert kinds[up] == "upload"
    assert kinds[up + 1:create].count("list") == 3  # old, old, then new
    assert _powers(wh.workouts[wh.uploads[0]["Id"]]) == _powers(wh.uploads[0])


def test_upload_never_confirmed_fails_with_id_kept(wh) -> None:
    sid = _add()
    wh.upload_answer = lambda w: resp(201, json={"status": True})  # answered, never listed
    r = _push([sid])["results"][0]
    assert r["ok"] is False and r["error"]["code"] == "internal" and "push again" in r["error"]["hint"]
    assert wh.kinds()[wh.kinds().index("upload"):].count("list") == 23
    assert "create_task" not in wh.kinds()
    s = _session(sid)
    assert s["remote"]["ids"]["workout_id"] == wh.uploads[0]["Id"] and s["status"] == "planned"


@pytest.fixture
def new_york(monkeypatch):
    original = os.environ.get("TZ")
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    yield
    if original is None:
        monkeypatch.delenv("TZ")
    else:
        monkeypatch.setenv("TZ", original)
    time.tzset()


def test_calendar_start_is_local_18h(wh, new_york) -> None:
    sid = _add()
    _push([sid])
    body = next(iter(wh.tasks.values()))
    start = int(datetime(2026, 12, 20, 18).timestamp())
    assert start == int(datetime(2026, 12, 20, 23, tzinfo=UTC).timestamp())  # the zone is in effect
    assert body["TaskStartedTimeEpoc"] == start
    w = wh.uploads[0]
    assert body["TaskEndEpochTime"] == start + w["Time"]
    assert body["TaskTypeId"] == str(w["Id"]) and body["SportMode"] == "E_Cycling"
    assert body["TaskType"] == "E_Simple_Workout" and body["TaskState"] == "E_NotStarted"
    assert body["TaskName"] == w["Name"] and body["TaskDescription"] == w["Description"]
    assert body["TSS"] == w["TSS"] and body["TaskId"] == ""
    assert push.CAL_HOUR == 18


def test_failure_after_upload_keeps_workout_id(wh) -> None:
    sid = _add()
    wh.task_answer = lambda body: resp(500, text="<html>oops</html>")
    out = _push([sid])
    r = out["results"][0]
    assert r["ok"] is False and r["error"]["code"] == "network"
    s = _session(sid)
    first = wh.uploads[0]["Id"]
    assert s["remote"]["ids"]["workout_id"] == first and s["status"] == "planned"
    assert s["remote"]["ids"]["task_id"] is None
    wh.task_answer = None
    out = _push([sid])
    assert out["results"][0]["ok"] is True
    assert wh.uploads[1]["Id"] == first
    s = _session(sid)
    assert s["status"] == "pushed" and s["remote"]["ids"]["task_id"] in wh.tasks


def test_push_401_mid_batch_keeps_landed_state(wh) -> None:
    a, b = _add(), _add(day="2026-12-21")
    count = {"n": 0}

    def second_fails(w):
        count["n"] += 1
        return resp(401) if count["n"] == 2 else None

    wh.upload_answer = second_fails
    out = _push([a, b])
    ra, rb = out["results"]
    assert ra["ok"] is True and _session(a)["status"] == "pushed"
    assert rb["ok"] is False and rb["error"]["code"] == "auth_required"
    assert "pace mywhoosh login" in rb["error"]["hint"]
    assert out["done"] == 1 and out["failed"] == 1
    assert _session(b)["status"] == "planned"


def test_new_ids_are_unique(wh) -> None:
    now = int(time.time())
    wh.workouts[now] = {"Id": now, "Name": "Other", "Time": 60, "WorkoutStepsArray": []}
    a, b = _add(), _add(day="2026-12-21")
    _push([a, b])
    ids = [w["Id"] for w in wh.uploads]
    assert len(set(ids)) == 2 and now not in ids


def test_conversion_refusal_is_bad_args(wh) -> None:
    sid = _add(workout={"name": "Open", "sport": "cycling", "steps": [{"type": "interval", "open": True}]})
    with pytest.raises(PaceError) as exc:
        _push([sid])
    assert exc.value.code == "bad_args"
    assert not set(wh.kinds()) & WRITES


def test_push_holds_push_lock(wh, monkeypatch) -> None:
    entered = []

    @contextlib.contextmanager
    def recording():
        entered.append(True)
        yield

    monkeypatch.setattr(planpush, "push_lock", recording)
    sid = _add()
    _push([sid], dry_run=True)
    assert entered == []
    _push([sid])
    assert entered == [True]
    _unpush([sid], dry_run=True)
    assert entered == [True]
    _unpush([sid])
    assert entered == [True, True]


# --- unpush -------------------------------------------------------------------------------------


def test_unpush_deletes_task_then_workout_and_clears(wh) -> None:
    a = _add()
    _on_mywhoosh(wh, a)
    out = _unpush([a])
    r = out["results"][0]
    assert r["ok"] is True and r["action"] == "unpushed"
    assert [k for k in wh.kinds() if k in WRITES] == ["delete_task", "delete_workout"]
    s = _session(a)
    assert s["status"] == "planned" and s["remote"] is None and s["pushed_as"] is None
    assert wh.workouts == {} and wh.tasks == {}
    # already gone on MyWhoosh (404s): still done
    b = _add(day="2026-12-21")
    _on_mywhoosh(wh, b, wid=1700000500)
    wh.workouts.clear()
    wh.tasks.clear()
    out = _unpush([b])
    assert out["results"][0]["ok"] is True
    assert _session(b)["remote"] is None


def test_unpush_waits_until_deleted(wh) -> None:
    a = _add()
    _on_mywhoosh(wh, a)
    wh.lag_after_write = 1
    out = _unpush([a])
    assert out["results"][0]["ok"] is True
    kinds = wh.kinds()
    assert kinds[kinds.index("delete_workout") + 1:].count("list") == 2
    assert _session(a)["remote"] is None
    # never disappears: remote kept, not ok
    b = _add(day="2026-12-21")
    ids = _on_mywhoosh(wh, b, wid=1700000600)
    wh.lag_after_write = 0
    wh.ignore_deletes = True
    wh.http.calls.clear()
    out = _unpush([b])
    r = out["results"][0]
    assert r["ok"] is False and r["error"]["code"] == "internal"
    assert "delete not confirmed" in r["error"]["message"]
    assert wh.kinds().count("list") == 23
    s = _session(b)
    assert s["remote"] is not None and s["remote"]["ids"]["workout_id"] == ids["workout_id"]
    assert s["remote"]["ids"]["task_id"] is None and s["status"] == "planned"


def test_unpush_refuses_past_session(wh) -> None:
    sid = _add(day="2026-11-20")
    _set(sid, remote={"plugin": "mywhoosh", "active": True, "ids": {"workout_id": 5, "task_id": "t", "ftp": 250.0}},
         status="pushed", pushed_as={"date": "2026-11-20", "workout": WK})
    with pytest.raises(PaceError) as exc:
        _unpush([sid])
    assert exc.value.code == "bad_args" and "past" in exc.value.message
    assert not set(wh.kinds()) & WRITES
    # moved into the past after the push: its workout still sits on a future day, so unpush goes ahead
    moved = _add(day="2026-11-21")
    _set(moved, remote={"plugin": "mywhoosh", "active": True,
                        "ids": {"workout_id": None, "task_id": None, "ftp": 250.0}},
         status="pushed", pushed_as={"date": DAY, "workout": WK})
    assert _unpush([moved])["results"][0]["ok"] is True


def test_unpush_of_unpushed_session_is_noop(wh) -> None:
    sid = _add()
    out = _unpush([sid])
    assert out["results"][0]["action"] == "noop" and out["results"][0]["ok"] is True
    assert wh.http.calls == []


def test_unpush_refuses_session_on_garmin(wh) -> None:
    sid = _add()
    _set(sid, garmin={"workout_id": 11, "schedule_id": 12}, status="pushed", pushed_as={"date": DAY, "workout": WK})
    with pytest.raises(PaceError) as exc:
        _unpush([sid])
    assert exc.value.code == "bad_args" and f"pace plan unpush {sid}" in exc.value.hint


def test_unpush_dry_run_sends_nothing(wh) -> None:
    sid = _add()
    _on_mywhoosh(wh, sid)
    before = plan.plan_path().read_bytes()
    out = _unpush([sid], dry_run=True)
    assert out["dry_run"] is True and out["results"][0]["action"] == "unpushed"
    assert not set(wh.kinds()) & WRITES
    assert plan.plan_path().read_bytes() == before


# --- CLI ----------------------------------------------------------------------------------------


def test_cli_push_and_unpush_dry_run(wh) -> None:
    sid = _add(day=date.today().isoformat())
    with attached(FakeEP("mywhoosh", lambda: plugin)):
        r = CliRunner()
        out = r.invoke(pace.cli.app, ["mywhoosh", "push", str(sid), "--dry-run"]).stdout
        lines = [ln for ln in out.splitlines() if ln.strip()]
        assert len(lines) == 1
        env = json.loads(lines[0])
        assert env["ok"] is True and env["data"]["dry_run"] is True
        out = r.invoke(pace.cli.app, ["mywhoosh", "unpush", str(sid), "--dry-run"]).stdout
        env = json.loads(out.strip())
        assert env["ok"] is True and env["data"]["results"][0]["action"] == "noop"
    assert not set(wh.kinds()) & WRITES
    by_name = {c["name"]: c for c in plugin.commands}
    assert by_name["mywhoosh push"]["write"] is True and by_name["mywhoosh unpush"]["write"] is True
    assert "credits" in by_name["mywhoosh push"]["help"] and "workout list" in by_name["mywhoosh push"]["help"]


# --- client details -----------------------------------------------------------------------------


def test_list_workouts_retries_zip_403_then_empty_on_400(wh) -> None:
    from pace_mywhoosh import client

    wh.workouts[5] = {"Id": 5, "Name": "W", "Time": 60, "WorkoutStepsArray": []}
    count = {"n": 0}

    def flaky(method, url, **kw):
        count["n"] += 1
        return resp(403, text="denied") if count["n"] < 3 else _bytes(wh._zips[url])

    wh.http.route("GET", ZIP_URL + "?v", flaky)  # longer prefix: overrides
    assert [w["Id"] for w in client.list_workouts(auth.session())] == [5]
    assert wh.kinds().count("list") == 3 and count["n"] == 3
    wh.workouts.clear()
    assert client.list_workouts(auth.session()) == []


def test_delete_task_only_task_not_found_is_gone(wh) -> None:
    from pace_mywhoosh import client

    assert client.delete_task(auth.session(), "missing") is False
    wh.http.route("DELETE", TASK_URL + "x", resp(404, json={"message": "Route not found"}))
    with pytest.raises(PaceError) as exc:
        client.delete_task(auth.session(), "x")
    assert exc.value.code == "rejected"


def test_upload_without_credit_is_rejected_with_slot_hint(wh) -> None:
    from pace_mywhoosh import client

    wh.credits = 0
    with pytest.raises(PaceError) as exc:
        client.upload_workout(auth.session(), {"Id": 9})
    assert exc.value.code == "rejected" and "slot" in exc.value.message and "unpush" in exc.value.hint


def test_list_tasks_sends_epoch_range(wh) -> None:
    from pace_mywhoosh import client

    wh.http.route("GET", TASK_URL + "date-range-task-list",
                  resp(200, json={"data": {"taskList": [{"TaskId": "t1"}]}}))
    assert client.list_tasks(auth.session(), 100, 200) == [{"TaskId": "t1"}]
    assert wh.http.calls[-1][2]["params"] == {"startDate": 100, "endDate": 200}
