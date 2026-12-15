"""Upload a FIT or GPX file to Garmin Connect: local file reading first, then the duplicate rule and the flow.

Reading is pure: `read_file` opens the file, takes the start, the length and the sport, and touches no network.
Any file the upload cannot use is `bad_args`, named by file, before any Garmin call.
`upload_file` is the whole flow; the CLI wraps it, and a plugin may call it per file.
"""

import asyncio
import difflib
import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import fitdecode
from garth.exc import GarthHTTPError

from pace import writes
from pace.api import ApiError, safe_call
from pace.cache import Cache
from pace.commands._helpers import cached_call
from pace.envelope import PaceError
from pace.httpstatus import http_status
from pace.sports import family

MIN_ELAPSED_S = 60

# `trk/type` (lowercased) -> Garmin type key; Strava already writes Garmin type keys there.
GPX_TYPES: dict[str, str] = {
    "running": "running",
    "trail_running": "trail_running",
    "cycling": "cycling",
    "walking": "walking",
    "hiking": "hiking",
}

# fitdecode's (sport, sub_sport) -> Garmin type key; looked up with the sub sport first, then (sport, None).
FIT_SPORTS: dict[tuple[str, str | None], str] = {
    ("cycling", "virtual_activity"): "virtual_ride",
    ("cycling", "indoor_cycling"): "indoor_cycling",
    ("cycling", None): "cycling",
    ("running", None): "running",
    ("walking", None): "walking",
    ("hiking", None): "hiking",
}


@dataclass(frozen=True)
class FileInfo:
    path: Path
    fmt: Literal["fit", "gpx"]
    start: datetime          # aware UTC
    elapsed_s: float
    sport: str               # a pace.sports family
    name: str | None         # GPX trk/name
    type_key: str | None     # Garmin type key, None when unmapped


class _Unreadable(Exception):
    """The file's content is unusable; the message is the short reason."""


def _utc(value: datetime) -> datetime:
    """Aware -> UTC; naive is taken as UTC (FIT and GPX without a zone are UTC by convention)."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _read_fit(path: Path) -> tuple[datetime, float, str | None, str | None]:
    session = None
    with fitdecode.FitReader(str(path), check_crc=fitdecode.CrcCheck.WARN) as reader:
        for frame in reader:
            if isinstance(frame, fitdecode.FitDataMessage) and frame.name == "session":
                session = frame
                break
    if session is None:
        raise _Unreadable("no session message")
    start = session.get_value("start_time", fallback=None)
    elapsed = session.get_value("total_elapsed_time", fallback=None)
    if not isinstance(start, datetime) or elapsed is None:
        raise _Unreadable("session has no start time or length")
    sport = session.get_value("sport", fallback=None)
    sub_sport = session.get_value("sub_sport", fallback=None)
    type_key = FIT_SPORTS.get((sport, sub_sport)) or FIT_SPORTS.get((sport, None))
    return _utc(start), float(elapsed), type_key, None


def _read_gpx(path: Path) -> tuple[datetime, float, str | None, str | None]:
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as e:
        raise _Unreadable(f"not valid XML ({e})") from e
    times = []
    for el in root.iterfind(".//{*}trkpt/{*}time"):
        try:
            times.append(_utc(datetime.fromisoformat((el.text or "").strip())))
        except ValueError as e:
            raise _Unreadable(f"bad point time {el.text!r}") from e
    if len(times) < 2:
        raise _Unreadable("fewer than two timed points")
    trk = root.find("{*}trk")
    name = trk.findtext("{*}name") if trk is not None else None
    type_ = trk.findtext("{*}type") if trk is not None else None
    type_key = GPX_TYPES.get((type_ or "").strip().lower())
    # Points out of time order still give the true span: earliest to latest.
    return min(times), (max(times) - min(times)).total_seconds(), type_key, (name or "").strip() or None


def read_file(path: str | Path) -> FileInfo:
    """Start (aware UTC), length, sport family and, for GPX, the track name and type of a FIT or GPX file."""
    p = Path(path)
    if not p.exists():
        raise PaceError("bad_args", f"{p.name}: file not found")
    if not p.is_file():
        raise PaceError("bad_args", f"{p.name}: not a file")
    fmt = p.suffix.lower().lstrip(".")
    if fmt not in ("fit", "gpx"):
        raise PaceError("bad_args", f"{p.name}: only .fit and .gpx files can be uploaded")
    try:
        start, elapsed, type_key, name = _read_fit(p) if fmt == "fit" else _read_gpx(p)
    except _Unreadable as e:
        raise PaceError("bad_args", f"{p.name}: {e}") from e
    except Exception as e:  # fitdecode and the OS raise many kinds; any of them means an unusable file
        raise PaceError("bad_args", f"{p.name}: cannot read the file ({type(e).__name__}: {e})") from e
    if elapsed < MIN_ELAPSED_S:
        raise PaceError("bad_args", f"{p.name}: activity is {elapsed:.0f} s long, Garmin needs at least "
                                    f"{MIN_ELAPSED_S} s")
    return FileInfo(p, fmt, start, elapsed, family(type_key), name, type_key)


def garmin_span(row: dict) -> tuple[datetime, float, str] | None:
    """A Garmin activity row -> (start as aware UTC, length in s, sport family); None without a start or a length."""
    start, length = row.get("startTimeGMT"), row.get("elapsedDuration") or row.get("duration")
    if not isinstance(start, str) or not length:
        return None
    try:
        return (datetime.strptime(start, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC), float(length),
                family(row.get("activityType")))
    except (ValueError, TypeError):
        return None


def is_duplicate(info: FileInfo, rows: list[dict]) -> dict | None:
    """The first row overlapping the file by at least half of the shorter span, in the same family or either `other`."""
    file_end = info.start.timestamp() + info.elapsed_s
    for row in rows:
        span = garmin_span(row)
        if span is None:
            continue
        start, length, fam = span
        if fam != info.sport and "other" not in (fam, info.sport):
            continue
        overlap = min(file_end, start.timestamp() + length) - max(info.start.timestamp(), start.timestamp())
        if overlap > 0 and overlap >= min(info.elapsed_s, length) / 2:
            return row
    return None


def list_window(info: FileInfo) -> tuple[str, str]:
    """UTC dates from the day before the file's start to the day after its end, as `YYYY-MM-DD`."""
    end = datetime.fromtimestamp(info.start.timestamp() + info.elapsed_s, UTC)
    return (info.start - timedelta(days=1)).date().isoformat(), (end + timedelta(days=1)).date().isoformat()


# ---- the upload flow ----

_sleep = asyncio.sleep          # patched out in tests
_RETRY_DELAYS = (2, 4, 8)       # seconds before each retry of a 404 or each id lookup
TYPES_TTL = 30 * 86400
UPLOAD_PATH = "/upload-service/upload"
ACTIVITY_PATH = "/activity-service/activity/{id}"
TOGGLE_PATH = "/activity-service/activity/toggleElevationCorrection/{id}"
TOGGLE_FORM = {"elevationCorrected": "true"}
LIST_PREFIXES = ("get_activities_by_date:", "activities:", "get_last_activity")


def _parse_body(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


def _post_upload(api: Any, path: Path) -> tuple[int, Any]:
    """The library's upload request, keeping the reply: (status, JSON or text). A 409 (Garmin already has
    the activity) is returned with its body; any other error is raised for `safe_call` to map."""
    try:
        fh = path.open("rb")
    except OSError as err:
        raise ValueError(f"cannot read {path.name}: {err}") from err
    try:
        with fh:
            resp = api.garth.post("connectapi", UPLOAD_PATH, files={"file": (path.name, fh)}, api=True)
    except GarthHTTPError as err:
        if http_status(err) != 409:
            raise
        resp = getattr(err.error, "response", None)
        return 409, _parse_body(getattr(resp, "text", "") or "")
    return resp.status_code, _parse_body(resp.text)


def _toggle_elevation(api: Any, activity_id: int) -> None:
    """Flip the elevation source (Garmin's correction on <-> device); the reply may be empty, so it is not parsed."""
    api.garth.post("connectapi", TOGGLE_PATH.format(id=activity_id), data=TOGGLE_FORM, api=True)


def _import_entries(body: Any, key: str) -> list[dict]:
    """`detailedImportResult.<key>[]` of an upload reply, dicts only."""
    result = body.get("detailedImportResult") if isinstance(body, dict) else None
    entries = result.get(key) if isinstance(result, dict) else None
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def _import_ids(body: Any, key: str) -> list[int]:
    """`detailedImportResult.<key>[].internalId` of an upload reply, skipping entries without one."""
    return [e["internalId"] for e in _import_entries(body, key) if e.get("internalId")]


def _failure_reason(failures: list[dict]) -> str:
    """The `messages[].content` of an upload reply's failures, joined; a fallback when Garmin gave none."""
    texts = [m["content"] for f in failures for m in f.get("messages") or []
             if isinstance(m, dict) and isinstance(m.get("content"), str) and m["content"].strip()]
    return "; ".join(texts) or "no reason given"


async def _activity_type(type_key: str) -> dict:
    """`{typeId, typeKey, parentTypeId}` of a Garmin type key; an unknown key is `bad_args` with close keys."""
    cache = Cache()
    try:
        types = await cached_call("get_activity_types", cache=cache, ttl=TYPES_TTL)
    finally:
        cache.close()
    by_key = {t["typeKey"]: t for t in types or [] if isinstance(t, dict) and t.get("typeKey")}
    found = by_key.get(type_key)
    if found is None:
        close = difflib.get_close_matches(type_key, list(by_key), n=5)
        hint = f"; close: {', '.join(close)}" if close else ""
        raise PaceError("bad_args", f"unknown activity type {type_key!r}{hint}")
    return {"typeId": found["typeId"], "typeKey": found["typeKey"], "parentTypeId": found["parentTypeId"]}


async def _list(info: FileInfo) -> tuple[bool, Any, ApiError | None]:
    return await safe_call("get_activities_by_date", *list_window(info))


async def _retrying_404(fn: Any, *args: Any, **kwargs: Any) -> tuple[bool, Any, ApiError | None]:
    """`safe_call`, tried again 2, 4 and 8 s later while Garmin answers 404 (still processing the upload)."""
    ok, result, err = await safe_call(fn, *args, **kwargs)
    for delay in _RETRY_DELAYS:
        if ok or err is None or err.http != 404:
            break
        await _sleep(delay)
        ok, result, err = await safe_call(fn, *args, **kwargs)
    return ok, result, err


async def _find_new(info: FileInfo, known: set[Any]) -> int | None:
    """The id of an activity overlapping the file that was not in the first list; up to 3 live reads."""
    for delay in _RETRY_DELAYS:
        await _sleep(delay)
        ok, rows, _ = await _list(info)
        if not ok:
            continue
        fresh = [r for r in rows or [] if r.get("activityId") is not None and r["activityId"] not in known]
        row = is_duplicate(info, fresh)
        if row is not None:
            return row["activityId"]
    return None


def _corrected(act: Any) -> bool | None:
    meta = act.get("metadataDTO") if isinstance(act, dict) else None
    return meta.get("elevationCorrected") if isinstance(meta, dict) else None


async def _device_elevation(activity_id: int) -> str | None:
    """Switch a GPX upload to the device's elevation when Garmin corrected it; a warning on failure, else None."""
    ok, act, err = await _retrying_404("get_activity", activity_id)
    if not ok:
        return f"Elevation source not checked: {err.message if err else 'no reply'}."
    corrected = _corrected(act)
    if corrected is None:
        return "Elevation source not checked: Garmin's activity reply has no elevation-correction flag."
    if corrected is False:
        return None
    ok, _, err = await safe_call(_toggle_elevation, activity_id)
    if not ok:
        return f"Elevation source not switched to the device: {err.message if err else 'no reply'}."
    ok, act, err = await safe_call("get_activity", activity_id)
    if not ok:
        return f"Elevation source switched, but not checked: {err.message if err else 'no reply'}."
    if _corrected(act) is not False:
        return "Elevation source switch sent, but Garmin still reports corrected elevation."
    return None


def _utc_iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


async def upload_file(path: str | Path, *, name: str | None = None, type_key: str | None = None,
                      dry_run: bool = False) -> dict:
    """Upload one FIT or GPX file unless Garmin already has the activity, then set its name, type and, for
    GPX, the device's elevation. Returns the result `data` (or the dry-run payload). Raises `PaceError` only
    before the upload lands; later failures are `warnings`."""
    info = read_file(path)
    put_name = name or info.name
    put_key = type_key or (info.type_key if info.fmt == "gpx" else None)
    if info.fmt == "gpx" and put_key is None:
        raise PaceError("bad_args", f"{info.path.name}: the GPX file names no known activity type; "
                                    "give one with --type (e.g. running, cycling)")
    type_dto = await _activity_type(put_key) if put_key else None
    # --type decides the sport too: the duplicate rule and the result use the type the activity will have.
    info = replace(info, sport=family(type_key or info.type_key))

    ok, rows, err = await _list(info)
    if not ok:
        assert err is not None
        raise PaceError.from_api(err)
    rows = rows or []
    dup = is_duplicate(info, rows)
    duplicate_of = dup.get("activityId") if dup is not None else None

    update: dict[str, Any] = {}
    if put_name:
        update["activityName"] = put_name
    if type_dto:
        update["activityTypeDTO"] = type_dto

    if dry_run:
        steps: list[dict] = []
        if dup is None:
            steps.append({"step": "upload", "path": UPLOAD_PATH, "form": {"file": info.path.name}})
            if update:
                steps.append({"step": "update", "path": ACTIVITY_PATH, "json": {"activityId": "{id}", **update}})
            if info.fmt == "gpx":
                steps.append({"step": "elevation", "path": TOGGLE_PATH, "form": TOGGLE_FORM, "conditional": True})
        return {"dry_run": True, "payload": {
            "file": str(info.path), "start": _utc_iso(info.start), "elapsed_s": info.elapsed_s,
            "sport": info.sport, "would": "upload" if dup is None else "skip", "duplicate_of": duplicate_of,
            "steps": steps}}

    result: dict[str, Any] = {
        "action": "create", "resource": "activity", "id": None,
        "echo": {"file": str(info.path), "name": put_name, "type": put_key},
        "start": _utc_iso(info.start), "elapsed_s": info.elapsed_s, "sport": info.sport,
        "duplicate_of": None, "warnings": []}
    if dup is not None:
        return {**result, "action": "noop", "duplicate_of": duplicate_of, "duplicate_by": "overlap"}

    ok, reply, err = await safe_call(_post_upload, info.path)
    if not ok:
        assert err is not None
        raise PaceError.from_api(err)
    status, body = reply
    if status == 409:
        found = _import_ids(body, "failures")
        return {**result, "action": "noop", "duplicate_of": found[0] if found else None, "duplicate_by": "garmin"}

    ids = _import_ids(body, "successes")
    failures = _import_entries(body, "failures")
    if not ids and failures:
        # A 2xx that only lists failures: an internalId there is Garmin's existing copy, else a refusal.
        found = _import_ids(body, "failures")
        if found:
            return {**result, "action": "noop", "duplicate_of": found[0], "duplicate_by": "garmin"}
        raise PaceError("rejected", f"{info.path.name}: Garmin refused the file: {_failure_reason(failures)}")

    writes.invalidate(LIST_PREFIXES)
    activity_id = ids[0] if ids else await _find_new(info, {r.get("activityId") for r in rows})
    if activity_id is None:
        result["warnings"].append("Garmin accepted the upload but sent no activity id, and the activity list "
                                  "does not show it yet; check `pace activity list` (name, type and elevation "
                                  "source were not set).")
        return result
    result["id"] = activity_id

    if update:
        ok, _, err = await _retrying_404("connectapi", ACTIVITY_PATH.format(id=activity_id), method="PUT",
                                         json={"activityId": activity_id, **update})
        if not ok:
            result["warnings"].append(f"Name and type not set: {err.message if err else 'no reply'}.")
    if info.fmt == "gpx":
        warning = await _device_elevation(activity_id)
        if warning:
            result["warnings"].append(warning)
    if update or info.fmt == "gpx":
        writes.invalidate((f"get_activity:{activity_id}", f"zones:get_activity:{activity_id}"))
    return result
