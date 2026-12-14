"""Upload a FIT or GPX file to Garmin Connect: local file reading first, then the duplicate rule and the flow.

Reading is pure: `read_file` opens the file, takes the start, the length and the sport, and touches no network.
Any file the upload cannot use is `bad_args`, named by file, before any Garmin call.
"""

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import fitdecode

from pace.envelope import PaceError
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
    return times[0], (times[-1] - times[0]).total_seconds(), type_key, (name or "").strip() or None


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
    if not start or not length:
        return None
    return (datetime.strptime(start, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC), float(length),
            family(row.get("activityType")))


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
