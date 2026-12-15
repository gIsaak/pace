"""Uploading a FIT or GPX file: reading it, the duplicate rule, and the flow against a scripted Garmin."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pace import upload
from pace.api import ApiError
from pace.envelope import PaceError
from tests.fitenc import encode_fit, fit_ts


def fit_bytes(sport: int = 2, sub_sport: int = 58, elapsed_s: int = 3600) -> bytes:
    """One session message: start 2026-03-01T09:00:00Z, sport and sub_sport enums (2/58 = cycling/virtual)."""
    return encode_fit([(18, [(2, 0x86, "I", fit_ts("2026-03-01T09:00:00+00:00")),
                             (7, 0x86, "I", elapsed_s * 1000),
                             (5, 0x00, "B", sport), (6, 0x00, "B", sub_sport)])])


def gpx_text(times: list[str], name: str | None = None, type_: str | None = None) -> str:
    head = "<trk>"
    head += f"<name>{name}</name>" if name else ""
    head += f"<type>{type_}</type>" if type_ else ""
    pts = "".join(f'<trkpt lat="45.0" lon="9.0"><time>{t}</time></trkpt>' for t in times)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">'
            f"{head}<trkseg>{pts}</trkseg></trk></gpx>")


def write(path: Path, data: bytes | str) -> Path:
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    return path


def test_read_fit_virtual_ride(tmp_path) -> None:
    info = upload.read_file(write(tmp_path / "ride.fit", fit_bytes()))
    assert info.fmt == "fit"
    assert info.start == datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
    assert info.elapsed_s == 3600
    assert info.type_key == "virtual_ride"
    assert info.sport == "cycling"
    assert info.name is None


def test_read_fit_falls_back_to_sport_without_sub_sport_match(tmp_path) -> None:
    info = upload.read_file(write(tmp_path / "ride.fit", fit_bytes(sub_sport=0)))  # generic: a bike computer
    assert info.type_key == "cycling"


def test_read_fit_bad_crc_still_reads(tmp_path) -> None:
    data = bytearray(fit_bytes())
    data[-2:] = bytes(b ^ 0xFF for b in data[-2:])
    info = upload.read_file(write(tmp_path / "ride.fit", bytes(data)))
    assert info.start == datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
    assert info.elapsed_s == 3600
    assert info.type_key == "virtual_ride"


@pytest.mark.parametrize("stamp", ["2026-12-01T07:00:00Z", "2026-12-01T08:00:00+01:00", "2026-12-01T07:00:00"])
def test_read_gpx_times(tmp_path, stamp) -> None:
    end = stamp[:11] + "07:30:00" + stamp[19:] if "+01:00" not in stamp else "2026-12-01T08:30:00+01:00"
    info = upload.read_file(write(tmp_path / "a.gpx", gpx_text([stamp, end])))
    assert info.fmt == "gpx"
    assert info.start == datetime(2026, 12, 1, 7, 0, tzinfo=UTC)
    assert info.start.utcoffset().total_seconds() == 0
    assert info.elapsed_s == 1800


def test_read_gpx_points_out_of_order(tmp_path) -> None:
    times = ["2026-12-01T07:10:00Z", "2026-12-01T07:00:00Z", "2026-12-01T07:30:00Z", "2026-12-01T07:20:00Z"]
    info = upload.read_file(write(tmp_path / "a.gpx", gpx_text(times)))
    assert info.start == datetime(2026, 12, 1, 7, 0, tzinfo=UTC) and info.elapsed_s == 1800


def test_read_gpx_name_and_type(tmp_path) -> None:
    text = gpx_text(["2026-12-01T07:00:00Z", "2026-12-01T07:30:00Z"], name="Morning Run", type_="Running")
    info = upload.read_file(write(tmp_path / "a.gpx", text))
    assert info.name == "Morning Run"
    assert info.type_key == "running"
    assert info.sport == "running"


def test_read_gpx_unmapped_type(tmp_path) -> None:
    text = gpx_text(["2026-12-01T07:00:00Z", "2026-12-01T07:30:00Z"], type_="zzz")
    info = upload.read_file(write(tmp_path / "a.gpx", text))
    assert info.type_key is None
    assert info.sport == "other"


def test_read_upper_case_extension(tmp_path) -> None:
    assert upload.read_file(write(tmp_path / "RIDE.FIT", fit_bytes())).fmt == "fit"


def test_read_accepts_str_path(tmp_path) -> None:
    assert upload.read_file(str(write(tmp_path / "ride.fit", fit_bytes()))).fmt == "fit"


def _missing(tmp_path):
    return tmp_path / "gone.fit"


def _directory(tmp_path):
    (tmp_path / "dir.fit").mkdir()
    return tmp_path / "dir.fit"


def _tcx(tmp_path):
    return write(tmp_path / "x.tcx", "<x/>")


def _txt(tmp_path):
    return write(tmp_path / "x.txt", "hello")


def _truncated_fit(tmp_path):
    return write(tmp_path / "cut.fit", fit_bytes()[:20])


def _garbage_fit(tmp_path):
    return write(tmp_path / "junk.fit", b"not a fit file at all")


def _one_point_gpx(tmp_path):
    return write(tmp_path / "one.gpx", gpx_text(["2026-12-01T07:00:00Z"]))


def _short_gpx(tmp_path):
    return write(tmp_path / "short.gpx", gpx_text(["2026-12-01T07:00:00Z", "2026-12-01T07:00:59Z"]))


def _short_fit(tmp_path):
    return write(tmp_path / "short.fit", fit_bytes(elapsed_s=59))


def _broken_gpx(tmp_path):
    return write(tmp_path / "bad.gpx", "<gpx><trk>")


def _no_session_fit(tmp_path):
    return write(tmp_path / "nosession.fit", encode_fit([(20, [(3, 0x02, "B", 150)])]))


@pytest.mark.parametrize("make", [_missing, _directory, _tcx, _txt, _truncated_fit, _garbage_fit, _one_point_gpx,
                                  _short_gpx, _short_fit, _broken_gpx, _no_session_fit])
def test_read_file_bad_args(tmp_path, make) -> None:
    path = make(tmp_path)
    with pytest.raises(PaceError) as e:
        upload.read_file(path)
    assert e.value.code == "bad_args"
    assert path.name in e.value.message


# ---- duplicate rule ----

def _file(sport: str = "running", start: datetime = datetime(2026, 12, 1, 7, 0, tzinfo=UTC),
          elapsed_s: float = 3600) -> upload.FileInfo:
    return upload.FileInfo(path=Path("x.fit"), fmt="fit", start=start, elapsed_s=elapsed_s,
                           sport=sport, name=None, type_key=None)


def _row(start: str = "2026-12-01 07:00:00", dur: float | None = 3600, type_key: str = "running",
         **extra) -> dict:
    row = {"activityId": 1, "startTimeGMT": start, "activityType": {"typeKey": type_key}, **extra}
    if dur is not None:
        row["elapsedDuration"] = dur
    return row


def test_dup_exact() -> None:
    row = _row()
    assert upload.is_duplicate(_file(), [row]) is row


def test_dup_watch_started_late() -> None:
    row = _row("2026-12-01 07:05:00", 3300)
    assert upload.is_duplicate(_file(), [row]) is row


def test_dup_half_exactly() -> None:
    row = _row("2026-12-01 07:30:00", 3600)
    assert upload.is_duplicate(_file(), [row]) is row


def test_dup_under_half() -> None:
    assert upload.is_duplicate(_file(), [_row("2026-12-01 07:30:01", 3600)]) is None


def test_dup_touching() -> None:
    assert upload.is_duplicate(_file(), [_row("2026-12-01 08:00:00", 3600)]) is None


def test_dup_other_family() -> None:
    assert upload.is_duplicate(_file(), [_row(type_key="road_biking")]) is None


def test_dup_garmin_other_matches() -> None:
    row = _row(type_key="other")
    assert upload.is_duplicate(_file(), [row]) is row


def test_dup_file_other_matches() -> None:
    row = _row(type_key="cycling")
    assert upload.is_duplicate(_file(sport="other"), [row]) is row


def test_dup_duration_fallback() -> None:
    row = _row(dur=None, duration=3600)
    assert upload.is_duplicate(_file(), [row]) is row


def test_dup_row_without_length_skipped() -> None:
    assert upload.is_duplicate(_file(), [_row(dur=None)]) is None


def test_garmin_span_is_utc() -> None:
    start, length, fam = upload.garmin_span(_row("2026-12-01 07:00:00"))
    assert start == datetime(2026, 12, 1, 7, 0, tzinfo=UTC)
    assert (length, fam) == (3600, "running")


@pytest.mark.parametrize("row", [
    {"activityId": 1, "elapsedDuration": 3600, "startTimeGMT": "2026-12-01 07:00:00.0"},
    {"activityId": 1, "elapsedDuration": 3600},
    {"activityId": 1, "elapsedDuration": 3600, "startTimeGMT": 20261201},
])
def test_garmin_span_odd_start_is_none(row) -> None:
    assert upload.garmin_span(row) is None


def test_garmin_span_without_type_is_other() -> None:
    assert upload.garmin_span({"startTimeGMT": "2026-12-01 07:00:00", "elapsedDuration": 60})[2] == "other"


def test_list_window_crosses_midnight() -> None:
    info = _file(start=datetime(2026, 12, 1, 23, 30, tzinfo=UTC))
    assert upload.list_window(info) == ("2026-11-30", "2026-12-03")


# ---- the upload flow ----

TYPES = [{"typeId": 1, "typeKey": "running", "parentTypeId": 17},
         {"typeId": 2, "typeKey": "cycling", "parentTypeId": 17},
         {"typeId": 4, "typeKey": "other", "parentTypeId": 17},
         {"typeId": 6, "typeKey": "trail_running", "parentTypeId": 1},
         {"typeId": 152, "typeKey": "virtual_ride", "parentTypeId": 2}]
# The FIT from `fit_bytes` starts 2026-03-01T09:00:00Z and lasts 1 h; the GPX below 2026-12-01T07:00Z, 30 min.
GPX_TIMES = ["2026-12-01T07:00:00Z", "2026-12-01T07:30:00Z"]
NEW_ID = 25400000001


def import_result(successes: list | None = None, failures: list | None = None) -> dict:
    return {"detailedImportResult": {"uploadId": "", "uploadUuid": None, "owner": 1, "fileSize": 100,
                                     "processingTime": 50, "creationDate": "2026-03-01 09:00:00.0",
                                     "ipAddress": None, "fileName": "x", "report": None,
                                     "successes": successes or [], "failures": failures or []}}


def success_body(activity_id: int = NEW_ID) -> dict:
    return import_result(successes=[{"internalId": activity_id, "externalId": "1", "messages": None}])


def duplicate_body(activity_id: int | None = 25400000002) -> dict:
    failure = {"externalId": "1", "messages": [{"code": 202, "content": "Duplicate Activity."}]}
    if activity_id is not None:
        failure["internalId"] = activity_id
    return import_result(failures=[failure])


def activity(corrected: bool) -> dict:
    return {"activityId": NEW_ID, "metadataDTO": {"elevationCorrected": corrected}}


class FakeGarmin:
    """Stands in for `safe_call`: records each call by method name (or callable `__name__`) and answers
    from a per-name script, in order; an `ApiError` answer is a failed call."""

    def __init__(self, script: dict[str, list]) -> None:
        self.script = {k: list(v) for k, v in script.items()}
        self.calls: list[tuple[str, tuple, dict]] = []
        self.sleeps: list[float] = []

    @property
    def names(self) -> list[str]:
        return [c[0] for c in self.calls]

    async def safe_call(self, fn, /, *args, **kwargs):
        name = fn if isinstance(fn, str) else fn.__name__
        self.calls.append((name, args, kwargs))
        answer = self.script[name].pop(0)
        if isinstance(answer, ApiError):
            return False, None, answer
        return True, answer, None

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)


@pytest.fixture
def garmin(tmp_path, monkeypatch):
    monkeypatch.setattr("pace.config.PACE_HOME", tmp_path)
    monkeypatch.setattr("pace.config.CACHE_DB", tmp_path / "cache.db")
    invalidated: list[tuple[str, ...]] = []
    monkeypatch.setattr("pace.writes.invalidate", invalidated.append)

    def make(**script) -> FakeGarmin:
        fake = FakeGarmin(script)
        fake.invalidated = invalidated
        monkeypatch.setattr("pace.upload.safe_call", fake.safe_call)
        monkeypatch.setattr("pace.commands._helpers.safe_call", fake.safe_call)
        monkeypatch.setattr("pace.upload._sleep", fake.sleep)
        return fake
    return make


def fit_file(tmp_path) -> Path:
    return write(tmp_path / "ride.fit", fit_bytes())


def gpx_file(tmp_path, name: str | None = "Morning Run", type_: str | None = "running") -> Path:
    return write(tmp_path / "run.gpx", gpx_text(GPX_TIMES, name=name, type_=type_))


def run_upload(path: Path, **kwargs) -> dict:
    return asyncio.run(upload.upload_file(path, **kwargs))


def test_upload_duplicate_overlap(tmp_path, garmin) -> None:
    row = _row("2026-03-01 09:01:20", 3500, "virtual_ride")
    row["activityId"] = 77
    fake = garmin(get_activities_by_date=[[row]])
    data = run_upload(fit_file(tmp_path))
    assert fake.names == ["get_activities_by_date"]
    assert fake.calls[0][1] == ("2026-02-28", "2026-03-02")
    assert data["action"] == "noop" and data["resource"] == "activity" and data["id"] is None
    assert data["duplicate_by"] == "overlap" and data["duplicate_of"] == 77
    assert data["start"] == "2026-03-01T09:00:00Z" and data["elapsed_s"] == 3600 and data["sport"] == "cycling"
    assert data["warnings"] == []


def test_upload_type_option_drives_duplicate_rule(tmp_path, garmin) -> None:
    # A ride the phone recorded as running, uploaded with --type cycling, matches the watch's cycling row.
    row = _row("2026-12-01 07:00:00", 1800, "road_biking")
    row["activityId"] = 88
    fake = garmin(get_activity_types=[TYPES], get_activities_by_date=[[row]])
    data = run_upload(gpx_file(tmp_path), type_key="cycling")
    assert "_post_upload" not in fake.names
    assert data["action"] == "noop" and data["duplicate_by"] == "overlap" and data["duplicate_of"] == 88
    assert data["sport"] == "cycling"


def test_upload_type_option_sets_sport_in_dry_run(tmp_path, garmin) -> None:
    garmin(get_activity_types=[TYPES], get_activities_by_date=[[]])
    assert run_upload(gpx_file(tmp_path), type_key="cycling", dry_run=True)["payload"]["sport"] == "cycling"


def test_upload_dry_run(tmp_path, garmin) -> None:
    fake = garmin(get_activity_types=[TYPES], get_activities_by_date=[[], []])
    gpx = run_upload(gpx_file(tmp_path), dry_run=True)
    fit = run_upload(fit_file(tmp_path), dry_run=True, name="Whoosh")
    assert "_post_upload" not in fake.names and fake.invalidated == []
    assert gpx["dry_run"] is True and fit["dry_run"] is True
    payload = gpx["payload"]
    assert payload["would"] == "upload" and payload["duplicate_of"] is None
    assert payload["start"] == "2026-12-01T07:00:00Z" and payload["elapsed_s"] == 1800
    assert payload["sport"] == "running" and payload["file"].endswith("run.gpx")
    steps = {s["step"]: s for s in payload["steps"]}
    assert list(steps) == ["upload", "update", "elevation"]
    assert "{id}" in steps["update"]["path"] and "{id}" in steps["elevation"]["path"]
    assert steps["update"]["json"]["activityName"] == "Morning Run"
    assert steps["update"]["json"]["activityTypeDTO"] == {"typeId": 1, "typeKey": "running", "parentTypeId": 17}
    assert steps["elevation"]["conditional"] is True and steps["elevation"]["form"] == {"elevationCorrected": "true"}
    fit_steps = fit["payload"]["steps"]
    assert [s["step"] for s in fit_steps] == ["upload", "update"]
    assert not any(s.get("conditional") for s in fit_steps)
    assert fit_steps[1]["json"] == {"activityId": "{id}", "activityName": "Whoosh"}


def test_upload_dry_run_duplicate_would_skip(tmp_path, garmin) -> None:
    row = _row("2026-03-01 09:00:00", 3600, "virtual_ride")
    garmin(get_activities_by_date=[[row]])
    payload = run_upload(fit_file(tmp_path), dry_run=True)["payload"]
    assert payload["would"] == "skip" and payload["duplicate_of"] == 1 and payload["steps"] == []


def test_upload_fit_id_at_once(tmp_path, garmin) -> None:
    fake = garmin(get_activities_by_date=[[]], _post_upload=[(201, success_body())])
    data = run_upload(fit_file(tmp_path))
    assert fake.names == ["get_activities_by_date", "_post_upload"]
    assert fake.calls[1][1] == (tmp_path / "ride.fit",)
    assert data["action"] == "create" and data["id"] == NEW_ID and data["duplicate_of"] is None
    assert "duplicate_by" not in data
    assert data["echo"] == {"file": str(tmp_path / "ride.fit"), "name": None, "type": None}
    assert data["warnings"] == []


def test_upload_gpx_type_name_elevation(tmp_path, garmin) -> None:
    fake = garmin(get_activity_types=[TYPES], get_activities_by_date=[[]], _post_upload=[(201, success_body())],
                  connectapi=[None], get_activity=[activity(True), activity(False)], _toggle_elevation=[None])
    data = run_upload(gpx_file(tmp_path))
    assert fake.names == ["get_activity_types", "get_activities_by_date", "_post_upload", "connectapi",
                          "get_activity", "_toggle_elevation", "get_activity"]
    _, args, kwargs = fake.calls[3]
    assert args == (f"/activity-service/activity/{NEW_ID}",) and kwargs["method"] == "PUT"
    assert kwargs["json"] == {"activityId": NEW_ID, "activityName": "Morning Run",
                              "activityTypeDTO": {"typeId": 1, "typeKey": "running", "parentTypeId": 17}}
    assert fake.calls[5][1] == (NEW_ID,)
    assert data["action"] == "create" and data["id"] == NEW_ID and data["warnings"] == []
    assert data["echo"]["name"] == "Morning Run" and data["echo"]["type"] == "running"


def test_upload_gpx_already_device_elevation(tmp_path, garmin) -> None:
    fake = garmin(get_activity_types=[TYPES], get_activities_by_date=[[]], _post_upload=[(201, success_body())],
                  connectapi=[None], get_activity=[activity(False)])
    data = run_upload(gpx_file(tmp_path))
    assert "_toggle_elevation" not in fake.names and fake.names.count("get_activity") == 1
    assert data["warnings"] == []


def test_upload_gpx_toggle_does_not_take(tmp_path, garmin) -> None:
    garmin(get_activity_types=[TYPES], get_activities_by_date=[[]], _post_upload=[(201, success_body())],
           connectapi=[None], get_activity=[activity(True), activity(True)], _toggle_elevation=[None])
    data = run_upload(gpx_file(tmp_path))
    assert data["id"] == NEW_ID and len(data["warnings"]) == 1


def test_upload_409_with_id(tmp_path, garmin) -> None:
    fake = garmin(get_activities_by_date=[[]], _post_upload=[(409, duplicate_body())])
    data = run_upload(fit_file(tmp_path))
    assert fake.names == ["get_activities_by_date", "_post_upload"] and fake.invalidated == []
    assert data["action"] == "noop" and data["id"] is None
    assert data["duplicate_by"] == "garmin" and data["duplicate_of"] == 25400000002


def test_upload_409_without_id(tmp_path, garmin) -> None:
    garmin(get_activities_by_date=[[]], _post_upload=[(409, "Conflict")])
    data = run_upload(fit_file(tmp_path))
    assert data["action"] == "noop" and data["duplicate_by"] == "garmin" and data["duplicate_of"] is None
    garmin(get_activities_by_date=[[]], _post_upload=[(409, duplicate_body(None))])
    assert run_upload(fit_file(tmp_path))["duplicate_of"] is None


def test_upload_2xx_failure_with_id_is_garmin_duplicate(tmp_path, garmin) -> None:
    fake = garmin(get_activities_by_date=[[]], _post_upload=[(202, duplicate_body())])
    data = run_upload(fit_file(tmp_path))
    assert fake.names == ["get_activities_by_date", "_post_upload"] and fake.invalidated == [] and fake.sleeps == []
    assert data["action"] == "noop" and data["id"] is None
    assert data["duplicate_by"] == "garmin" and data["duplicate_of"] == 25400000002


def test_upload_2xx_failure_without_id_is_rejected(tmp_path, garmin) -> None:
    body = import_result(failures=[{"externalId": "1", "messages": [{"code": 300, "content": "Bad file."}]}])
    fake = garmin(get_activities_by_date=[[]], _post_upload=[(202, body)])
    with pytest.raises(PaceError) as exc:
        run_upload(fit_file(tmp_path))
    assert exc.value.code == "rejected" and "ride.fit" in str(exc.value) and "Bad file." in str(exc.value)
    assert fake.invalidated == [] and fake.sleeps == []


def test_upload_2xx_failure_without_messages_is_rejected(tmp_path, garmin) -> None:
    garmin(get_activities_by_date=[[]], _post_upload=[(202, import_result(failures=[{"externalId": "1"}]))])
    with pytest.raises(PaceError, match="no reason given") as exc:
        run_upload(fit_file(tmp_path))
    assert exc.value.code == "rejected"


def test_upload_gpx_without_elevation_flag_warns(tmp_path, garmin) -> None:
    fake = garmin(get_activity_types=[TYPES], get_activities_by_date=[[]], _post_upload=[(201, success_body())],
                  connectapi=[None], get_activity=[{"activityId": NEW_ID, "metadataDTO": {}}])
    data = run_upload(gpx_file(tmp_path))
    assert "_toggle_elevation" not in fake.names
    assert data["id"] == NEW_ID and len(data["warnings"]) == 1
    assert data["warnings"][0].startswith("Elevation source not checked")


def test_upload_id_by_lookup(tmp_path, garmin) -> None:
    old = _row("2026-03-01 02:00:00", 3600, "cycling")
    old["activityId"] = 5
    new = _row("2026-03-01 09:00:00", 3600, "virtual_ride")
    new["activityId"] = NEW_ID
    fake = garmin(get_activities_by_date=[[old], [old], [old, new]],
                  _post_upload=[(202, {"detailedImportResult": {"uploadId": 123456}})])
    data = run_upload(fit_file(tmp_path))
    assert fake.names == ["get_activities_by_date", "_post_upload", "get_activities_by_date",
                          "get_activities_by_date"]
    assert fake.sleeps == [2, 4]
    assert data["action"] == "create" and data["id"] == NEW_ID and data["warnings"] == []


def test_upload_id_lookup_ignores_known_row(tmp_path, garmin) -> None:
    # A row already in step 3's list cannot be the new activity, even if it overlaps (another family).
    known = _row("2026-03-01 09:00:00", 3600, "running")
    known["activityId"] = 9
    garmin(get_activities_by_date=[[known], [known], [known], [known]],
           _post_upload=[(200, "accepted")])
    data = run_upload(fit_file(tmp_path))
    assert data["id"] is None


def test_upload_id_lookup_skips_malformed_rows(tmp_path, garmin) -> None:
    odd = _row("2026-03-01 09:00:00.0", 3600, "virtual_ride")
    odd["activityId"] = 3
    no_id = _row("2026-03-01 09:00:00", 3600, "virtual_ride")
    del no_id["activityId"]
    new = _row("2026-03-01 09:00:00", 3600, "virtual_ride")
    new["activityId"] = NEW_ID
    garmin(get_activities_by_date=[[], [odd, no_id, new]],
           _post_upload=[(202, {"detailedImportResult": {"uploadId": 123456}})])
    data = run_upload(fit_file(tmp_path))
    assert data["id"] == NEW_ID and data["warnings"] == []


def test_upload_id_not_found(tmp_path, garmin) -> None:
    fake = garmin(get_activity_types=[TYPES], get_activities_by_date=[[], [], [], []],
                  _post_upload=[(202, {"detailedImportResult": {"uploadId": 123456}})])
    data = run_upload(gpx_file(tmp_path))
    assert data["action"] == "create" and data["id"] is None and len(data["warnings"]) == 1
    assert "connectapi" not in fake.names and "get_activity" not in fake.names
    assert fake.sleeps == [2, 4, 8]


def test_upload_put_404_then_ok(tmp_path, garmin) -> None:
    fake = garmin(get_activities_by_date=[[]], _post_upload=[(201, success_body())],
                  connectapi=[ApiError("not_found", "Endpoint not found (404)", 404), None])
    data = run_upload(fit_file(tmp_path), name="Whoosh")
    assert fake.names.count("connectapi") == 2 and fake.sleeps == [2]
    assert data["id"] == NEW_ID and data["warnings"] == []


def test_upload_put_rejected_is_warning(tmp_path, garmin) -> None:
    fake = garmin(get_activity_types=[TYPES], get_activities_by_date=[[]], _post_upload=[(201, success_body())],
                  connectapi=[ApiError("rejected", "Garmin rejected the request (400): bad", 400)])
    data = run_upload(fit_file(tmp_path), type_key="cycling")
    assert fake.names.count("connectapi") == 1 and "get_activity" not in fake.names
    assert data["action"] == "create" and data["id"] == NEW_ID and len(data["warnings"]) == 1


def test_upload_toggle_fails_is_warning(tmp_path, garmin) -> None:
    garmin(get_activity_types=[TYPES], get_activities_by_date=[[]], _post_upload=[(201, success_body())],
           connectapi=[None], get_activity=[activity(True)],
           _toggle_elevation=[ApiError("network", "Server error (500)", 500)])
    data = run_upload(gpx_file(tmp_path))
    assert data["action"] == "create" and data["id"] == NEW_ID and len(data["warnings"]) == 1


def test_upload_upload_refused_raises(tmp_path, garmin) -> None:
    garmin(get_activities_by_date=[[]], _post_upload=[ApiError("rejected", "Garmin rejected the request (400)", 400)])
    with pytest.raises(PaceError) as e:
        run_upload(fit_file(tmp_path))
    assert e.value.code == "rejected"


def test_upload_gpx_without_type(tmp_path, garmin) -> None:
    fake = garmin()
    with pytest.raises(PaceError) as e:
        run_upload(gpx_file(tmp_path, type_=None))
    assert e.value.code == "bad_args" and "--type" in e.value.message
    assert fake.calls == []


def test_upload_unknown_type(tmp_path, garmin) -> None:
    fake = garmin(get_activity_types=[TYPES])
    with pytest.raises(PaceError) as e:
        run_upload(fit_file(tmp_path), type_key="virtual_rid")
    assert e.value.code == "bad_args" and "virtual_ride" in e.value.message
    assert fake.names == ["get_activity_types"]


def test_upload_types_read_is_cached(tmp_path, garmin) -> None:
    fake = garmin(get_activity_types=[TYPES], get_activities_by_date=[[], []])
    run_upload(gpx_file(tmp_path), dry_run=True)
    run_upload(gpx_file(tmp_path), dry_run=True)
    assert fake.names.count("get_activity_types") == 1


def test_upload_invalidates(tmp_path, garmin) -> None:
    fake = garmin(get_activity_types=[TYPES], get_activities_by_date=[[]], _post_upload=[(201, success_body())],
                  connectapi=[None], get_activity=[activity(False)])
    run_upload(gpx_file(tmp_path))
    assert fake.invalidated == [("get_activities_by_date:", "activities:", "get_last_activity"),
                                (f"get_activity:{NEW_ID}", f"zones:get_activity:{NEW_ID}")]
    row = _row("2026-12-01 07:00:00", 1800, "running")
    fake = garmin(get_activity_types=[TYPES], get_activities_by_date=[[row]])
    fake.invalidated.clear()
    run_upload(gpx_file(tmp_path))
    assert fake.invalidated == []


def test_upload_fit_without_name_skips_put_and_elevation_invalidation(tmp_path, garmin) -> None:
    fake = garmin(get_activities_by_date=[[]], _post_upload=[(201, success_body())])
    run_upload(fit_file(tmp_path))
    assert fake.invalidated == [("get_activities_by_date:", "activities:", "get_last_activity")]


class _Resp:
    def __init__(self, status: int, text: str) -> None:
        self.status_code, self.text = status, text


def test_post_upload_sends_file_and_keeps_409_body(tmp_path) -> None:
    from garth.exc import GarthHTTPError
    from requests import HTTPError

    path = fit_file(tmp_path)
    sent = {}

    class Garth:
        def post(self, sub, url, **kwargs):
            sent.update(sub=sub, url=url, name=kwargs["files"]["file"][0], api=kwargs["api"])
            if sent.get("conflict"):
                err = HTTPError("409 Client Error")
                err.response = _Resp(409, json.dumps(duplicate_body()))
                raise GarthHTTPError(msg="Error in request", error=err)
            return _Resp(201, json.dumps(success_body()))

    api = type("Api", (), {"garth": Garth()})()
    assert upload._post_upload(api, path) == (201, success_body())
    assert sent == {"sub": "connectapi", "url": "/upload-service/upload", "name": "ride.fit", "api": True}
    sent["conflict"] = True
    assert upload._post_upload(api, path) == (409, duplicate_body())


def test_post_upload_reraises_other_errors(tmp_path) -> None:
    from garth.exc import GarthHTTPError
    from requests import HTTPError

    class Garth:
        def post(self, *a, **kw):
            err = HTTPError("400 Client Error")
            err.response = _Resp(400, "bad")
            raise GarthHTTPError(msg="Error in request", error=err)

    with pytest.raises(GarthHTTPError):
        upload._post_upload(type("Api", (), {"garth": Garth()})(), fit_file(tmp_path))


def test_toggle_elevation_posts_form_without_parsing(tmp_path) -> None:
    sent = {}

    class Garth:
        def post(self, sub, url, **kwargs):
            sent.update(sub=sub, url=url, **kwargs)
            return _Resp(200, "")

    upload._toggle_elevation(type("Api", (), {"garth": Garth()})(), NEW_ID)
    assert sent == {"sub": "connectapi", "url": f"/activity-service/activity/toggleElevationCorrection/{NEW_ID}",
                    "data": {"elevationCorrected": "true"}, "api": True}


def test_post_upload_vanished_file_is_bad_args_error(tmp_path) -> None:
    gone = tmp_path / "gone.fit"
    with pytest.raises(ValueError, match="cannot read gone.fit"):
        upload._post_upload(type("Api", (), {"garth": object()})(), gone)


def test_device_elevation_first_read_fails_after_retries(garmin) -> None:
    err = ApiError("not_found", "Endpoint not found (404)", 404)
    fake = garmin(get_activity=[err, err, err, err])
    warning = asyncio.run(upload._device_elevation(NEW_ID))
    assert fake.sleeps == [2, 4, 8]
    assert fake.names == ["get_activity"] * 4 and "_toggle_elevation" not in fake.names
    assert warning is not None and warning.startswith("Elevation source not checked")


def test_device_elevation_second_read_fails_after_toggle(garmin) -> None:
    fake = garmin(get_activity=[activity(True), ApiError("network", "Server error (500)", 500)],
                  _toggle_elevation=[None])
    warning = asyncio.run(upload._device_elevation(NEW_ID))
    assert fake.names == ["get_activity", "_toggle_elevation", "get_activity"]
    assert warning is not None and warning.startswith("Elevation source switched, but not checked")
