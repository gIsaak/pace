"""mywhoosh sync: the ride window, paging, outcomes and records, downloads, and the slot cleanup."""

import asyncio
import contextlib
import copy
import gzip
import json
import os
import sys
import tempfile
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from mywhoosh_fakes import LIST_URL, TASK_URL, FakeWhoosh, bytes_resp, jwt, resp
from typer.testing import CliRunner

import pace.cli
import pace.upload
import pace_mywhoosh
from pace import plan, planpush
from pace.envelope import PaceError
from pace_mywhoosh import auth, push, sync
from pace_mywhoosh.cli import plugin

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))
from plugin_fakes import FakeEP, attached  # noqa: E402

TODAY = date(2026, 12, 1)
ACTIVITIES_URL = "https://service14.mywhoosh.com/v2/rider/profile/activities"
DOWNLOAD_URL = "https://service14.mywhoosh.com/v2/rider/profile/download-activity-file"
TASK_LIST_URL = TASK_URL + "date-range-task-list"
CDN = "https://s3.example.test/rides/"
SIG = "X-Amz-Signature=SECRETSIG"

WK = {"name": "Sweet spot", "sport": "cycling", "description": "Two blocks",
      "steps": [{"type": "interval", "duration": "20m", "target": {"power": "220-230"}}]}


def fit(fid: str) -> bytes:
    """Synthetic FIT bytes: a 14-byte header with `.FIT` at 8..12, then a marker naming the ride."""
    return bytes([14, 0x20, 0x08, 0x08, 0, 0, 0, 0]) + b".FIT" + b"\x00\x00" + f"ride:{fid}".encode()


def _local_midnight(d: date) -> datetime:
    return datetime(d.year, d.month, d.day).astimezone(UTC)


def _z(day: date, hour: int = 12) -> str:
    return f"{day.isoformat()}T{hour:02d}:00:00.000Z"


def ride(fid: str, day: date, hour: int = 12, title: str | None = None) -> dict:
    return {"id": f"a-{fid}", "activityFileId": fid, "title": title or f"Ride {fid}", "routeName": "Route",
            "sportType": "cycling", "startDatetime": _z(day, hour), "rideDuration": "01:02:03.000",
            "distance": 31.456, "elevation": 120}


class Rides:
    """The activity list, download links and presigned FIT downloads, newest first, `per_page` a page."""

    def __init__(self, http, rides: list[dict], per_page: int = 10) -> None:
        self.http, self.rides, self.per_page = http, rides, per_page
        self.bodies: dict[str, bytes] = {}
        self.fetch_status: dict[str, list[int]] = {}   # fid -> statuses answered before the body
        self.link_answer = None                         # callable(fid) -> Response overriding the link answer
        self.pages: list[int] = []
        self.links: list[str] = []
        self.fetches: list[str] = []
        http.routes[:] = [r for r in http.routes if r[1] not in (ACTIVITIES_URL, DOWNLOAD_URL, CDN)]
        http.route("POST", ACTIVITIES_URL, self._list)
        http.route("POST", DOWNLOAD_URL, self._link)
        http.route("GET", CDN, self._fetch)

    def _list(self, method, url, **kw):
        body = kw["json"]
        assert body["sortDate"] == "DESC" and kw["headers"]["Authorization"].startswith("Bearer ")
        page = body["page"]
        self.pages.append(page)
        total = max(1, -(-len(self.rides) // self.per_page))
        chunk = self.rides[(page - 1) * self.per_page: page * self.per_page]
        return resp(200, json={"error": False, "code": 200, "message": "ok", "display": False,
                               "data": {"results": chunk, "currentPage": page, "totalCount": len(self.rides),
                                        "totalPages": total}})

    def _link(self, method, url, **kw):
        body = kw["json"]
        assert body["key"] == "u1"
        fid = body["fileId"]
        self.links.append(fid)
        if self.link_answer:
            answer = self.link_answer(fid)
            if answer is not None:
                return answer
        return resp(200, json={"error": False, "data": f"{CDN}{fid}.fit?{SIG}&n={len(self.links)}"})

    def _fetch(self, method, url, **kw):
        assert "headers" not in kw or not kw["headers"].get("Authorization")
        fid = url[len(CDN):].split(".fit")[0]
        self.fetches.append(fid)
        pending = self.fetch_status.get(fid)
        if pending:
            return resp(pending.pop(0), text="<Error>AccessDenied</Error>")
        return bytes_resp(self.bodies.get(fid, fit(fid)))


class FakeUpload:
    """Stands in for `pace.upload.upload_file`: reads the ride from the file, records the call, answers."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.answers: dict[str, list] = {}     # fid -> answers (PaceError raised, dict returned), in turn
        self.next_id = 9000

    async def __call__(self, path, *, name=None, type_key=None, dry_run=False):
        p = Path(path)
        raw = p.read_bytes()
        assert raw[8:12] == b".FIT"
        fid = raw.split(b"ride:")[1].decode()
        self.calls.append({"fid": fid, "name": name, "type_key": type_key, "dry_run": dry_run, "path": p,
                           "raw": raw})
        queued = self.answers.get(fid)
        answer = queued.pop(0) if queued else None
        if isinstance(answer, PaceError):
            raise answer
        if dry_run:
            dup = answer.get("duplicate_of") if isinstance(answer, dict) else None
            return {"dry_run": True, "payload": {"file": str(p), "would": "skip" if dup else "upload",
                                                 "duplicate_of": dup, "steps": []}}
        if isinstance(answer, dict):
            return answer
        self.next_id += 1
        return {"action": "create", "resource": "activity", "id": self.next_id, "duplicate_of": None,
                "warnings": []}


@pytest.fixture
def wh(http) -> FakeWhoosh:
    http.route("POST", auth.LOGIN_URL,
               resp(200, json={"Success": True, "AccessToken": jwt(int(time.time()) + 86400 * 15)}))
    auth.login("a@b.test", "pw")
    http.calls.clear()
    w = FakeWhoosh(http)

    def task_list(method, url, **kw):
        lo, hi = kw["params"]["startDate"], kw["params"]["endDate"]
        found = [{**t, "TaskId": tid} for tid, t in w.tasks.items()
                 if lo <= t.get("TaskStartedTimeEpoc", 0) <= hi]
        return resp(200, json={"data": {"taskList": found}})

    http.route("GET", TASK_LIST_URL, task_list)
    return w


@pytest.fixture
def up(monkeypatch) -> FakeUpload:
    fake = FakeUpload()
    monkeypatch.setattr(pace.upload, "upload_file", fake)
    return fake


@pytest.fixture
def tmpdir_root(monkeypatch, tmp_path) -> Path:
    root = tmp_path / "tmp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


def _sync(*, since=None, dry_run=False, today=TODAY) -> dict:
    return asyncio.run(sync.sync(since=since, dry_run=dry_run, today=today))


def _synced() -> dict:
    return json.loads((pace_mywhoosh.data_dir() / sync.SYNCED).read_text())


def _no_secret(*things) -> None:
    for t in things:
        text = t if isinstance(t, str) else json.dumps(t, default=str)
        assert "SECRETSIG" not in text and CDN not in text


# --- window -------------------------------------------------------------------------------------


def test_window_rules() -> None:
    def rec(outcome, day, hour=7):
        return {"outcome": outcome, "start": _z(day, hour).replace(".000", ""), "garmin_id": None, "attempts": 1}

    def d(**kw) -> date:
        return TODAY - timedelta(**kw)

    # --since wins over everything
    record = {"rides": {"a": rec("failed", d(days=10))}}
    w = sync.window_start(record, date(2026, 11, 5), TODAY)
    assert w == _local_midnight(date(2026, 11, 5)) and w.tzinfo is not None and w.utcoffset() == timedelta(0)
    # the oldest failed ride, even with newer synced ones
    record = {"rides": {"a": rec("failed", d(days=10)), "b": rec("failed", d(days=5)),
                        "c": rec("uploaded", d(days=2)), "e": rec("unsyncable", d(days=20))}}
    assert sync.window_start(record, None, TODAY) == datetime.combine(d(days=10), datetime.min.time(), UTC) + \
        timedelta(hours=7)
    # just after the newest uploaded / noop / unsyncable ride
    newest = datetime.combine(d(days=1), datetime.min.time(), UTC) + timedelta(hours=7)
    record = {"rides": {"a": rec("uploaded", d(days=9)), "b": rec("noop", d(days=4)),
                        "c": rec("unsyncable", d(days=1))}}
    w = sync.window_start(record, None, TODAY)
    assert newest < w <= newest + timedelta(seconds=1)
    # no record: the last 30 days
    assert sync.FIRST_WINDOW_DAYS == 30
    assert sync.window_start({"rides": {}}, None, TODAY) == _local_midnight(TODAY - timedelta(days=30))
    assert sync.window_start({}, None, TODAY) == _local_midnight(TODAY - timedelta(days=30))


# --- rides --------------------------------------------------------------------------------------


def test_paging_stops_at_total_pages_and_window(wh, up) -> None:
    # every ride in the window: stops at totalPages (2)
    rides = Rides(wh.http, [ride(f"r{i}", TODAY - timedelta(days=i)) for i in range(1, 5)], per_page=2)
    out = _sync()
    assert rides.pages == [1, 2]
    assert [r["file_id"] for r in out["rides"]] == ["r4", "r3", "r2", "r1"]
    # a page reaching rides older than the window ends the listing: page 3 is never requested
    wh.http.calls.clear()
    old = [ride(f"n{i}", TODAY - timedelta(days=i)) for i in range(1, 4)]
    old += [ride(f"o{i}", TODAY - timedelta(days=40 + i)) for i in range(1, 4)]
    rides = Rides(wh.http, old, per_page=2)
    out = _sync(since=TODAY - timedelta(days=2))
    assert rides.pages == [1, 2]
    assert [r["file_id"] for r in out["rides"]] == ["n2", "n1"]


def test_dry_run_reports_duplicates_without_uploading(wh, up, tmpdir_root) -> None:
    rides = Rides(wh.http, [ride("b", TODAY - timedelta(days=1)), ride("a", TODAY - timedelta(days=3))])
    up.answers["b"] = [{"duplicate_of": 77}]
    out = _sync(dry_run=True)
    assert out["dry_run"] is True
    assert all(c["dry_run"] is True for c in up.calls) and len(up.calls) == 2
    by = {r["file_id"]: r for r in out["rides"]}
    assert by["a"]["outcome"] == "would_upload" and by["a"]["duplicate_of"] is None
    assert by["b"]["outcome"] == "would_skip" and by["b"]["duplicate_of"] == 77
    assert by["a"]["title"] == "Ride a" and by["a"]["distance_km"] == pytest.approx(31.46)
    assert by["a"]["duration"] == "01:02:03" and by["a"]["start"].startswith((TODAY - timedelta(days=3)).isoformat())
    assert not (pace_mywhoosh.data_dir() / sync.SYNCED).exists()
    assert list(tmpdir_root.iterdir()) == []
    assert rides.links == ["a", "b"]
    _no_secret(out)


def test_run_uploads_oldest_first_and_records(wh, up) -> None:
    days = [TODAY - timedelta(days=n) for n in (1, 2, 5)]
    rides = Rides(wh.http, [ride("c", days[0], title="Hilly"), ride("b", days[1], title="Flat"),
                            ride("a", days[2], title="Tempo")])
    out = _sync()
    assert [c["fid"] for c in up.calls] == ["a", "b", "c"]
    assert [c["name"] for c in up.calls] == ["Tempo", "Flat", "Hilly"]
    assert all(c["dry_run"] is False for c in up.calls)
    assert [r["file_id"] for r in out["rides"]] == ["a", "b", "c"]
    assert [r["outcome"] for r in out["rides"]] == ["uploaded"] * 3
    assert [r["garmin_id"] for r in out["rides"]] == [9001, 9002, 9003]
    rec = _synced()["rides"]
    assert {k: (v["outcome"], v["garmin_id"]) for k, v in rec.items()} == {
        "a": ("uploaded", 9001), "b": ("uploaded", 9002), "c": ("uploaded", 9003)}
    assert rec["a"]["start"].startswith(days[2].isoformat())
    _no_secret(out, json.dumps(rec))
    # a second sync finds nothing new and downloads nothing
    rides.links.clear()
    out = _sync()
    assert out["rides"] == [] and rides.links == [] and len(up.calls) == 3


def test_noop_duplicate_is_recorded(wh, up) -> None:
    Rides(wh.http, [ride("a", TODAY - timedelta(days=1))])
    up.answers["a"] = [{"action": "noop", "id": None, "duplicate_of": 55, "warnings": []}]
    out = _sync()
    r = out["rides"][0]
    assert r["outcome"] == "noop" and r["duplicate_of"] == 55
    assert _synced()["rides"]["a"]["outcome"] == "noop"


def test_failed_ride_is_retried_after_newer_ride_synced(wh, up) -> None:
    rides = Rides(wh.http, [ride("b", TODAY - timedelta(days=1)), ride("a", TODAY - timedelta(days=3))])
    up.answers["a"] = [PaceError("network", "Garmin upload failed: timeout")]
    out = _sync()
    by = {r["file_id"]: r for r in out["rides"]}
    assert by["a"]["outcome"] == "failed" and by["a"]["error"]["code"] == "network"
    assert by["b"]["outcome"] == "uploaded"
    rec = _synced()["rides"]
    assert rec["a"]["outcome"] == "failed" and rec["a"]["attempts"] == 1 and rec["b"]["outcome"] == "uploaded"
    assert sync.window_start(_synced(), None, TODAY) <= datetime.fromisoformat(rec["a"]["start"])
    # next sync: A again, B skipped
    rides.links.clear()
    out = _sync()
    assert rides.links == ["a"]
    assert [(r["file_id"], r["outcome"]) for r in out["rides"]] == [("a", "uploaded")]
    assert _synced()["rides"]["a"]["outcome"] == "uploaded"


def test_unsyncable_ride_does_not_pin_window(wh, up) -> None:
    b_day = TODAY - timedelta(days=1)
    rides = Rides(wh.http, [ride("b", b_day), ride("a", TODAY - timedelta(days=3))])
    up.answers["a"] = [PaceError("bad_args", "ride.fit: no session message")]
    out = _sync()
    by = {r["file_id"]: r for r in out["rides"]}
    assert by["a"]["outcome"] == "unsyncable" and by["a"]["error"]["code"] == "bad_args"
    assert _synced()["rides"]["a"]["outcome"] == "unsyncable"
    w = sync.window_start(_synced(), None, TODAY)
    assert w > datetime.fromisoformat(_z(b_day).replace(".000", ""))
    rides.links.clear()
    out = _sync()
    assert out["rides"] == [] and rides.links == []


def test_permanent_errors_are_unsyncable(wh, up) -> None:
    """Only errors about the file from Garmin's upload step end a ride at once."""
    Rides(wh.http, [ride("c", TODAY - timedelta(days=1)), ride("b", TODAY - timedelta(days=2)),
                    ride("a", TODAY - timedelta(days=3))])
    up.answers["a"] = [PaceError("rejected", "Garmin refused the file")]
    up.answers["b"] = [PaceError("bad_args", "ride.fit: too short")]
    up.answers["c"] = [PaceError("rate_limited", "slow down")]
    out = _sync()
    assert [r["outcome"] for r in out["rides"]] == ["unsyncable", "unsyncable", "failed"]


def test_garmin_endpoint_unavailable_counts_one_strike(wh, up) -> None:
    Rides(wh.http, [ride("a", TODAY - timedelta(days=3))])
    up.answers["a"] = [PaceError("endpoint_unavailable", "a passing 403")]
    out = _sync()
    assert out["rides"][0]["outcome"] == "failed"
    assert _synced()["rides"]["a"]["outcome"] == "failed" and _synced()["rides"]["a"]["failures"] == 1
    assert _sync()["rides"][0]["outcome"] == "uploaded"


def test_mywhoosh_rejected_on_link_step_counts(wh, up) -> None:
    rides = Rides(wh.http, [ride("a", TODAY - timedelta(days=3))])
    rides.link_answer = lambda fid: resp(400, json={"message": "nope"})
    out = _sync()
    assert out["rides"][0]["outcome"] == "failed" and out["rides"][0]["error"]["code"] == "rejected"
    assert _synced()["rides"]["a"]["failures"] == 1
    _sync()
    out = _sync()
    assert out["rides"][0]["outcome"] == "unsyncable" and _synced()["rides"]["a"]["failures"] == 3


def test_since_retries_unsyncable_ride_as_a_reset(wh, up) -> None:
    rides = Rides(wh.http, [ride("a", TODAY - timedelta(days=3))])
    up.answers["a"] = [PaceError("bad_args", "ride.fit: too short")]
    assert _sync()["rides"][0]["outcome"] == "unsyncable"
    rides.links.clear()
    assert _sync()["rides"] == [] and rides.links == []   # a plain sync leaves it alone
    out = _sync(since=TODAY - timedelta(days=5))
    assert rides.links == ["a"] and out["rides"][0]["outcome"] == "uploaded"
    assert _synced()["rides"]["a"]["outcome"] == "uploaded"


def test_since_resets_failure_count_of_unsyncable_ride(wh, up) -> None:
    Rides(wh.http, [ride("a", TODAY - timedelta(days=3))])
    up.answers["a"] = [PaceError("internal", "odd")] * 4
    for _ in range(3):
        _sync()
    assert _synced()["rides"]["a"]["outcome"] == "unsyncable"
    out = _sync(since=TODAY - timedelta(days=5))
    assert out["rides"][0]["outcome"] == "failed" and _synced()["rides"]["a"]["failures"] == 1


def test_ride_failing_three_syncs_becomes_unsyncable(wh, up) -> None:
    rides = Rides(wh.http, [ride("a", TODAY - timedelta(days=3))])
    up.answers["a"] = [PaceError("internal", "odd answer")] * 3
    outcomes = []
    for n in (1, 2, 3):
        out = _sync()
        outcomes.append(out["rides"][0]["outcome"])
        assert _synced()["rides"]["a"]["attempts"] == n and _synced()["rides"]["a"]["failures"] == n
    assert outcomes == ["failed", "failed", "unsyncable"]
    assert _synced()["rides"]["a"]["outcome"] == "unsyncable"
    rides.links.clear()
    assert _sync()["rides"] == [] and rides.links == []


def test_sync_non_fit_body_fails_that_ride(wh, up) -> None:
    rides = Rides(wh.http, [ride("b", TODAY - timedelta(days=1)), ride("a", TODAY - timedelta(days=3))])
    rides.bodies["a"] = b"<html><body>Service unavailable</body></html>"
    out = _sync()
    by = {r["file_id"]: r for r in out["rides"]}
    assert by["a"]["outcome"] == "failed" and by["a"]["error"]["code"] == "internal"
    assert "FIT" in by["a"]["error"]["message"]
    assert by["b"]["outcome"] == "uploaded"
    assert [c["fid"] for c in up.calls] == ["b"]
    _no_secret(out, json.dumps(_synced()))


def test_gzip_body_is_unpacked(wh, up) -> None:
    rides = Rides(wh.http, [ride("a", TODAY - timedelta(days=1))])
    rides.bodies["a"] = gzip.compress(fit("a"))
    out = _sync()
    assert out["rides"][0]["outcome"] == "uploaded"
    assert up.calls[0]["raw"] == fit("a")
    rides2 = Rides(wh.http, [ride("z", TODAY, hour=15)])
    rides2.bodies["z"] = b"\x1f\x8bnot really gzip"
    out = _sync()
    assert out["rides"][0]["outcome"] == "failed" and out["rides"][0]["error"]["code"] == "internal"


def test_expired_link_retried_once(wh, up) -> None:
    rides = Rides(wh.http, [ride("b", TODAY - timedelta(days=1)), ride("a", TODAY - timedelta(days=3))])
    rides.fetch_status["a"] = [403]
    rides.fetch_status["b"] = [403, 403]
    out = _sync()
    by = {r["file_id"]: r for r in out["rides"]}
    assert by["a"]["outcome"] == "uploaded"
    assert by["b"]["outcome"] == "failed" and by["b"]["error"]["code"] == "not_found"
    assert rides.links == ["a", "a", "b", "b"]
    _no_secret(out, json.dumps(_synced()))


def test_sync_401_mid_batch_records_done_rides(wh, up) -> None:
    rides = Rides(wh.http, [ride("c", TODAY - timedelta(days=1)), ride("b", TODAY - timedelta(days=2)),
                            ride("a", TODAY - timedelta(days=3))])
    rides.link_answer = lambda fid: resp(401, json={"message": "Unauthorized"}) if fid != "a" else None
    out = _sync()
    # the batch stops at b: a stays recorded, b and c are untouched (not counted)
    assert [(r["file_id"], r["outcome"]) for r in out["rides"]] == [("a", "uploaded"), ("b", "failed")]
    assert rides.links == ["a", "b"]
    for e in (out["rides"][1]["error"], out["error"]):
        assert e["code"] == "auth_required" and "pace mywhoosh login" in e["hint"]
    rec = _synced()["rides"]
    assert rec["a"]["outcome"] == "uploaded" and rec["a"]["garmin_id"] == 9001
    assert set(rec) == {"a"}


def test_garmin_auth_stops_batch_counts_nothing_skips_cleanup(wh, up) -> None:
    rides = Rides(wh.http, [ride("b", TODAY - timedelta(days=1)), ride("a", TODAY - timedelta(days=3))])
    up.answers["a"] = [PaceError("auth_required", "Garmin login expired", hint="Run pace login.")] * 3
    sid = _add((TODAY - timedelta(days=2)).isoformat())
    _on_mywhoosh(wh, sid, wid=1700000020)
    for _ in range(3):
        rides.links.clear()
        out = _sync()
        assert out["error"]["code"] == "auth_required" and out["error"]["hint"] == "Run pace login."
        assert [(r["file_id"], r["outcome"]) for r in out["rides"]] == [("a", "failed")]
        assert rides.links == ["a"]  # b never reached
        assert out["cleanup"] == [] and any("leanup skipped" in w for w in out["warnings"])
        assert not (pace_mywhoosh.data_dir() / sync.SYNCED).exists()
    assert 1700000020 in wh.workouts and not any(m == "DELETE" for m, _, _ in wh.http.calls)
    # the login is back: both rides sync, cleanup runs
    out = _sync()
    assert out["error"] is None
    assert [(r["file_id"], r["outcome"]) for r in out["rides"]] == [("a", "uploaded"), ("b", "uploaded")]
    assert [c["session_id"] for c in out["cleanup"]] == [sid]


def test_network_three_times_stays_failed(wh, up) -> None:
    rides = Rides(wh.http, [ride("a", TODAY - timedelta(days=3))])
    up.answers["a"] = [PaceError("network", "timeout"), PaceError("rate_limited", "429"),
                       PaceError("network", "timeout")]
    for _ in range(3):
        out = _sync()
        assert out["rides"][0]["outcome"] == "failed" and out["error"] is None
        assert _synced()["rides"]["a"]["outcome"] == "failed"
        assert _synced()["rides"]["a"]["failures"] == 0
    rides.links.clear()
    out = _sync()
    assert rides.links == ["a"] and out["rides"][0]["outcome"] == "uploaded"


def test_vanished_failed_ride_becomes_unsyncable(wh, up) -> None:
    b_day = TODAY - timedelta(days=1)
    rides = Rides(wh.http, [ride("b", b_day), ride("a", TODAY - timedelta(days=3))])
    up.answers["a"] = [PaceError("internal", "odd answer")]
    _sync()
    assert _synced()["rides"]["a"]["outcome"] == "failed"
    # a is gone from MyWhoosh; x is new, w old
    rides.rides = [ride("b", b_day), ride("x", TODAY - timedelta(days=2)), ride("w", TODAY - timedelta(days=5))]
    rides.per_page = 1
    # a pass that stops before a's start (--since, x already older) leaves it alone
    rides.pages.clear()
    out = _sync(since=b_day)
    assert rides.pages == [1, 2]
    assert out["rides"] == [] and _synced()["rides"]["a"]["outcome"] == "failed"
    # a dry run reports it, records nothing
    before = (pace_mywhoosh.data_dir() / sync.SYNCED).read_bytes()
    out = _sync(dry_run=True)
    assert [(r["file_id"], r["outcome"]) for r in out["rides"]] == [("a", "unsyncable"), ("x", "would_upload")]
    assert (pace_mywhoosh.data_dir() / sync.SYNCED).read_bytes() == before
    # a pass that reached its start without seeing it: unsyncable, reported once
    out = _sync()
    assert [(r["file_id"], r["outcome"]) for r in out["rides"]] == [("a", "unsyncable"), ("x", "uploaded")]
    rec = _synced()["rides"]["a"]
    assert rec["outcome"] == "unsyncable" and rec["reason"] == "no longer listed on MyWhoosh"
    assert sync.window_start(_synced(), None, TODAY) > datetime.fromisoformat(_z(b_day).replace(".000", ""))
    assert _sync()["rides"] == []


def test_vanished_ride_seen_reached_by_older_ride(wh, up) -> None:
    # the pass stops on a page that reaches a ride older than the failed one: that counts as reached
    rides = Rides(wh.http, [ride("c", TODAY - timedelta(days=1)), ride("a", TODAY - timedelta(days=3)),
                            ride("z", TODAY - timedelta(days=40))], per_page=1)
    up.answers["a"] = [PaceError("internal", "odd answer")]
    _sync()
    rides.rides = [ride("c", TODAY - timedelta(days=1)), ride("z", TODAY - timedelta(days=40)),
                   ride("y", TODAY - timedelta(days=41))]
    rides.pages.clear()
    out = _sync()
    assert rides.pages == [1, 2]
    assert [(r["file_id"], r["outcome"]) for r in out["rides"]] == [("a", "unsyncable")]


def test_list_error_fails_the_command(wh, up) -> None:
    wh.http.route("POST", ACTIVITIES_URL, resp(200, text="<html>maintenance</html>"))
    with pytest.raises(PaceError) as exc:
        _sync()
    assert exc.value.code == "internal" and "activity list" in exc.value.message
    assert up.calls == []


# --- cleanup ------------------------------------------------------------------------------------


def _add(day: str, **kw) -> int:
    item = {"date": day, "sport": "cycling", "title": "Sweet spot", "intensity": "moderate",
            "workout": copy.deepcopy(WK), **kw}
    with plan.transaction() as data:
        return plan.add_sessions(data, [item], today=TODAY)[0]["id"]


def _session(sid: int) -> dict:
    return next(s for s in json.loads(plan.plan_path().read_text())["sessions"] if s["id"] == sid)


def _on_mywhoosh(wh: FakeWhoosh, sid: int, *, wid: int, state: str = "E_NotStarted",
                 pushed_date: str | None = None) -> dict:
    """`sid` pushed to the fake MyWhoosh: its workout and a calendar task (18:00 local on the pushed date)."""
    s = _session(sid)
    day = pushed_date or s["date"]
    w = push.convert_session(s, ftp=250.0, workout_id=wid)
    wh.workouts[wid] = w
    task_id = f"task-{wid}"
    wh.tasks[task_id] = {**push.task_body(w, day), "TaskState": state}
    ids = {"workout_id": wid, "task_id": task_id, "ftp": 250.0}
    with plan.transaction() as data:
        x = next(x for x in data["sessions"] if x["id"] == sid)
        x.update(remote={"plugin": "mywhoosh", "active": True, "ids": ids}, status="pushed",
                 pushed_as={"date": day, "workout": copy.deepcopy(s["workout"])})
        x["stale"] = plan.is_stale(x)
    return ids


@pytest.fixture
def no_rides(wh) -> Rides:
    return Rides(wh.http, [])


def test_cleanup_deletes_workout_keeps_task(wh, up, no_rides, monkeypatch) -> None:
    sid = _add(TODAY.isoformat())
    ids = _on_mywhoosh(wh, sid, wid=1700000001, state="E_Completed")
    entered = []

    @contextlib.contextmanager
    def recording():
        entered.append(True)
        yield

    monkeypatch.setattr(planpush, "push_lock", recording)
    before = plan.plan_path().read_bytes()
    out = _sync(dry_run=True)
    assert out["cleanup"] == [{"session_id": sid, "workout_id": 1700000001, "reason": "completed", "ok": True,
                               "error": None}]
    assert plan.plan_path().read_bytes() == before
    assert 1700000001 in wh.workouts and entered == []
    assert not any(m == "DELETE" for m, _, _ in wh.http.calls)
    out = _sync()
    assert entered == [True]
    assert out["cleanup"] == [{"session_id": sid, "workout_id": 1700000001, "reason": "completed", "ok": True,
                               "error": None}]
    assert wh.workouts == {} and ids["task_id"] in wh.tasks
    assert [m for m, u, _ in wh.http.calls if m == "DELETE"] == ["DELETE"]
    s = _session(sid)
    assert s["status"] == "pushed" and s["remote"]["active"] is False
    assert s["remote"]["ids"] == {"workout_id": None, "task_id": ids["task_id"], "ftp": 250.0}
    assert s["pushed_as"]["date"] == TODAY.isoformat()
    # already cleaned: nothing more to do
    wh.http.calls.clear()
    assert _sync()["cleanup"] == []
    assert not any(m == "DELETE" for m, _, _ in wh.http.calls)


def test_cleanup_waits_until_deleted(wh, up, no_rides, monkeypatch) -> None:
    sid = _add((TODAY - timedelta(days=1)).isoformat())
    _on_mywhoosh(wh, sid, wid=1700000002)
    wh.lag_after_write = 1
    seen = []
    real = plan.mark_pushed

    def watching(*a, **k):
        seen.append(dict(wh.workouts))
        lists = [i for i, (m, u, _) in enumerate(wh.http.calls) if m == "GET" and u == LIST_URL]
        seen.append(len(lists))
        return real(*a, **k)

    monkeypatch.setattr(plan, "mark_pushed", watching)
    out = _sync()
    assert out["cleanup"][0]["ok"] is True and out["cleanup"][0]["reason"] == "past"
    assert seen == [{}, 2]  # absent, after a second read of the lagging list
    assert _session(sid)["remote"]["ids"]["workout_id"] is None
    # a delete that never lands: the session keeps its workout id
    other = _add((TODAY - timedelta(days=2)).isoformat())
    _on_mywhoosh(wh, other, wid=1700000003)
    wh.lag_after_write = 0
    wh.ignore_deletes = True
    out = _sync()
    c = out["cleanup"][0]
    assert c["ok"] is False and c["error"]["code"] == "internal" and "not confirmed" in c["error"]["message"]
    s = _session(other)
    assert s["remote"]["ids"]["workout_id"] == 1700000003 and s["remote"]["active"] is True


@pytest.fixture
def los_angeles(monkeypatch):
    original = os.environ.get("TZ")
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    yield
    if original is None:
        monkeypatch.delenv("TZ")
    else:
        monkeypatch.setenv("TZ", original)
    time.tzset()


def test_cleanup_uses_local_date_of_task(wh, up, no_rides, los_angeles) -> None:
    yesterday = (TODAY - timedelta(days=1)).isoformat()
    y = _add(yesterday)
    _on_mywhoosh(wh, y, wid=1700000010)
    epoch = wh.tasks["task-1700000010"]["TaskStartedTimeEpoc"]
    assert datetime.fromtimestamp(epoch, UTC).date() == TODAY  # 18:00 local yesterday is today in UTC
    t = _add(TODAY.isoformat())
    _on_mywhoosh(wh, t, wid=1700000011)
    moved = _add((TODAY - timedelta(days=3)).isoformat())
    _on_mywhoosh(wh, moved, wid=1700000012, pushed_date=(TODAY + timedelta(days=2)).isoformat())
    garmin = _add((TODAY - timedelta(days=4)).isoformat())
    with plan.transaction() as data:
        x = next(x for x in data["sessions"] if x["id"] == garmin)
        x.update(garmin={"workout_id": 5, "scheduled_id": 6}, status="pushed")
    sessions = plan.load()["sessions"]
    tasks = [{**v, "TaskId": k} for k, v in wh.tasks.items()]
    picked = sync.cleanup_candidates(sessions, tasks, TODAY)
    assert [(c["session_id"], c["reason"]) for c in picked] == [(y, "past")]
    out = _sync()
    assert [(c["session_id"], c["ok"]) for c in out["cleanup"]] == [(y, True)]
    assert set(wh.workouts) == {1700000011, 1700000012}
    # completed today: cleaned too
    wh.tasks["task-1700000011"]["TaskState"] = "E_Completed"
    tasks = [{**v, "TaskId": k} for k, v in wh.tasks.items()]
    picked = sync.cleanup_candidates(plan.load()["sessions"], tasks, TODAY)
    assert [(c["session_id"], c["reason"]) for c in picked] == [(t, "completed")]


# --- disk, CLI ----------------------------------------------------------------------------------


def test_no_ride_data_left_on_disk(wh, up, tmpdir_root, tmp_path, monkeypatch) -> None:
    rides = Rides(wh.http, [ride("c", TODAY - timedelta(days=1)), ride("b", TODAY - timedelta(days=2)),
                            ride("a", TODAY - timedelta(days=3))])
    rides.bodies["b"] = b"not a fit file at all"
    seen_paths = []

    real = up.__call__

    async def checking(path, **kw):
        here = Path(path)
        assert list(here.parent.iterdir()) == [here]  # the previous ride's file is gone before the next upload
        seen_paths.append(here)
        return await real(path, **kw)

    monkeypatch.setattr(pace.upload, "upload_file", checking)
    up.answers["c"] = [PaceError("network", "boom")]
    _sync()
    assert len(seen_paths) == 2 and not any(p.exists() for p in seen_paths)
    assert list(tmpdir_root.iterdir()) == []
    assert sorted(p.name for p in pace_mywhoosh.data_dir().iterdir()) == [".gitignore", "secrets", sync.SYNCED]
    for p in tmp_path.rglob("*"):
        if p.is_file():
            assert b".FIT" not in p.read_bytes(), p
            assert p.suffix.lower() != ".fit", p


def test_cli_sync_dry_run(wh, up) -> None:
    Rides(wh.http, [ride("a", TODAY - timedelta(days=1))])
    with attached(FakeEP("mywhoosh", lambda: plugin)):
        out = CliRunner().invoke(pace.cli.app, ["mywhoosh", "sync", "--dry-run", "--since", "2026-11-01"]).stdout
    lines = [ln for ln in out.splitlines() if ln.strip()]
    assert len(lines) == 1
    env = json.loads(lines[0])
    assert env["ok"] is True and env["data"]["dry_run"] is True
    _no_secret(out)
    by_name = {c["name"]: c for c in plugin.commands}
    cmd = by_name["mywhoosh sync"]
    assert cmd["write"] is True
    for read in ("activity list", "Garmin duplicate check", "calendar"):
        assert read in cmd["help"]


def _failed_ride_a(wh, up) -> Rides:
    rides = Rides(wh.http, [ride("a", TODAY - timedelta(days=3))])
    up.answers["a"] = [PaceError("internal", "odd answer")]
    _sync()
    assert _synced()["rides"]["a"]["outcome"] == "failed"
    return rides


def test_empty_listing_does_not_vanish_failed_rides(wh, up) -> None:
    rides = _failed_ride_a(wh, up)
    rides.rides = []
    assert _sync()["rides"] == []
    assert _synced()["rides"]["a"]["outcome"] == "failed"


def test_unusable_item_blocks_vanished_rule(wh, up) -> None:
    rides = _failed_ride_a(wh, up)
    bad = {**ride("q", TODAY - timedelta(days=1)), "activityFileId": None}
    rides.rides = [bad, ride("z", TODAY - timedelta(days=9))]
    out = _sync()
    assert _synced()["rides"]["a"]["outcome"] == "failed"
    assert all(r["file_id"] != "a" for r in out["rides"])
