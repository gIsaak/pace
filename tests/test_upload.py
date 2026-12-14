"""Reading a FIT or GPX file for upload: start, length and sport, without any Garmin call."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from pace import upload
from pace.envelope import PaceError
from tests.fitenc import encode_fit, fit_ts


def fit_bytes(sport: int = 2, sub_sport: int = 58, elapsed_s: int = 3600) -> bytes:
    """One session message: start 2026-12-13T17:03:40Z, sport and sub_sport enums (2/58 = cycling/virtual)."""
    return encode_fit([(18, [(2, 0x86, "I", fit_ts("2026-12-13T17:03:40+00:00")),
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
    assert info.start == datetime(2026, 12, 13, 17, 3, 40, tzinfo=UTC)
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
    assert info.start == datetime(2026, 12, 13, 17, 3, 40, tzinfo=UTC)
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


def test_list_window_crosses_midnight() -> None:
    info = _file(start=datetime(2026, 12, 1, 23, 30, tzinfo=UTC))
    assert upload.list_window(info) == ("2026-11-30", "2026-12-03")
