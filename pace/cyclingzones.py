"""Cycling thresholds and HR/power zones: record store, derivation, due rule, status.

Stored at $PACE_HOME/zones-cycling.json, apart from the running store (pace/zones.py), whose record rules it
shares: sources, per-threshold current, accept, remove, the estimates log and the running max HR. Nothing is
copied between the two stores. Pure module: no Garmin calls.
Methods: docs/superpowers/specs/2026-12-13-cycling-zones-methods.md ("methods doc" below).
"""

import copy
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any

from pace import config, store, zones
from pace.cycling import DECLARED_S, _declared_ok
from pace.envelope import PaceError
from pace.sports import family
from pace.zones import CONFIDENCES, SOURCES, THRESHOLDS, R, accept, current, log_estimate, provenance, remove, update_hr_max

POWER_RULE = "coggan-7z-v1"
POWER_FLOOR_KEYS = tuple(f"zone{i}Floor" for i in range(1, 8))
COGGAN = (0.0, 0.55, 0.75, 0.90, 1.05, 1.20, 1.50)   # floors as fractions of FTP (methods doc 11); FTP is set to CP
EFFORT_KEYS = ("activity", "date", "duration_s", "power_w")
HR_SPORT, FALLBACK_SPORT = "CYCLING", "DEFAULT"   # Garmin's HR-zone entry rides use, and the one used without it
FIELD_METHODS = {"lt1": ("CF1",), "lt2": ("CF2",)}     # methods doc 13
EFFORT_SET_DAYS = 56                    # a set of stored efforts counts as an LT2 field test for 8 weeks
STAMP_FORMAT = "%Y-%m-%d %H:%M:%S"      # as Garmin's `startTimeGMT`, so the two compare as text
APPLIED_SOURCES = 3                     # rides read per kind for the applied check (bounds the calls)
BEST_KEYS = {"p_420": "maxAvgPower_300", "p_720": "maxAvgPower_600"}   # methods doc 13: a ride that beats a best

EMPTY: dict[str, Any] = {"records": [], "current": {"lt1": None, "lt2": None}, "next_id": 1, "estimates": [],
                         "hr_max": None, "efforts": [], "pushed": {}}
PUSH_KINDS = ("hr", "power")

__all__ = ["CONFIDENCES", "SOURCES", "THRESHOLDS", "R", "accept", "current", "log_estimate", "provenance", "remove",
           "update_hr_max", "load", "transaction", "add_record", "add_effort", "derive", "due", "status", "push_body",
           "power_push_body", "stamp_push", "rides_since_push", "applied"]


def zones_path() -> Path:
    return config.PACE_HOME / "zones-cycling.json"


def _bad(msg: str, hint: str | None = None) -> PaceError:
    return PaceError("bad_args", msg, hint=hint)


def _num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _effort_ok(e: Any) -> bool:
    if not isinstance(e, dict) or not isinstance(e.get("activity"), int) or not isinstance(e.get("date"), str):
        return False
    try:
        date.fromisoformat(e["date"])
    except ValueError:
        return False
    return all(_num(e.get(k)) and e[k] > 0 for k in ("duration_s", "power_w"))


# --- store ---

def _stamp_ok(stamp: Any) -> bool:
    return isinstance(stamp, dict) and isinstance(stamp.get("at"), str) and isinstance(stamp.get("floors"), dict)


def load() -> dict[str, Any]:
    path = zones_path()
    data = store.load_json(path, EMPTY, "cycling zones")
    records, cur, estimates = data.get("records"), data.get("current"), data.get("estimates")
    hr_max, efforts, pushed = data.get("hr_max"), data.get("efforts", []), data.get("pushed", {})
    if (not isinstance(records, list)
            or not all(isinstance(r, dict) and isinstance(r.get("id"), int) and not isinstance(r["id"], bool) for r in records)
            or not isinstance(cur, dict) or not isinstance(estimates, list)
            or not all(isinstance(e, dict) for e in estimates) or not (hr_max is None or isinstance(hr_max, dict))
            or not isinstance(efforts, list) or not all(_effort_ok(e) for e in efforts)
            or not isinstance(pushed, dict) or not all(_stamp_ok(v) for v in pushed.values())):
        raise PaceError("internal", "cycling zones has an unexpected shape",
                        hint=f"Inspect or move {path}; pace never overwrites it.")
    ids = {r["id"] for r in records}
    data["current"] = {t: (cur.get(t) if cur.get(t) in ids else None) for t in THRESHOLDS}
    data["hr_max"], data["efforts"], data["pushed"] = hr_max, efforts, pushed
    next_id = data.get("next_id")
    data["next_id"] = max(next_id if isinstance(next_id, int) and not isinstance(next_id, bool) else 1,
                          max(ids, default=0) + 1)
    for r in records:
        for t in THRESHOLDS:
            r.setdefault(t, None)
        r.setdefault("details", {})
        r.setdefault("activities", [])
    return data


@contextmanager
def transaction() -> Iterator[dict[str, Any]]:
    """Locked read-modify-write; the file is saved only when the block exits cleanly."""
    path = zones_path()
    with store.locked(path):
        data = load()
        yield data
        store.save_json(path, data)


# --- records ---

def _threshold(raw: Any, t: str) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise _bad(f"{t} must be an object with hr and power_w")
    hr = zones._check_hr(raw.get("hr"), f"{t} hr")
    power = raw.get("power_w")
    if power is not None and (not _num(power) or power <= 0):
        raise _bad(f"{t} power must be a positive number of watts, got {power!r}")
    return {"hr": hr, "power_w": power} if hr is not None or power is not None else None


def add_record(data: dict[str, Any], record: dict[str, Any], *, today: date) -> dict[str, Any]:
    """Validate and store a record; a lab record becomes current per threshold when not older."""
    source = record.get("source")
    if source not in SOURCES:
        raise _bad(f"source must be one of {', '.join(SOURCES)}, got {source!r}")
    try:
        day = date.fromisoformat(str(record.get("date")))
    except ValueError:
        raise _bad(f"invalid date {record.get('date')!r}; use YYYY-MM-DD") from None
    if day > today:
        raise _bad(f"date {day.isoformat()} is in the future")
    lt1, lt2 = _threshold(record.get("lt1"), "lt1"), _threshold(record.get("lt2"), "lt2")
    if lt1 is None and lt2 is None:
        raise _bad("a record needs at least one threshold value (lt1 or lt2, hr or power)")
    max_hr = zones._check_hr(record.get("max_hr"), "max_hr")
    rest_hr = zones._check_hr(record.get("rest_hr"), "rest_hr")
    zones._check_pair({"lt1": lt1}, {"lt2": lt2}, max_hr)
    confidence = record.get("confidence")
    if confidence is not None and confidence not in CONFIDENCES:
        raise _bad(f"confidence must be one of {', '.join(CONFIDENCES)}")
    stored = {
        "id": data["next_id"], "date": day.isoformat(), "source": source, "method": record.get("method"),
        "lt1": lt1, "lt2": lt2, "max_hr": max_hr, "rest_hr": rest_hr, "cp_w": record.get("cp_w"),
        "w_prime_j": record.get("w_prime_j"), "activities": list(record.get("activities") or []),
        "confidence": confidence, "notes": record.get("notes"), "details": dict(record.get("details") or {}),
    }
    auto: list[str] = []
    if source == "lab":
        for t in THRESHOLDS:
            cur = zones._current_record(data, t)
            if stored[t] is not None and (cur is None or day.isoformat() >= cur["date"]):
                auto.append(t)
        zones._pair_with(data, stored, auto)
    data["records"].append(stored)
    data["next_id"] += 1
    for t in auto:
        data["current"][t] = stored["id"]
    if max_hr is not None:
        update_hr_max(data, max_hr, activity=None, day=day)
    return stored


def add_effort(data: dict[str, Any], effort: dict[str, Any]) -> dict[str, Any]:
    """Store a declared maximal effort (methods doc 8) as a point for C1. One per activity and duration: a new
    analysis of the same lap replaces it, and a CP test keeps its three efforts."""
    stored = {k: effort[k] for k in EFFORT_KEYS}
    same = lambda e: e.get("activity") == stored["activity"] and e.get("duration_s") == stored["duration_s"]  # noqa: E731
    data["efforts"] = sorted([e for e in data["efforts"] if not same(e)] + [stored],
                             key=lambda e: (str(e.get("date")), str(e.get("activity")), e.get("duration_s")))
    return stored


# --- derivation (methods doc 11) ---

def power_floors(cp_w: float | None) -> dict[str, int] | None:
    """Seven Garmin power floors by rule coggan-7z-v1 (Coggan's levels on FTP = CP); None without CP."""
    if cp_w is None:
        return None
    ftp = R(cp_w)
    return {**{k: R(f * ftp) for k, f in zip(POWER_FLOOR_KEYS, COGGAN, strict=True)}, "functionalThresholdPower": ftp}


def current_ftp_w(data: dict[str, Any] | None = None) -> int | None:
    """The cycling FTP pace holds: CP of the current LT2 record, rounded half up; None without one."""
    power = zones._power(zones.current(data if data is not None else load())["lt2"], "lt2")
    return None if power is None else R(power)


def power_floor_errors(floors: dict[str, int] | None) -> list[str]:
    if not floors:
        return []
    return [f"{a} {floors[a]} is not below {b} {floors[b]} (floors must be strictly increasing)"
            for a, b in zip(POWER_FLOOR_KEYS, POWER_FLOOR_KEYS[1:], strict=False) if floors[a] >= floors[b]]


def derive(record_lt1: dict[str, Any] | None, record_lt2: dict[str, Any] | None, *, hr_max: int | None) -> dict[str, Any]:
    """Zones per methods doc 11: HR by lt-5z-v1 (as running), power by coggan-7z-v1; missing inputs give None pieces.

    Three-zone power entries: {"zone", "power_min", "power_max"} in watts, inclusive bounds; they split at LT1 and CP,
    which are not floors of the seven power zones, so three-zone time comes from the samples, not from zone seconds.
    """
    hr = zones.derive(record_lt1, record_lt2, h2=None, hr_max=hr_max)
    p1, p2 = zones._power(record_lt1, "lt1"), zones._power(record_lt2, "lt2")
    three_power = None
    if p1 is not None and p2 is not None:
        a, b = R(p1), R(p2)
        three_power = [{"zone": 1, "power_min": None, "power_max": a - 1}, {"zone": 2, "power_min": a, "power_max": b - 1},
                       {"zone": 3, "power_min": b, "power_max": None}]
    floors = power_floors(p2)
    return {"rule": hr["rule"], "power_rule": POWER_RULE, "three_hr": hr["three_hr"], "three_power": three_power,
            "floors": hr["floors"], "power_floors": floors, "floor_errors": hr["floor_errors"],
            "power_floor_errors": power_floor_errors(floors)}


# --- due rule (methods doc 13) ---

def _estimate_reasons(data: dict[str, Any], today: date, rides_since: list[dict[str, Any]]) -> list[str]:
    reasons = []
    last = zones._last_estimates(data, 1)
    last_day = zones._day(last[0].get("date")) if last else None
    if last_day is None:
        reasons.append("no complete estimate yet")
    elif (today - last_day).days >= zones.ESTIMATE_EVERY_DAYS:
        reasons.append(f"estimate: last complete one is {(today - last_day).days} days old")
    day_of = lambda r: zones._day(r.get("startTimeLocal") or r.get("date"))  # noqa: E731
    fresh = [r for r in rides_since if last_day is None or (day_of(r) or last_day) > last_day]
    if any((r.get("eventType") or {}).get("typeKey") == "race" for r in fresh if isinstance(r.get("eventType"), dict)):
        reasons.append("estimate: a race since the last estimate")
    for key, bound in BEST_KEYS.items():
        best = last[0].get(key) if last else None
        if best is not None and any((r.get(bound) or 0) > best for r in fresh):
            reasons.append(f"estimate: a ride since the last estimate beats a best effort ({bound} above {best:g} W)")
            break
    days = sorted(d for d in (day_of(r) for r in rides_since) if d)
    for prev, nxt in zip(days, days[1:], strict=False):
        if (nxt - prev).days >= zones.BREAK_DAYS and (today - nxt).days >= zones.RETRAIN_DAYS:
            reasons.append(f"estimate: {zones.RETRAIN_DAYS} days of training after a break of {(nxt - prev).days} days")
            break
    return reasons


def field_tests(data: dict[str, Any], t: str, today: date) -> list[dict[str, Any]]:
    """What counts as a field test (methods doc 13): CF1 records for LT1; for LT2, CF2 records and one entry for a
    set of stored efforts of the last 8 weeks that can carry the CP fit (3 or more, methods doc 3), dated by its
    newest effort. A time-trial HR record (`tt`) holds no threshold power and is no LT2 field test."""
    tests = [r for r in data["records"]
             if r.get("source") == "field_test" and r.get("method") in FIELD_METHODS[t] and zones._has(r, t)]
    if t == "lt2":
        recent = [e for e in data["efforts"] if DECLARED_S[0] <= e["duration_s"] <= DECLARED_S[1]
                  and (day := zones._day(e["date"])) is not None and 0 <= (today - day).days <= EFFORT_SET_DAYS]
        if _declared_ok(recent):
            tests.append({"date": max(str(e["date"]) for e in recent)})
    return tests


def due(data: dict[str, Any], *, today: date, rides_since: list[dict[str, Any]]) -> dict[str, Any]:
    """Which re-estimate or retest is due. `rides_since`: list rows of the rides after the last estimate plus the
    last ride before it. A current LT1 from the C3 proxy is an estimate, so its field test is due at once."""
    est = _estimate_reasons(data, today, rides_since)
    fields = {t: zones._field_test_reasons(data, t, today, field_tests(data, t, today)) for t in THRESHOLDS}
    return {"estimate": bool(est), "field_test": {t: bool(fields[t]) for t in THRESHOLDS},
            "reasons": est + fields["lt1"] + fields["lt2"]}


# --- status ---

def garmin_hr_entry(garmin_zones: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """Garmin's HR-zone entry rides are zoned from: CYCLING, else DEFAULT."""
    for sport in (HR_SPORT, FALLBACK_SPORT):
        for entry in garmin_zones or []:
            if entry.get("sport") == sport:
                return entry
    return None


def garmin_power_entry(garmin_power: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    return next((e for e in garmin_power or [] if e.get("sport") == HR_SPORT), None)


def status(data: dict[str, Any], *, today: date, garmin_zones: list[dict[str, Any]] | None,
           garmin_power: list[dict[str, Any]] | None, rides_since: list[dict[str, Any]]) -> dict[str, Any]:
    cur = current(data)
    hr_max = (data.get("hr_max") or {}).get("bpm")
    derived = derive(cur["lt1"], cur["lt2"], hr_max=hr_max)
    records, candidates = [], []
    for r in sorted(data["records"], key=lambda r: (r["date"], r["id"]), reverse=True):
        held = [t for t in THRESHOLDS if data["current"].get(t) == r["id"]]
        records.append({**r, "current_for": held})
        newer = [t for t in THRESHOLDS if zones._has(r, t) and t not in held
                 and (cur[t] is None or r["date"] > cur[t]["date"])]
        if newer:
            candidates.append({**r, "candidate_for": newer})
    g_hr, g_pw = garmin_hr_entry(garmin_zones), garmin_power_entry(garmin_power)
    floors, pfloors = derived["floors"], derived["power_floors"]
    hr_sync = pw_sync = None
    if g_hr is not None and floors is not None:
        hr_sync = g_hr.get("sport") == HR_SPORT and all(g_hr.get(k) == floors[k] for k in zones.FLOOR_KEYS)
    if g_pw is not None and pfloors is not None:
        pw_sync = all(R(g_pw.get(k) or 0) == pfloors[k] for k in (*POWER_FLOOR_KEYS, "functionalThresholdPower"))
    return {
        "sport": "cycling", "current": {t: provenance(cur[t]) for t in THRESHOLDS},
        "expired": {t: zones._expired(cur[t], today) for t in THRESHOLDS},
        "zones": derived, "records": records, "candidates": candidates,
        "due": due(data, today=today, rides_since=rides_since), "hr_max": data.get("hr_max"),
        "efforts": copy.deepcopy(data["efforts"]),
        "garmin": {"hr": g_hr, "power": g_pw}, "in_sync": {"hr": hr_sync, "power": pw_sync},
    }


# --- Garmin write (methods doc 11; plan Task 0, steps 7 and 8) ---

def push_body(garmin_zones: Any, floors: dict[str, Any], *, hr_max: int | None) -> dict[str, Any]:
    """The cycling HR-zones write: the CYCLING entry gets the five floors, as `zones.push_body` does for running
    (`maxHeartRateUsed` replaced only by a higher cycling max, zone5Floor below the value sent, `changeState`
    CHANGED). Without a CYCLING entry one is made from DEFAULT. The PUT replaces Garmin's whole list, so every
    other entry is sent as read. Returns {"before", "after", "created", "body"}; `before` is null when created."""
    entries = garmin_zones if isinstance(garmin_zones, list) else []
    body = copy.deepcopy(entries)
    entry = next((e for e in body if isinstance(e, dict) and e.get("sport") == HR_SPORT), None)
    before = copy.deepcopy(entry)
    if entry is None:
        base = next((e for e in body if isinstance(e, dict) and e.get("sport") == FALLBACK_SPORT), None)
        if base is None:
            raise PaceError("endpoint_unavailable", f"Garmin's HR zones have no {HR_SPORT} or {FALLBACK_SPORT} entry",
                            hint="Set the HR zones once in the Garmin Connect app, then push again; do not retry unchanged.")
        entry = {**copy.deepcopy(base), "sport": HR_SPORT}
        body.append(entry)
    entry.update({k: floors[k] for k in zones.FLOOR_KEYS})
    kept = entry.get("maxHeartRateUsed")
    kept = kept if isinstance(kept, (int, float)) else None
    if hr_max is not None and (kept is None or hr_max > kept):
        entry["maxHeartRateUsed"] = kept = hr_max
    if kept is None or floors["zone5Floor"] >= kept:
        raise PaceError("bad_args", f"zone5Floor {floors['zone5Floor']} is not below the max HR to send {kept} ({HR_SPORT} entry)",
                        hint="pace learns the cycling max HR from rides (`zones estimate --sport cycling`) and from "
                             "lab records with --max-hr; push again once it is known.")
    entry["changeState"] = "CHANGED"
    return {"before": before, "after": entry, "created": before is None, "body": body}


def power_push_body(garmin_power: Any, floors: dict[str, int]) -> dict[str, Any]:
    """The power-zones write: Garmin's CYCLING entry gets the seven floors and CP as `functionalThresholdPower`
    (floats, as Garmin stores them); every other entry and field is sent as read."""
    entries = garmin_power if isinstance(garmin_power, list) else []
    body = copy.deepcopy(entries)
    entry = next((e for e in body if isinstance(e, dict) and e.get("sport") == HR_SPORT), None)
    if entry is None:
        raise PaceError("endpoint_unavailable", f"Garmin's power zones have no {HR_SPORT} entry",
                        hint="Set a cycling FTP once in the Garmin Connect app, then push again; do not retry unchanged.")
    before = copy.deepcopy(entry)
    entry.update({k: float(floors[k]) for k in (*POWER_FLOOR_KEYS, "functionalThresholdPower")})
    return {"before": before, "after": entry, "body": body}


def stamp_push(data: dict[str, Any], kind: str, floors: dict[str, Any], *, at: datetime) -> None:
    """Remember what was pushed and when (UTC), for the applied check of `status`."""
    keys = zones.FLOOR_KEYS if kind == "hr" else (*POWER_FLOOR_KEYS, "functionalThresholdPower")
    data["pushed"][kind] = {"at": at.strftime(STAMP_FORMAT), "floors": {k: floors[k] for k in keys}}


def _source(row: dict[str, Any]) -> tuple[str, Any]:
    return (str(row.get("manufacturer") or "unknown").lower(), row.get("deviceId"))


def rides_since_push(data: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Per pushed kind, the newest ride of each source (manufacturer and device) that started after the push and
    carries that measure; at most APPLIED_SOURCES per kind, newest first."""
    out: dict[str, list[dict[str, Any]]] = {}
    for kind, stamp in data["pushed"].items():
        need = "averageHR" if kind == "hr" else "avgPower"
        newest: dict[tuple[str, Any], dict[str, Any]] = {}
        for r in rows:
            start = str(r.get("startTimeGMT") or "")
            t = r.get("activityType")
            if family(t.get("typeKey") if isinstance(t, dict) else t) != "cycling" or r.get(need) is None or start <= stamp["at"]:
                continue
            if start > str(newest.get(_source(r), {}).get("startTimeGMT") or ""):
                newest[_source(r)] = r
        out[kind] = sorted(newest.values(), key=lambda r: str(r["startTimeGMT"]), reverse=True)[:APPLIED_SOURCES]
    return out


def applied(data: dict[str, Any], rides: dict[str, list[dict[str, Any]]],
            zone_times: dict[tuple[str, Any], Any]) -> dict[str, Any] | None:
    """Whether the pushed floors reached the rides: per kind {"pushed_at", "rides": [{"activity", "date", "source",
    "device_id", "virtual", "applied"}]}, `applied` true when the ride's zone boundaries equal the pushed floors,
    false when they differ, null when its zone times could not be read. None when pace never pushed; a kind
    never pushed is null; `rides` is empty while no ride was recorded since the push.

    `zone_times` maps (kind, activity id) to Garmin's time-in-zone rows (`zoneNumber`, `zoneLowBoundary`)."""
    if not data["pushed"]:
        return None
    out: dict[str, Any] = {}
    for kind in PUSH_KINDS:
        stamp = data["pushed"].get(kind)
        if stamp is None:
            out[kind] = None
            continue
        keys = zones.FLOOR_KEYS if kind == "hr" else POWER_FLOOR_KEYS
        want = [stamp["floors"].get(k) for k in keys]
        checked = []
        for r in rides.get(kind, []):
            rows = zone_times.get((kind, r.get("activityId")))
            verdict = None
            if isinstance(rows, list) and rows:
                bounds = {z.get("zoneNumber"): z.get("zoneLowBoundary") for z in rows if isinstance(z, dict)}
                got = [bounds.get(i) for i in range(1, len(keys) + 1)]
                verdict = [R(g) if isinstance(g, (int, float)) else None for g in got] == want
            source, device = _source(r)
            t = r.get("activityType")
            checked.append({"activity": r.get("activityId"), "date": str(r.get("startTimeLocal") or "")[:10], "source": source,
                            "device_id": device, "virtual": (t.get("typeKey") if isinstance(t, dict) else t) == "virtual_ride",
                            "applied": verdict})
        out[kind] = {"pushed_at": stamp["at"], "rides": checked}
    return out
