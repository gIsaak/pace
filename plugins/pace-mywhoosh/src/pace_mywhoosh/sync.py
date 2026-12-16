"""`mywhoosh sync`: MyWhoosh rides to Garmin Connect, then free the workout slots of used or past sessions.

Rides are listed newest first inside the window and synced oldest first; each is recorded in `synced.json`
(in the plugin's data folder) as soon as it is done, so a failure mid-batch keeps what landed. A ride's FIT
lives only in a temporary directory, for the length of its upload. The presigned download link is never
logged, returned or put in an error. Cleanup holds core's push lock on real runs.
"""

import gzip
import re
import tempfile
import zlib
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from typing import Any

import pace.upload
from pace import plan, planpush, store
from pace.envelope import PaceError
from pace_mywhoosh import NAME, auth, client, data_dir, http

FIRST_WINDOW_DAYS = 30
SYNCED = "synced.json"
MAX_FAILED_SYNCS = 3
PERMANENT = ("bad_args", "rejected", "endpoint_unavailable")
DONE = ("uploaded", "noop", "unsyncable")
FIT_NAME = "mywhoosh-ride.fit"
_EMPTY: dict[str, Any] = {"rides": {}}
_DURATION = re.compile(r"^(\d+):([0-5]\d):([0-5]\d)(?:\.\d+)?$")


def _err(exc: PaceError) -> dict[str, Any]:
    return {"code": exc.code, "http": exc.http, "message": exc.message, "hint": exc.hint}


def _num(x: Any) -> bool:
    return isinstance(x, int | float) and not isinstance(x, bool)


# --- the record -----------------------------------------------------------------------------------


def _path() -> Path:
    return data_dir() / SYNCED


def _load() -> dict[str, Any]:
    path = _path()
    record = store.load_json(path, _EMPTY, "MyWhoosh sync record")
    if not isinstance(record.get("rides"), dict) or not all(isinstance(e, dict) for e in record["rides"].values()):
        raise PaceError("internal", "the MyWhoosh sync record has an unexpected shape",
                        hint=f"Inspect or move {path}; the next sync then starts from the last "
                             f"{FIRST_WINDOW_DAYS} days.")
    return record


def _parse_start(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _local_midnight(d: date) -> datetime:
    return datetime.combine(d, dtime()).astimezone(UTC)


def window_start(record: dict[str, Any], since: date | None, today: date) -> datetime:
    """Where the ride window starts (aware UTC): `since` (local midnight); else the oldest `failed` ride; else
    just after the newest `uploaded`/`noop`/`unsyncable` one; else `FIRST_WINDOW_DAYS` before today."""
    if since is not None:
        return _local_midnight(since)
    rides = record.get("rides") if isinstance(record, dict) else None
    entries = [e for e in rides.values() if isinstance(e, dict)] if isinstance(rides, dict) else []

    def starts(outcomes: tuple[str, ...]) -> list[datetime]:
        found = (_parse_start(e.get("start")) for e in entries if e.get("outcome") in outcomes)
        return [s for s in found if s is not None]

    if failed := starts(("failed",)):
        return min(failed)
    if done := starts(DONE):
        return max(done) + timedelta(seconds=1)
    return _local_midnight(today - timedelta(days=FIRST_WINDOW_DAYS))


# --- rides ----------------------------------------------------------------------------------------


def _fid_ok(fid: Any) -> bool:
    return (isinstance(fid, str) and fid.strip() != "") or (isinstance(fid, int) and not isinstance(fid, bool))


def _list_new(sess: auth.Session, record: dict[str, Any], window: datetime,
              warnings: list[str]) -> list[tuple[Any, dict[str, Any], datetime]]:
    """New rides in the window, oldest first, as (activityFileId, item, start)."""
    found: dict[str, tuple[Any, dict[str, Any], datetime]] = {}
    unusable = 0
    page = 1
    while True:
        data = client.list_activities(sess, page)
        older = False
        for item in data["results"]:
            fid, start = item.get("activityFileId"), _parse_start(item.get("startDatetime"))
            if not _fid_ok(fid) or start is None:
                unusable += 1
                continue
            if start < window:
                older = True
                continue
            if record["rides"].get(str(fid), {}).get("outcome") not in DONE:
                found.setdefault(str(fid), (fid, item, start))
        if older or not data["results"] or page >= data["totalPages"]:
            break
        page += 1
    if unusable:
        warnings.append(f"{unusable} ride(s) in the MyWhoosh activity list have no activityFileId or start time;"
                        " skipped.")
    return sorted(found.values(), key=lambda x: x[2])


def _duration(value: Any) -> str | None:
    m = _DURATION.match(value) if isinstance(value, str) else None
    return f"{int(m[1]):02d}:{m[2]}:{m[3]}" if m else None


def _ride_entry(fid: Any, item: dict[str, Any], start: datetime) -> dict[str, Any]:
    title, dist = item.get("title"), item.get("distance")
    return {"file_id": str(fid), "start": _iso(start),
            "title": title.strip() if isinstance(title, str) and title.strip() else None,
            "duration": _duration(item.get("rideDuration")),
            "distance_km": round(float(dist), 2) if _num(dist) else None,
            "outcome": None, "garmin_id": None, "duplicate_of": None, "error": None}


def _fit_bytes(raw: bytes, what: str) -> bytes:
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except (OSError, EOFError, zlib.error):
            raise PaceError("internal", f"{what} failed: the gzip body does not unpack") from None
    if raw[8:12] != b".FIT":
        raise PaceError("internal", f"{what} failed: the file is not a FIT file",
                        hint="MyWhoosh sent something else; the next sync tries this ride again.")
    return raw


def _download(sess: auth.Session, fid: Any) -> bytes:
    """The ride's FIT bytes. The link expires in about a minute: on a 403/404 ask for a new one, once."""
    what = "MyWhoosh ride download"
    for attempt in (1, 2):
        try:
            raw = http.fetch(client.download_link(sess, fid), what=what)
        except PaceError as exc:
            if exc.code == "not_found" and attempt == 1:
                continue
            raise
        return _fit_bytes(raw, what)
    raise AssertionError("unreachable")


async def _upload(sess: auth.Session, tmp: Path, fid: Any, title: str | None, dry_run: bool) -> dict[str, Any]:
    raw = _download(sess, fid)
    path = tmp / FIT_NAME
    try:
        path.write_bytes(raw)
        return await pace.upload.upload_file(path, name=title, dry_run=dry_run)
    finally:
        path.unlink(missing_ok=True)


async def _sync_ride(sess: auth.Session, tmp: Path, record: dict[str, Any], fid: Any, item: dict[str, Any],
                     start: datetime, dry_run: bool, warnings: list[str]) -> dict[str, Any]:
    entry = _ride_entry(fid, item, start)
    key = entry["file_id"]
    before = record["rides"].get(key) or {}
    attempts = (before.get("attempts") if _num(before.get("attempts")) else 0) + 1
    reason = None
    try:
        res = await _upload(sess, tmp, fid, entry["title"], dry_run)
    except PaceError as exc:
        entry["error"] = _err(exc)
        permanent = exc.code in PERMANENT
        entry["outcome"] = "unsyncable" if permanent or attempts >= MAX_FAILED_SYNCS else "failed"
        reason = f"{exc.code}: {exc.message}"
        if entry["outcome"] == "unsyncable" and not permanent:
            reason = f"failed on {attempts} syncs; last {reason}"
    else:
        if dry_run:
            payload = res.get("payload") or {}
            entry["duplicate_of"] = payload.get("duplicate_of")
            entry["outcome"] = "would_skip" if payload.get("would") == "skip" else "would_upload"
        elif res.get("action") == "noop":
            entry["outcome"], entry["duplicate_of"] = "noop", res.get("duplicate_of")
            reason = "already on Garmin Connect"
        else:
            entry["outcome"], entry["garmin_id"] = "uploaded", res.get("id")
        warnings += [f"ride {key}: {w}" for w in res.get("warnings") or [] if isinstance(w, str)]
    if not dry_run:
        record["rides"][key] = {"outcome": entry["outcome"], "garmin_id": entry["garmin_id"],
                                "duplicate_of": entry["duplicate_of"], "start": entry["start"],
                                "title": entry["title"], "reason": reason, "attempts": attempts}
        store.save_json(_path(), record)
    return entry


# --- cleanup --------------------------------------------------------------------------------------


def _ids(s: dict[str, Any]) -> dict[str, Any]:
    ids = (s.get("remote") or {}).get("ids")
    return ids if isinstance(ids, dict) else {}


def _holding(sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """MyWhoosh sessions whose workout is still recorded (non-null `workout_id`), by date."""
    held = [s for s in sessions if plan.pushed_to(s) == NAME and _ids(s).get("workout_id") is not None]
    return sorted(held, key=lambda s: (s["date"], s["id"]))


def cleanup_candidates(sessions: list[dict[str, Any]], tasks: list[dict[str, Any]],
                       today: date) -> list[dict[str, Any]]:
    """MyWhoosh sessions holding a workout whose calendar task is `E_Completed`, or whose push horizon
    (`garmin_horizon`, a local date) is before `today`: `{"session_id", "workout_id", "reason"}`."""
    states = {t.get("TaskId"): t.get("TaskState") for t in tasks if isinstance(t, dict)}
    out = []
    for s in _holding(sessions):
        ids = _ids(s)
        if ids.get("task_id") and states.get(ids["task_id"]) == "E_Completed":
            reason = "completed"
        elif plan.garmin_horizon(s) < today.isoformat():
            reason = "past"
        else:
            continue
        out.append({"session_id": s["id"], "workout_id": ids["workout_id"], "reason": reason})
    return out


def _tasks(sess: auth.Session, held: list[dict[str, Any]], today: date, warnings: list[str]) -> list[dict[str, Any]]:
    """The calendar around the sessions not past yet (only those can be cleaned for a completed task)."""
    need = [s for s in held if _ids(s).get("task_id") and plan.garmin_horizon(s) >= today.isoformat()]
    if not need:
        return []
    days = [date.fromisoformat(d) for s in need for d in (s["date"], plan.garmin_horizon(s))]
    start = int(datetime.combine(min(days) - timedelta(days=1), dtime()).timestamp())
    end = int(datetime.combine(max(days) + timedelta(days=2), dtime()).timestamp())
    try:
        return client.list_tasks(sess, start, end)
    except PaceError as exc:
        warnings.append(f"Calendar not read ({exc.code}: {exc.message}); only past sessions were checked for"
                        " cleanup.")
        return []


def _free(sess: auth.Session, sid: int, wid: int, ids: dict[str, Any]) -> None:
    client.delete_workout(sess, wid)
    if not client.wait_workouts(sess, lambda ws: all(x.get("Id") != wid for x in ws)):
        raise PaceError("internal", f"delete not confirmed: workout {wid} is still listed on MyWhoosh",
                        hint="The plan still records it; the next `pace mywhoosh sync` tries again.")
    plan.mark_pushed(sid, NAME, {**ids, "workout_id": None}, active=False)


def _cleanup_locked(sess: auth.Session, today: date, dry_run: bool, warnings: list[str]) -> list[dict[str, Any]]:
    held = _holding(plan.load()["sessions"])
    if not held:
        return []
    by_id = {s["id"]: s for s in held}
    out = []
    for c in cleanup_candidates(held, _tasks(sess, held, today, warnings), today):
        entry = {**c, "ok": True, "error": None}
        out.append(entry)
        if dry_run:
            continue
        try:
            _free(sess, c["session_id"], c["workout_id"], _ids(by_id[c["session_id"]]))
        except PaceError as exc:
            entry.update(ok=False, error=_err(exc))
    return out


def _cleanup(sess: auth.Session, today: date, dry_run: bool, warnings: list[str]) -> list[dict[str, Any]]:
    if dry_run:
        return _cleanup_locked(sess, today, dry_run, warnings)
    try:
        with planpush.push_lock():
            return _cleanup_locked(sess, today, dry_run, warnings)
    except PaceError as exc:
        warnings.append(f"Cleanup not done ({exc.code}: {exc.message}); the next sync tries again.")
        return []


# --- the command ----------------------------------------------------------------------------------


async def sync(*, since: date | None, dry_run: bool, today: date) -> dict[str, Any]:
    """Sync new rides (oldest first), then free used workout slots. A dry run uploads, deletes and records
    nothing; it downloads the rides only for Garmin's duplicate check."""
    sess = auth.session()
    warnings: list[str] = []
    record = _load()
    new = _list_new(sess, record, window_start(record, since, today), warnings)
    rides = []
    if new:
        with tempfile.TemporaryDirectory(prefix="pace-mywhoosh-") as tmp:
            for fid, item, start in new:
                rides.append(await _sync_ride(sess, Path(tmp), record, fid, item, start, dry_run, warnings))
    out: dict[str, Any] = {"rides": rides, "cleanup": _cleanup(sess, today, dry_run, warnings),
                           "warnings": warnings}
    if dry_run:
        out["dry_run"] = True
    return out
