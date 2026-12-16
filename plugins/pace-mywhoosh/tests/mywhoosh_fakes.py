"""Fakes for the MyWhoosh plugin tests: a routed HTTP layer, response builders, an unsigned JWT and a tiny MyWhoosh."""

import base64
import copy
import io
import json
import zipfile
from collections.abc import Callable
from typing import Any

import requests

from pace_mywhoosh import auth


def resp(status: int = 200, json: Any = None, text: str | None = None) -> requests.Response:
    """A `requests.Response` with a JSON body (`json`), a text body (`text`) or none."""
    import json as _json

    r = requests.Response()
    r.status_code = status
    if json is not None:
        r._content = _json.dumps(json).encode()
        r.headers["Content-Type"] = "application/json"
    elif text is not None:
        r._content = text.encode()
        r.headers["Content-Type"] = "text/html"
    else:
        r._content = b""
    return r


def jwt(exp: int, user_id: str = "u1") -> str:
    """An unsigned JWT with `exp` and `userId` claims."""
    def part(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part({'exp': exp, 'userId': user_id})}."


class FakeHttp:
    """Stands in for `pace_mywhoosh.http.send`: answers from routes (method + URL prefix, longest prefix wins),
    records every call, and raises on a call nobody routed."""

    def __init__(self) -> None:
        self.routes: list[tuple[str, str, Any]] = []
        self.calls: list[tuple[str, str, dict]] = []

    def route(self, method: str, url: str, response: requests.Response | Callable[..., Any]) -> None:
        self.routes.append((method.upper(), url, response))

    def __call__(self, method: str, url: str, **kw: Any) -> requests.Response:
        self.calls.append((method.upper(), url, kw))
        matches = [r for r in self.routes if r[0] == method.upper() and url.startswith(r[1])]
        if not matches:
            raise AssertionError(f"unrouted HTTP call: {method} {url}")
        answer = max(matches, key=lambda r: len(r[1]))[2]
        if callable(answer):
            answer = answer(method, url, **kw)
        if isinstance(answer, BaseException):
            raise answer
        return answer


PLAYER_URL = "https://services.mywhoosh.com/http-service/v1/player/player-data"
UPLOAD_URL = "https://coaching.mywhoosh.com/api/v2/client/custom-workout-upload"
LIST_URL = "https://coaching.mywhoosh.com/api/v2/client/custom-workout-upload/0"
CREDITS_URL = "https://coaching.mywhoosh.com/api/v2/client/my-credits"
TASK_CREATE_URL = "https://service14.mywhoosh.com/v1/task/create"
TASK_URL = "https://service14.mywhoosh.com/v1/task/"
ZIP_URL = "https://cdn.example.test/workouts.zip"


def zip_workouts(workouts: list[dict]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for w in workouts:
            z.writestr(f"{w['Id']}.json", json.dumps(w))
    return buf.getvalue()


def bytes_resp(body: bytes) -> requests.Response:
    r = requests.Response()
    r.status_code = 200
    r._content = body
    return r


class FakeWhoosh:
    """A tiny MyWhoosh: workouts, credits, calendar tasks and the player FTP, served through the fake HTTP."""

    def __init__(self, http, *, ftp: float = 250.0, credits: int = 10, weight: float = 70.0) -> None:
        self.http = http
        self.ftp, self.credits, self.weight = ftp, credits, weight
        self.stored: dict | None = None   # the record after a profile write
        self.puts: list[dict] = []        # the JSON bodies of profile writes
        self.on_put = None                # callable(record) run on the stored record (simulates a stray change)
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
        http.route("PUT", PLAYER_URL, self._put_player)
        http.route("GET", CREDITS_URL, lambda *a, **k: resp(200, json={"data": {"CurrentCredits": self.credits}}))
        http.route("POST", UPLOAD_URL, self._upload)
        http.route("GET", LIST_URL, self._list)
        http.route("GET", ZIP_URL, lambda m, url, **k: bytes_resp(self._zips[url]))
        http.route("DELETE", LIST_URL + "/", self._delete_workout)
        http.route("POST", TASK_CREATE_URL, self._create_task)
        http.route("DELETE", TASK_URL, self._delete_task)

    def _player(self, method, url, **kw):
        body = kw["json"]
        assert body["Action"] == 1052 and body["WhooshId"] == "u1" and body["Authorization"] == ""
        assert body["DeviceId"] == auth.device_id() and body["CorrelationId"]
        if self.stored is not None:
            return resp(200, json=copy.deepcopy(self.stored))
        return resp(200, json={"PlayerDataStruct": {"PlayerPersonalStruct": {"FtpPlayer": self.ftp, "Age": 40},
                                                    "PlayerProfileStruct": {"Weight": self.weight, "Name": "n"}},
                               "PlayerGameData": {"Coins": [5, 6]}})

    def _put_player(self, method, url, **kw):
        body = kw["json"]
        assert body["Action"] == 1051 and body["WhooshId"] == "u1" and body["Authorization"] == ""
        assert body["DeviceId"] == auth.device_id() and body["CorrelationId"]
        self.puts.append(body)
        record = json.loads(body["PlayerData"])
        if self.on_put:
            self.on_put(record)
        self.stored = record
        self.ftp = record["PlayerDataStruct"]["PlayerPersonalStruct"]["FtpPlayer"]
        return resp(200, text="")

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
        self._zips[key] = zip_workouts(shown)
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
