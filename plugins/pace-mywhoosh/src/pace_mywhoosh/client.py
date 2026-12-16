"""MyWhoosh API calls (URLs and bodies as the spec's API reference). Every call goes through `http`.

Shape errors name the call and never echo a response value.
"""

import io
import json
import re
import time
import uuid
import zipfile
from collections.abc import Callable
from typing import Any

from pace.envelope import PaceError
from pace_mywhoosh import auth, http
from pace_mywhoosh.auth import Session

PLAYER_URL = "https://services.mywhoosh.com/http-service/v1/player/player-data"
COACHING = "https://coaching.mywhoosh.com/api/v2/client"
WORKOUT_UPLOAD_URL = f"{COACHING}/custom-workout-upload"
WORKOUT_LIST_URL = f"{COACHING}/custom-workout-upload/0"
CREDITS_URL = f"{COACHING}/my-credits"
TASK_URL = "https://service14.mywhoosh.com/v1/task"
TASK_CREATE_URL = f"{TASK_URL}/create"
TASK_LIST_URL = f"{TASK_URL}/date-range-task-list"
RIDER_URL = "https://service14.mywhoosh.com/v2/rider/profile"
ACTIVITIES_URL = f"{RIDER_URL}/activities"
DOWNLOAD_URL = f"{RIDER_URL}/download-activity-file"

ZIP_RETRIES = 6
_TASK_ID = re.compile(r"[0-9A-Za-z_-]{1,64}")  # an opaque id (the live ones are hex); never a path or query
ZIP_RETRY_S = 2
POLL_ATTEMPTS = 23
POLL_EVERY_S = 2.0
SLOT_HINT = ("Free a slot: `pace mywhoosh unpush ID` for a session on MyWhoosh, `pace mywhoosh sync` to free"
             " past sessions, or delete a custom workout in the MyWhoosh app.")
_TASK_GONE = "TASK_NOT_FOUND_TASK_DELETION"

_sleep = time.sleep


def _shape(what: str, detail: str) -> PaceError:
    return PaceError("internal", f"{what} failed: {detail}")


def _data(answer: Any, what: str) -> dict[str, Any]:
    data = answer.get("data") if isinstance(answer, dict) else None
    if not isinstance(data, dict):
        raise _shape(what, "the answer has no data object")
    return data


def _is_num(x: Any) -> bool:
    return isinstance(x, int | float) and not isinstance(x, bool)


def player_data(sess: Session) -> dict[str, Any]:
    body = {"WhooshId": sess.whoosh_id, "Action": 1052, "CorrelationId": str(uuid.uuid4()),
            "DeviceId": auth.device_id(), "Authorization": ""}
    what = "MyWhoosh player data read"
    answer = http.call("POST", PLAYER_URL, token=sess.token, json=body, what=what)
    if not isinstance(answer, dict) or not isinstance(answer.get("PlayerDataStruct"), dict):
        raise _shape(what, "the answer has no PlayerDataStruct")
    return answer


def put_player_data(sess: Session, record: dict[str, Any]) -> None:
    """Write the whole player record back (one JSON string); MyWhoosh answers 200 with an empty body."""
    body = {"WhooshId": sess.whoosh_id, "Action": 1051, "CorrelationId": str(uuid.uuid4()),
            "DeviceId": auth.device_id(), "Authorization": "", "PlayerData": json.dumps(record)}
    http.call("PUT", PLAYER_URL, token=sess.token, json=body, what="MyWhoosh player data write")


def ftp(sess: Session) -> float | None:
    personal = player_data(sess)["PlayerDataStruct"].get("PlayerPersonalStruct")
    value = personal.get("FtpPlayer") if isinstance(personal, dict) else None
    return float(value) if _is_num(value) else None


def list_workouts(sess: Session) -> list[dict[str, Any]]:
    """Every custom workout on the account (the zip of one JSON per workout)."""
    what = "MyWhoosh workout list"
    for attempt in range(ZIP_RETRIES + 1):
        try:
            answer = http.call("GET", WORKOUT_LIST_URL, token=sess.token, what=what)
        except PaceError as exc:
            if exc.code == "rejected" and exc.http == 400 and "No workouts found" in exc.message:
                return []
            raise
        data = _data(answer, what)
        url = data.get("workoutZipUrl")
        if data.get("workoutCount") == 0 and not url:
            return []
        if not isinstance(url, str) or not url:
            raise _shape(what, "the answer has no workoutZipUrl")
        try:
            raw = http.fetch(url, what=f"{what} download")
        except PaceError as exc:
            # the zip may 403/404 for a few seconds after a write: ask for a fresh link and try again
            if exc.code != "not_found" or attempt == ZIP_RETRIES:
                raise
            _sleep(ZIP_RETRY_S)
            continue
        return _unzip(raw, what)
    raise AssertionError("unreachable")


def _unzip(raw: bytes, what: str) -> list[dict[str, Any]]:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            items = [json.loads(z.read(name)) for name in z.namelist() if name.lower().endswith(".json")]
    except (zipfile.BadZipFile, ValueError, OSError):
        raise _shape(what, "the download is not a zip of JSON workouts") from None
    if not all(isinstance(w, dict) for w in items):
        raise _shape(what, "a workout in the zip is not an object")
    return items


def upload_workout(sess: Session, w: dict[str, Any]) -> None:
    """Create the workout, or overwrite the one with the same `Id` (no slot used then)."""
    what = "MyWhoosh workout upload"
    answer = http.call("POST", WORKOUT_UPLOAD_URL, token=sess.token,
                       json={"SportsModeType": 0, "WorkoutsData": [w]}, what=what)
    status = answer.get("status") if isinstance(answer, dict) else None
    if status is True:
        return
    if status is False:
        msg = answer.get("message")
        msg = msg[:300] if isinstance(msg, str) and msg.strip() else "no reason given"
        if "credit" in msg.lower():
            raise PaceError("rejected", f"{what} failed: no free workout slot ({msg})", hint=SLOT_HINT)
        raise PaceError("rejected", f"{what} failed: {msg}", hint="Fix the workout; do not retry unchanged.")
    raise _shape(what, "the answer has no status")


def delete_workout(sess: Session, wid: int) -> None:
    """Ask for the delete. A refusal or not-found is swallowed: the caller polls the list for absence."""
    try:
        http.call("DELETE", f"{WORKOUT_LIST_URL}/{int(wid)}", token=sess.token, what="MyWhoosh workout delete")
    except PaceError as exc:
        if exc.code not in ("not_found", "rejected"):
            raise


def credits(sess: Session) -> int:
    what = "MyWhoosh credits read"
    value = _data(http.call("GET", CREDITS_URL, token=sess.token, what=what), what).get("CurrentCredits")
    if not isinstance(value, int) or isinstance(value, bool):
        raise _shape(what, "the answer has no CurrentCredits")
    return value


def create_task(sess: Session, body: dict[str, Any]) -> str:
    what = "MyWhoosh calendar entry create"
    task_id = _data(http.call("POST", TASK_CREATE_URL, token=sess.token, json=body, what=what), what).get("TaskId")
    if not isinstance(task_id, str) or not task_id:
        raise _shape(what, "the answer has no TaskId")
    return task_id


def delete_task(sess: Session, task_id: str) -> bool:
    """True when deleted, False when MyWhoosh says it is already gone. The id goes into the URL, so it is checked."""
    if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
        raise PaceError("internal", "MyWhoosh calendar entry delete refused: the recorded task id is not valid",
                        hint="The plan's record of this session is damaged; delete the entry in the MyWhoosh app.")
    try:
        http.call("DELETE", f"{TASK_URL}/{task_id}", token=sess.token, what="MyWhoosh calendar entry delete")
    except PaceError as exc:
        if exc.http == 404 and _TASK_GONE in exc.message:
            return False
        raise
    return True


def list_tasks(sess: Session, start: int, end: int) -> list[dict[str, Any]]:
    what = "MyWhoosh calendar read"
    answer = http.call("GET", TASK_LIST_URL, token=sess.token, params={"startDate": start, "endDate": end},
                       what=what)
    tasks = _data(answer, what).get("taskList")
    if not isinstance(tasks, list) or not all(isinstance(t, dict) for t in tasks):
        raise _shape(what, "the answer has no taskList")
    return tasks


def wait_workouts(sess: Session, pred: Callable[[list[dict[str, Any]]], bool], *, attempts: int = POLL_ATTEMPTS,
                  every_s: float = POLL_EVERY_S) -> bool:
    """Read the workout list until `pred` holds; at most `attempts` reads, `every_s` apart."""
    for i in range(attempts):
        if pred(list_workouts(sess)):
            return True
        if i < attempts - 1:
            _sleep(every_s)
    return False


def list_activities(sess: Session, page: int) -> dict[str, Any]:
    """One page of rides, newest first: `data` with `results` (dicts) and `totalPages`."""
    what = "MyWhoosh activity list"
    answer = http.call("POST", ACTIVITIES_URL, token=sess.token, json={"page": page, "sortDate": "DESC"},
                       what=what)
    data = _data(answer, what)
    results, pages = data.get("results"), data.get("totalPages")
    if not isinstance(results, list) or not all(isinstance(r, dict) for r in results):
        raise _shape(what, "the answer has no results list")
    if not isinstance(pages, int) or isinstance(pages, bool):
        raise _shape(what, "the answer has no totalPages")
    return data


def download_link(sess: Session, file_id: str) -> str:
    """A presigned URL of the ride's FIT file, valid about a minute. Never log or echo it."""
    what = "MyWhoosh ride download link"
    answer = http.call("POST", DOWNLOAD_URL, token=sess.token, json={"fileId": file_id, "key": sess.whoosh_id},
                       what=what)
    url = answer.get("data") if isinstance(answer, dict) else None
    if not isinstance(url, str) or not url.startswith("https://"):
        raise _shape(what, "the answer has no link")
    return url
