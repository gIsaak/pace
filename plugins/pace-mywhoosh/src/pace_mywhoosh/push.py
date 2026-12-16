"""`mywhoosh push` / `unpush`: plan sessions as MyWhoosh custom workouts with a calendar entry.

The plan is saved after every landed MyWhoosh write (spec "Push and unpush", steps 1-7), and the workout
`Id` before its upload, so a lost answer never orphans a workout. Real runs hold core's push lock.
"""

import copy
import time
from datetime import date, datetime
from typing import Any

from pace import plan, planpush
from pace.envelope import PaceError
from pace_mywhoosh import NAME, auth, client, convert

CAL_HOUR = 18
SPORTS = ("cycling",)
FTP_TOLERANCE_W = 1.0
_SHOW_HINT = "List ids with `pace plan show`."


def _err(exc: PaceError) -> dict[str, Any]:
    return {"code": exc.code, "http": exc.http, "message": exc.message, "hint": exc.hint}


def _result(sid: int) -> dict[str, Any]:
    return {"id": sid, "ok": True, "action": None, "steps": [], "error": None, "remote": None,
            "moves_from": None, "session": None}


def _track(res: dict[str, Any], s: dict[str, Any]) -> None:
    res["session"] = copy.deepcopy(s)
    res["remote"] = copy.deepcopy(s.get("remote"))


def convert_session(s: dict[str, Any], *, ftp: float | None, workout_id: int) -> dict[str, Any]:
    """The session's workout as a MyWhoosh custom workout (name: title; description: workout description,
    else purpose, else title)."""
    description = s["workout"].get("description") or s.get("purpose") or s["title"]
    return convert.to_mywhoosh(s["workout"], ftp=ftp, workout_id=workout_id, name=s["title"],
                               description=description)


def calendar_start(day: str) -> int:
    """The session date at CAL_HOUR in the computer's local time zone, as epoch seconds."""
    d = date.fromisoformat(day)
    return int(datetime(d.year, d.month, d.day, CAL_HOUR).timestamp())


def task_body(w: dict[str, Any], day: str) -> dict[str, Any]:
    start = calendar_start(day)
    return {"TaskId": "", "TaskType": "E_Simple_Workout", "TaskStartedTimeEpoc": start,
            "TaskTypeId": str(w["Id"]), "CurDayId": "", "TaskState": "E_NotStarted", "DayNo": 0,
            "TaskEndEpochTime": start + int(w["Time"]), "MapId": 0, "TaskName": w["Name"],
            "TaskDescription": w["Description"], "TotalKilometers": 0, "TotalElevation": 0, "TSS": w["TSS"],
            "SportMode": "E_Cycling"}


def _num(x: Any) -> float | None:
    return round(float(x), 6) if isinstance(x, int | float) and not isinstance(x, bool) else None


def _content(w: dict[str, Any]) -> tuple[Any, ...]:
    steps = w.get("WorkoutStepsArray")
    powers = tuple((_num(s.get("Power")), _num(s.get("StartPower")), _num(s.get("EndPower")))
                   for s in steps if isinstance(s, dict)) if isinstance(steps, list) else None
    return w.get("Name"), _num(w.get("Time")), powers


class _Batch:
    """What one batch reads once: the token, MyWhoosh's FTP, the listed workout ids; and the ids it issued."""

    def __init__(self, dry_run: bool) -> None:
        self.dry_run = dry_run
        self._sess: auth.Session | None = None
        self._ftp: tuple[float | None] | None = None
        self._listed: set[Any] | None = None
        self.issued: set[int] = set()
        self.planned_new = 0  # dry run: new pushes previewed so far, each taking a slot

    def sess(self) -> auth.Session:
        if self._sess is None:
            self._sess = auth.session()
        return self._sess

    def ftp(self) -> float | None:
        if self._ftp is None:
            self._ftp = (client.ftp(self.sess()),)
        return self._ftp[0]

    def new_id(self) -> int:
        if self._listed is None:
            self._listed = {w.get("Id") for w in client.list_workouts(self.sess())}
        wid = int(time.time())
        while wid in self._listed or wid in self.issued:
            wid += 1
        self.issued.add(wid)
        return wid


def _ftp_changed(stored: Any, current: float | None) -> bool:
    if current is None or not isinstance(stored, int | float) or isinstance(stored, bool):
        return False
    return abs(current - stored) >= FTP_TOLERANCE_W


def _push_one(res: dict[str, Any], sid: int, b: _Batch, *, force: bool, today: date) -> None:
    s, moves_from = plan.check_pushable(plan.load(), sid, NAME, sports=SPORTS, today=today, dry_run=b.dry_run)
    _track(res, s)
    res["moves_from"] = moves_from
    remote = s.get("remote") if plan.pushed_to(s) == NAME else None
    ids = dict(remote["ids"]) if remote else {}
    # 1. skip only a pushed session with no re-push reason
    if remote and s["status"] == "pushed" and not plan.is_stale(s) and not force:
        if not (remote.get("active") and _ftp_changed(ids.get("ftp"), b.ftp())):
            res["action"] = "skipped"
            return
    res["action"] = "pushed"
    repush = ids.get("workout_id") is not None
    # 2. FTP and conversion (a refusal is bad_args)
    ftp = b.ftp()
    w = convert_session(s, ftp=ftp, workout_id=0)
    # 3. slots
    sess = b.sess()
    free = client.credits(sess) - b.planned_new
    if not repush and free <= 0:
        in_use = len(client.list_workouts(sess))
        raise PaceError("bad_args", f"session {sid}: no free MyWhoosh workout slot ({in_use} in use)",
                        hint=client.SLOT_HINT)
    # 5 (chosen before the writes so the dry run shows it). The Id: kept on a re-push, else a new one.
    wid = int(ids["workout_id"]) if repush else b.new_id()
    w["Id"] = wid
    body = task_body(w, s["date"])
    snap = {"date": s["date"], "workout": copy.deepcopy(s["workout"])}
    if b.dry_run:
        if not repush:
            b.planned_new += 1
        if repush and ids.get("task_id"):
            res["steps"].append({"step": "delete_task", "id": ids["task_id"]})
        res["steps"] += [{"step": "upload", "id": wid}, {"step": "create_task", "id": None}]
        res["preview"] = {"workout": w, "task": body, "ftp": ftp, "free_slots": max(free, 0)}
        return
    # 4. a re-push removes the old calendar entry first; the plan then says planned, no task
    if repush and ids.get("task_id"):
        found = client.delete_task(sess, ids["task_id"])
        res["steps"].append({"step": "delete_task", "id": ids["task_id"], "found": found})
        ids["task_id"] = None
        _track(res, plan.mark_pushed(sid, NAME, ids, active=True, status="planned"))
    # 5. save the Id before the upload: a retry overwrites it, an unpush deletes it
    ids = {"workout_id": wid, "task_id": None, "ftp": ftp}
    _track(res, plan.mark_pushed(sid, NAME, ids, active=True, snapshot=snap, status="planned"))
    recorded = (f"Workout {wid} is recorded in the plan, so nothing is orphaned: push again to overwrite it, or"
                f" `pace mywhoosh unpush {sid}` to delete it.")
    # 6. upload, then wait until the list shows exactly this version
    try:
        client.upload_workout(sess, w)
    except PaceError as exc:
        if exc.code in ("network", "internal", "rate_limited"):
            raise PaceError(exc.code, exc.message, exc.http, recorded) from None
        if exc.code == "rejected" and not repush:
            # definitely refused: MyWhoosh never created the workout, so leave no record of it
            _track(res, plan.clear_pushed(sid, NAME))
        raise
    res["steps"].append({"step": "upload", "id": wid})
    want = _content(w)
    if not client.wait_workouts(sess, lambda ws: any(x.get("Id") == wid and _content(x) == want for x in ws)):
        raise PaceError("internal", f"upload of workout {wid} not confirmed: the workout list does not show it",
                        hint=recorded)
    # 7. calendar entry, then pushed
    task_id = client.create_task(sess, body)
    res["steps"].append({"step": "create_task", "id": task_id})
    ids["task_id"] = task_id
    try:
        _track(res, plan.mark_pushed(sid, NAME, ids, active=True, status="pushed"))
    except PaceError as exc:
        raise PaceError(exc.code, exc.message, exc.http,
                        f"Calendar entry {task_id} is on MyWhoosh but not in the plan; delete it in the app,"
                        " then push again.") from None


def _absent(wid: int):
    return lambda ws: all(x.get("Id") != wid for x in ws)


def _unpush_one(res: dict[str, Any], sid: int, b: _Batch, *, today: date) -> None:
    s = next((x for x in plan.load()["sessions"] if x["id"] == sid), None)
    if s is None:
        raise PaceError("not_found", f"no session with id {sid}", hint=_SHOW_HINT)
    _track(res, s)
    if plan.garmin_horizon(s) < today.isoformat():
        raise PaceError("bad_args", f"session {sid} is in the past ({s['date']}); past sessions are never unpushed",
                        hint="`pace mywhoosh sync` frees the workouts of past sessions.")
    where = plan.pushed_to(s)
    if where is None:
        res["action"] = "noop"
        return
    if where != NAME:
        raise PaceError("bad_args", f"session {sid} is pushed to {where}", hint=plan.unpush_hint([s]))
    res["action"] = "unpushed"
    remote = s["remote"]
    ids = dict(remote["ids"])
    wid, task_id = ids.get("workout_id"), ids.get("task_id")
    sess = b.sess()
    if b.dry_run:
        if task_id:
            res["steps"].append({"step": "delete_task", "id": task_id})
        if wid is not None:
            res["steps"].append({"step": "delete_workout", "id": wid})
            res["preview"] = {"workout_listed": not _absent(wid)(client.list_workouts(sess))}
        return
    if task_id:
        found = client.delete_task(sess, task_id)
        res["steps"].append({"step": "delete_task", "id": task_id, "found": found})
        ids["task_id"] = None
        _track(res, plan.mark_pushed(sid, NAME, ids, active=bool(remote.get("active")), status="planned"))
    if wid is not None:
        client.delete_workout(sess, wid)
        res["steps"].append({"step": "delete_workout", "id": wid})
        if not client.wait_workouts(sess, _absent(wid)):
            raise PaceError("internal", f"delete not confirmed: workout {wid} is still listed on MyWhoosh",
                            hint=f"The plan still records it; run `pace mywhoosh unpush {sid}` again in a minute.")
    _track(res, plan.clear_pushed(sid, NAME))


def _finish(results: list[dict[str, Any]], dry_run: bool) -> dict[str, Any]:
    """Batch result; raises the first error when every session failed and no step completed (as `plan push`)."""
    failed = [r for r in results if not r["ok"]]
    if results and len(failed) == len(results) and not any(r["steps"] for r in results):
        e = failed[0]["error"]
        raise PaceError(e["code"], e["message"], e["http"], e["hint"])
    out: dict[str, Any] = {"results": results, "done": len(results) - len(failed), "failed": len(failed)}
    if dry_run:
        out["dry_run"] = True
    return out


def _run(ids: list[int], dry_run: bool, one) -> dict[str, Any]:
    b = _Batch(dry_run)
    results = []
    for sid in dict.fromkeys(ids):
        res = _result(sid)
        try:
            one(res, sid, b)
        except PaceError as exc:
            res.update(ok=False, error=_err(exc))
        results.append(res)
    return _finish(results, dry_run)


def _batch(ids: list[int], dry_run: bool, one) -> dict[str, Any]:
    if dry_run:
        return _run(ids, dry_run, one)
    with planpush.push_lock():
        return _run(ids, dry_run, one)


async def push_sessions(ids: list[int], *, dry_run: bool, force: bool, today: date) -> dict[str, Any]:
    return _batch(ids, dry_run, lambda res, sid, b: _push_one(res, sid, b, force=force, today=today))


async def unpush_sessions(ids: list[int], *, dry_run: bool, today: date) -> dict[str, Any]:
    return _batch(ids, dry_run, lambda res, sid, b: _unpush_one(res, sid, b, today=today))
