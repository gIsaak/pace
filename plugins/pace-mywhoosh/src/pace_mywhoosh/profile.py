"""MyWhoosh profile: FTP and weight against pace's, and the one write that changes them.

`set_profile` reads the whole player record, changes only the two paths below, writes it back whole, reads it
again and checks that exactly those two leaves changed. The record is read once more right before the write (no
other call in between, so an app write cannot be reverted for long) and once more after a short wait, to catch
the MyWhoosh app writing its own copy back.
"""

import copy
import time
from datetime import date, timedelta
from typing import Any

from pace import api, cyclingzones, plan
from pace.envelope import PaceError
from pace_mywhoosh import NAME, auth, client

FTP_TOLERANCE_W = 1
WEIGHT_TOLERANCE_KG = 0.1
FTP_RANGE = (50, 600)
WEIGHT_RANGE = (30, 250)
WEIGH_IN_DAYS = 90
SETTLE_S = 2
_sleep = time.sleep
FTP_PATH = ("PlayerDataStruct", "PlayerPersonalStruct", "FtpPlayer")
WEIGHT_PATH = ("PlayerDataStruct", "PlayerProfileStruct", "Weight")


def _dotted(path: tuple[str, ...]) -> str:
    return ".".join(path)


def _is_num(x: Any) -> bool:
    return isinstance(x, int | float) and not isinstance(x, bool)


def _leaf(record: dict[str, Any], path: tuple[str, ...]) -> Any:
    node: Any = record
    for key in path:
        node = node.get(key) if isinstance(node, dict) else None
    return node


def _differs(a: float | None, b: float | None, tolerance: float) -> bool | None:
    """Out of sync on values rounded to 0.01 (None when either side is unknown)."""
    if a is None or b is None:
        return None
    return round(abs(round(a, 2) - round(b, 2)), 2) >= tolerance


def _leaves(node: Any, path: str = "") -> dict[str, Any]:
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for k, v in node.items():
            out.update(_leaves(v, f"{path}.{k}" if path else str(k)))
        return out or {path: {}}
    if isinstance(node, list):
        out = {}
        for i, v in enumerate(node):
            out.update(_leaves(v, f"{path}[{i}]"))
        return out or {path: []}
    return {path: node}


def _diff(before: dict[str, Any], after: dict[str, Any]) -> set[str]:
    a, b = _leaves(before), _leaves(after)
    return {p for p in a.keys() | b.keys() if a.get(p, _MISSING) != b.get(p, _MISSING)}


_MISSING = object()


async def latest_weight_kg(today: date) -> tuple[float, str] | None:
    """The newest Garmin weigh-in of the last 90 days as (kg, date), or None."""
    start = today - timedelta(days=WEIGH_IN_DAYS)
    ok, payload, err = await api.safe_call("get_weigh_ins", start.isoformat(), today.isoformat())
    if not ok:
        raise PaceError.from_api(err)
    best: tuple[str, float] | None = None
    for item in (payload or {}).get("dailyWeightSummaries") or []:
        day = item.get("summaryDate")
        grams = (item.get("latestWeight") or {}).get("weight")
        if isinstance(day, str) and start.isoformat() <= day <= today.isoformat() and _is_num(grams):
            if best is None or day > best[0]:
                best = (day, grams / 1000)
    return None if best is None else (round(best[1], 1), best[0])


def _mywhoosh_values(record: dict[str, Any]) -> tuple[float | None, float | None]:
    ftp, weight = _leaf(record, FTP_PATH), _leaf(record, WEIGHT_PATH)
    return (float(ftp) if _is_num(ftp) else None, float(weight) if _is_num(weight) else None)


def _repush(today: date, target_ftp: float | None) -> list[int]:
    """Future active MyWhoosh sessions with a workout whose stored FTP differs from `target_ftp`."""
    if target_ftp is None:
        return []
    ids = []
    for s in plan.load()["sessions"]:
        remote = s.get("remote") or {}
        stored = (remote.get("ids") or {}).get("ftp")
        if (remote.get("plugin") == NAME and remote.get("active") and s["date"] >= today.isoformat()
                and (remote["ids"].get("workout_id") is not None)
                and _is_num(stored) and abs(target_ftp - stored) >= FTP_TOLERANCE_W):
            ids.append(s["id"])
    return sorted(ids)


async def show(today: date) -> dict[str, Any]:
    return await _compare(client.player_data(auth.session()), today)


async def _compare(record: dict[str, Any], today: date) -> dict[str, Any]:
    mw_ftp, mw_weight = _mywhoosh_values(record)
    pace_ftp = cyclingzones.current_ftp_w()
    latest = await latest_weight_kg(today)
    pace_weight, weight_date = latest if latest else (None, None)
    ftp_off = _differs(mw_ftp, pace_ftp, FTP_TOLERANCE_W)
    weight_off = _differs(mw_weight, pace_weight, WEIGHT_TOLERANCE_KG)
    target = pace_ftp if ftp_off else mw_ftp
    return {"mywhoosh": {"ftp": mw_ftp, "weight_kg": mw_weight},
            "pace": {"ftp": pace_ftp, "weight_kg": pace_weight, "weight_date": weight_date},
            "in_sync": {"ftp": None if ftp_off is None else not ftp_off,
                        "weight": None if weight_off is None else not weight_off},
            "repush": _repush(today, target)}


def _check_range(name: str, value: float, lo: float, hi: float, unit: str) -> None:
    if not lo <= value <= hi:
        raise PaceError("bad_args", f"{name} must be between {lo} and {hi} {unit}, got {value:g}")


async def set_profile(*, ftp: float | None, weight_kg: float | None, dry_run: bool, today: date) -> dict[str, Any]:
    if ftp is not None:
        _check_range("--ftp", ftp, *FTP_RANGE, "W")
    if weight_kg is not None:
        _check_range("--weight", weight_kg, *WEIGHT_RANGE, "kg")
    sess = auth.session()
    before = client.player_data(sess)
    mw_ftp, mw_weight = _mywhoosh_values(before)
    if ftp is None and weight_kg is None:
        info = await _compare(before, today)
        if info["in_sync"]["ftp"] is False:
            ftp = float(info["pace"]["ftp"])
        if info["in_sync"]["weight"] is False:
            weight_kg = float(info["pace"]["weight_kg"])
        if ftp is None and weight_kg is None:
            raise PaceError("bad_args", "nothing is out of sync, or pace has no FTP or weight to set",
                            hint="Pass --ftp or --weight to set a value yourself.")
    if ftp is not None:
        ftp = float(round(ftp))
        _check_range("FTP", ftp, *FTP_RANGE, "W")
    if weight_kg is not None:
        _check_range("weight", weight_kg, *WEIGHT_RANGE, "kg")
    wanted: dict[tuple[str, ...], float] = {}
    if ftp is not None and ftp != mw_ftp:
        wanted[FTP_PATH] = ftp
    if weight_kg is not None and weight_kg != mw_weight:
        wanted[WEIGHT_PATH] = float(weight_kg)
    changed = {_dotted(p): [_leaf(before, p), v] for p, v in wanted.items()}
    target = ftp if ftp is not None else mw_ftp
    result = {"changed": changed, "repush": _repush(today, target), "dry_run": dry_run}
    if dry_run or not wanted:
        return result
    current = client.player_data(sess)  # read and PUT adjacent: nothing else runs in between
    new = copy.deepcopy(current)
    for path, value in wanted.items():
        node = new
        for key in path[:-1]:
            node = node.get(key) if isinstance(node, dict) else None
        if not isinstance(node, dict):
            raise PaceError("internal", f"MyWhoosh player data has no {_dotted(path[:-1])} object")
        node[path[-1]] = value
    client.put_player_data(sess, new)
    after = client.player_data(sess)
    expected = {_dotted(p) for p in wanted}
    stray = sorted(_diff(current, after) - expected)
    missed = sorted(_dotted(p) for p, v in wanted.items() if _leaf(after, p) != v)
    if stray or missed:
        parts = []
        if stray:
            parts.append("other fields changed: " + ", ".join(stray))
        if missed:
            parts.append("requested fields not written: " + ", ".join(missed))
        raise PaceError("internal", "MyWhoosh profile write check failed; " + "; ".join(parts),
                        hint="Check the profile in the MyWhoosh app before retrying.")
    _sleep(SETTLE_S)
    later = client.player_data(sess)
    if any(_leaf(later, p) != v for p, v in wanted.items()):
        raise PaceError("internal", "MyWhoosh changed them back after the write: FTP or weight no longer hold the written values",
                        hint="The MyWhoosh app is probably open and wrote its own copy. Close it and run "
                             "`profile set` again.")
    return result
