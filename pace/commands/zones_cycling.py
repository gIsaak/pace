"""`zones --sport cycling`: the cycling side of show, estimate, add, accept and remove.

The typer commands live in pace/commands/zones.py and hand over here when the sport is cycling. The estimate
orchestrator follows docs/superpowers/specs/2026-12-13-cycling-zones-methods.md section 12 and reuses the
running orchestrator's `Fetcher` (cache first, `--max-calls` as a hard cap, `Deferred` at the cap).
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pace import cycling as cy
from pace import cyclingzones as cz
from pace import thresholds, zones
from pace.cache import Cache, CacheTracker
from pace.commands import zones as zcmd
from pace.commands._helpers import cached_call
from pace.envelope import PaceError, Result, log
from pace.ratelimit import limiter
from pace.sports import family
from pace.writes import WriteSpec, run_write

GARMIN_POWER_PATH = "/biometric-service/powerZones/sports/all"
#: Cache key of the power-zones read, dropped by `zones push --sport cycling`.
GARMIN_POWER_KEY = f"connectapi:{GARMIN_POWER_PATH}"
GARMIN_POWER_PUT_PATH = "/biometric-service/powerZones/all"       # the GET path refuses PUT (405; plan Task 0, step 8)
FTP_KEY = "get_cycling_ftp"                                       # cache key of `pace training cycling-ftp`
ZONE_TIME_METHODS = {"hr": "get_activity_hr_in_timezones", "power": "get_activity_power_in_timezones"}
ZONE_TIME_TTL = 86400                                             # as `pace activity hr-zones`, whose cache rows these share
DRIFT_WEEKS = 12
DRIFT_MAX_PICKS = 8       # C5 candidates examined, longest first (pace heuristic: bounds the calls)
C2_EXTRA_PICKS = 6        # further rides read for C2 when it has too few segments
C2_EXTRA_MIN_S = 2700


class _Reads:
    """Per-estimate read state: the rides fetched in detail, deferred reads and skip reasons."""

    def __init__(self, fetcher: zcmd.Fetcher) -> None:
        self.f = fetcher
        self.by_id: dict[int, dict] = {}
        self.rides: dict[int, dict[str, Any]] = {}   # id -> {"id", "date", "start", "env", "hr_source", "table", "groups"}
        self.deferred: list[dict] = []
        self.skipped: list[dict] = []

    async def read(self, entry: dict, factory: Callable[[], Awaitable[Any]]) -> Any:
        """One read; None when deferred (the cap, or a rate-limit/network error that stops further calls) or when
        a picked ride is not found. auth_required and every other error propagate."""
        try:
            return await factory()
        except zcmd.Deferred:
            self._defer(entry)
        except PaceError as err:
            if err.code in zcmd.STOP_CODES:
                self.f.max_calls = self.f.calls
                self._defer({**entry, "error": err.code})
            elif err.code == "not_found" and entry["kind"] == "ride":
                self.skipped.append({"id": entry["id"], "group": entry["group"], "reason": f"not found on Garmin: {err.message}"})
            else:
                raise
        return None

    def _defer(self, entry: dict) -> None:
        if not any(d["kind"] == entry["kind"] and d.get("id") == entry.get("id") for d in self.deferred):
            self.deferred.append(entry)

    async def ride(self, rid: int, group: str, *, need_hr: bool) -> dict | None:
        """The ride's samples (one details call), plus its HR source (one get_activity call) when the group
        needs HR. None when a read was deferred or the ride was not found."""
        entry = {"kind": "ride", "id": rid, "group": group}
        row = self.by_id[rid]
        ride: dict[str, Any] | None = self.rides.get(rid)
        if ride is None:
            det = await self.read(entry, lambda: self.f.details(rid, maxchart=zcmd._maxchart(row)))
            if det is None:
                return None
            ride = self.rides[rid] = {"id": rid, "date": zcmd._row_day(row), "start": zcmd._start_key(row),
                                      "env": cy.env_of(row), "hr_source": None, "table": cy.samples(det), "groups": []}
        if group not in ride["groups"]:
            ride["groups"].append(group)
        if need_hr and ride["hr_source"] is None:
            act = await self.read(entry, lambda: self.f.activity(rid))
            if act is None:
                return None
            ride["hr_source"] = cy.hr_source(act, row)
        return ride


async def _c1(reads: _Reads, rows: list[dict], efforts: list[dict]) -> tuple[dict, dict[int, float | None]]:
    """Section 3: examine rides in the order of `next_ride` until none can beat a best effort."""
    declared = {e["activity"] for e in efforts}
    pool = [r for r in rows if r["activityId"] not in declared]
    best: dict[int, float | None] = dict.fromkeys(cy.EFFORT_S)
    examined: set[int] = set()
    used = []
    while (row := cy.next_ride(pool, best, examined)) is not None:
        examined.add(row["activityId"])
        ride = await reads.ride(row["activityId"], "effort", need_hr=False)
        if ride is None:
            continue
        used.append(ride)
        for T, e in cy.ride_efforts(ride).items():
            if best[T] is None or e["power_w"] > best[T]:
                best[T] = e["power_w"]
    return cy.critical_power(used, efforts=efforts), best


def _day(row: dict) -> date:
    """The start day of a list row already checked to have one."""
    day = zcmd._row_day(row)
    assert day is not None
    return day


def _in(rows: list[dict], start: date, end: date) -> list[dict]:
    return [r for r in rows if start <= _day(r) <= end]


def _line(c2: dict) -> dict | None:
    if c2.get("status") != "ok":
        return None
    return {k: (round(c2[k], 4) if isinstance(c2[k], float) else c2[k])
            for k in ("a", "b", "see", "n", "n_rides", "p_min", "p_max", "indoor_offset_bpm")}


def _value(res: dict) -> dict | None:
    if res.get("status") != "ok" or (res.get("hr") is None and res.get("power_w") is None):
        return None
    return {"hr": res.get("hr"), "power_w": res.get("power_w")}


def _record(today: date, lt1: dict, lt2: dict, methods: dict, *, data: dict, reads: _Reads, extras: dict) -> dict | None:
    """The full record `--save` stores (source "estimate"), or None without any threshold value."""
    v1, v2 = _value(lt1), _value(lt2)
    if v1 is None and v2 is None:
        return None
    c1 = methods["C1"]
    confs = [c for v, c in ((v1, lt1.get("confidence")), (v2, lt2.get("confidence"))) if v is not None and c]
    notes = [*lt1.get("notes", []), *lt2.get("notes", []), *lt2.get("reasons", []), *(c1.get("flags") or [])]
    return {
        "date": today.isoformat(), "source": "estimate",
        "method": f"lt1 {lt1.get('method') or '-'}, lt2 {lt2.get('method') or '-'}" if v2 is not None
                  else f"lt1 {lt1.get('method') or '-'}, lt2 -",
        "lt1": v1, "lt2": v2, "max_hr": (data.get("hr_max") or {}).get("bpm"), "rest_hr": None,
        "cp_w": c1.get("cp_w"), "w_prime_j": c1.get("w_prime_j"), "activities": sorted(reads.rides),
        "confidence": min(confs, key=["low", "medium", "high"].index) if confs else None,
        "notes": "; ".join(dict.fromkeys(notes)) or None,
        "details": {"c1": {"windows": c1.get("windows"), "declared": c1.get("declared"),
                           "lower_bound": c1.get("lower_bound"), "flags": c1.get("flags") or []},
                    "c2": _line(methods["C2"]),
                    "c5": {"hr": methods["C5"].get("hr"), "power_w": methods["C5"].get("power_w"),
                           "status": methods["C5"]["status"], "n": methods["C5"].get("n")},
                    "lt1": {"method": lt1.get("method"), "proxy": lt1.get("proxy"), "confidence": lt1.get("confidence")},
                    **extras},
    }


async def run_estimate(fetcher: zcmd.Fetcher, data: dict, *, today: date, weeks: int = 8, max_calls: int = 40,
                       include_wrist: bool = False) -> dict:
    """One cycling history estimate (methods doc sections 3-6 and 12). Updates `data` in place: hr_max and the
    estimates log (always; partial when reads were deferred).

    Order of reads: the list rows, C1's rides, C5's candidates longest first, then HR sources and further rides
    for C2. C1 is retried on a window of 2 x `weeks` when it fails on the first.
    """
    start_calls = fetcher.calls
    fetcher.max_calls = start_calls + max_calls
    reads = _Reads(fetcher)
    since, ext, drift_from = (today - timedelta(weeks=weeks), today - timedelta(weeks=2 * weeks),
                              today - timedelta(weeks=DRIFT_WEEKS))
    rows = await reads.read({"kind": "list"}, lambda: fetcher.list_rows(min(ext, drift_from), today)) or []
    rows = [r for r in rows if r.get("activityId") is not None and zcmd._row_day(r) is not None]
    reads.by_id = {r["activityId"]: r for r in rows}
    power = [r for r in rows if cy.is_power_ride(r)]

    def stored(start: date) -> list[dict]:
        return [e for e in data.get("efforts") or [] if zcmd._on_or_after(e.get("date"), start)]

    c1, best = await _c1(reads, _in(power, since, today), stored(since))
    extended = c1.get("status") != "ok"
    if extended:
        c1, best = await _c1(reads, _in(power, ext, today), stored(ext))

    picks = sorted((r for r in _in(rows, drift_from, today) if cy.drift_candidate(r, rows)),
                   key=lambda r: (-(r.get("duration") or 0), r["activityId"]))[:DRIFT_MAX_PICKS]
    evidence, rejected = [], []
    for row in picks:
        ride = await reads.ride(row["activityId"], "drift", need_hr=True)
        if ride is None:
            continue
        seg = cy.drift_segment(ride, include_wrist=include_wrist)
        (rejected if "rejected" in seg else evidence).append(seg)

    for ride in list(reads.rides.values()):          # HR sources of the rides C1 read, for C2
        await reads.ride(ride["id"], "steady", need_hr=True)
    usable = lambda: [r for r in reads.rides.values() if r["hr_source"] is not None]  # noqa: E731
    c2 = cy.hr_power(usable(), include_wrist=include_wrist)
    if c2.get("status") != "ok":
        extra = sorted((r for r in _in(power, ext if extended else since, today)
                        if r["activityId"] not in reads.rides and r.get("averageHR") is not None
                        and (r.get("duration") or 0) >= C2_EXTRA_MIN_S),
                       key=lambda r: zcmd._start_key(r), reverse=True)[:C2_EXTRA_PICKS]
        for row in extra:
            await reads.ride(row["activityId"], "steady", need_hr=True)
        c2 = cy.hr_power(usable(), include_wrist=include_wrist)

    for ride in sorted(reads.rides.values(), key=lambda r: r["start"]):
        if ride["hr_source"] in ("strap", "unknown"):
            bpm = thresholds.max_hr(ride["table"])
            if bpm is not None:
                cz.update_hr_max(data, bpm, activity=ride["id"], day=ride["date"])

    c5 = cy.lt1_bounds(evidence, c2)
    c5["rejected"] = rejected
    c3 = cy.lt1_proxy(c1, c2)
    lt2, lt1 = cy.lt2(c1, c2), cy.lt1(c5, c3)
    if include_wrist and any(r["hr_source"] == "wrist" for r in reads.rides.values()) and lt2.get("hr") is not None:
        lt2["confidence"] = "low"
        lt2["notes"].append("wrist HR rides in C2: confidence low")
    if extended and c1.get("status") != "ok":
        c1["suggest"] = {"test": "CF2"}
    if lt1.get("proxy") or lt1.get("status") != "ok":
        lt1["suggest"] = {"test": "CF1", **({"power_w": lt1["power_w"]} if lt1.get("power_w") else {})}
    methods = {"C1": c1, "C2": c2, "C3": c3, "C5": c5}
    partial = bool(reads.deferred)
    summary = {"date": today.isoformat(), "lt1_hr": lt1.get("hr"), "lt2_hr": lt2.get("hr"),
               "lt1_power": lt1.get("power_w"), "lt2_power": lt2.get("power_w"),
               "p_420": best.get(420), "p_720": best.get(720),
               "methods": {"lt1": lt1.get("method"), "lt2": lt2.get("method") if lt2.get("status") == "ok" else None},
               "confidence": {"lt1": lt1.get("confidence"), "lt2": lt2.get("confidence")}, "partial": partial,
               "c2": _line(c2)}
    cz.log_estimate(data, summary)
    calls = fetcher.calls - start_calls
    extras = {"weeks": weeks, "extended": extended, "partial": partial}
    used = [{"id": r["id"], "date": r["date"].isoformat() if r["date"] else None, "env": r["env"],
             "hr_source": r["hr_source"], "groups": r["groups"]}
            for r in sorted(reads.rides.values(), key=lambda r: r["start"])]
    return {
        "sport": "cycling", "lt1": lt1, "lt2": lt2, "methods": methods, "rides_used": used,
        "rides_skipped": reads.skipped, "deferred": reads.deferred, "calls": calls,
        "estimated_seconds": zcmd.estimated_seconds(calls, min_interval=limiter.min_interval,
                                                    per_minute=limiter.per_minute, per_hour=limiter.per_hour),
        "hr_max": data.get("hr_max"), "weeks": weeks, "extended": extended, "summary": summary,
        "record": _record(today, lt1, lt2, methods, data=data, reads=reads, extras=extras),
    }


# --- command bodies ---

def current_view(data: dict) -> dict:
    cur = cz.current(data)
    return {t: cz.provenance(cur[t]) for t in cz.THRESHOLDS}


def _rides_since(data: dict, rows: list[dict]) -> list[dict]:
    """`due` input: the rides after the last complete estimate plus the last ride before it."""
    def kind(r: dict) -> Any:
        t = r.get("activityType")
        return t.get("typeKey") if isinstance(t, dict) else t

    rides = [r for r in rows if family(kind(r)) == "cycling" and zcmd._row_day(r) is not None]
    last = zones.last_complete_estimate_day(data)
    if last is None:
        return rides
    after = [r for r in rides if _day(r) > last]
    before = [r for r in rides if _day(r) <= last]
    return ([max(before, key=lambda r: (_day(r), zcmd._start_key(r)))] if before else []) + after


async def garmin_power(cache: Cache, tracker: CacheTracker, refresh: bool) -> list[dict] | None:
    """Garmin's power zones per sport; any failure but auth leaves them unknown."""
    try:
        payload = await cached_call("connectapi", GARMIN_POWER_PATH, cache=cache, ttl=zcmd.GARMIN_ZONES_TTL,
                                    tracker=tracker, refresh=refresh)
    except PaceError as err:
        if err.code == "auth_required":
            raise
        return None
    return [e for e in payload if isinstance(e, dict)] if isinstance(payload, list) else None


async def show(no_cache: bool) -> Result:
    today = date.today()
    data = cz.load()
    last = zones.last_complete_estimate_day(data)
    start = (last - timedelta(days=zcmd.DUE_LOOKBACK_DAYS) if last
             else today - timedelta(days=zcmd.NO_ESTIMATE_LOOKBACK_DAYS))
    cache, tracker = Cache(), CacheTracker()
    try:
        fetcher = zcmd.GarminFetcher(cache, today=today, refresh=no_cache, tracker=tracker)
        rows, due_error = [], None
        try:
            rows = await fetcher.list_rows(start, today)
        except PaceError as err:
            if err.code == "auth_required":
                raise
            due_error = f"activity list unreadable ({err.code}): {err.message}"
        hr = await zcmd._garmin_zones(cache, tracker, no_cache)
        power = await garmin_power(cache, tracker, no_cache)
        since_push = cz.rides_since_push(data, rows)
        zone_times = {}
        for kind, rides in since_push.items():
            for r in rides:
                try:
                    zone_times[(kind, r.get("activityId"))] = await cached_call(
                        ZONE_TIME_METHODS[kind], r.get("activityId"), cache=cache, ttl=ZONE_TIME_TTL, tracker=tracker,
                        refresh=no_cache)
                except PaceError as err:
                    if err.code == "auth_required":
                        raise
    finally:
        cache.close()
    out = cz.status(data, today=today, garmin_zones=hr, garmin_power=power, rides_since=_rides_since(data, rows))
    out["applied"] = cz.applied(data, since_push, zone_times)
    if due_error:
        out["due"], out["due_error"] = None, due_error
    return Result(out, tracker.report())


async def estimate(*, weeks: int, max_calls: int, include_wrist: bool, save: bool, no_cache: bool) -> Result:
    today = date.today()
    snap = cz.load()
    logged_before = len(snap["estimates"])
    cache, tracker = Cache(), CacheTracker()
    try:
        fetcher = zcmd.GarminFetcher(cache, today=today, refresh=no_cache, tracker=tracker)
        result = await run_estimate(fetcher, snap, today=today, weeks=weeks, max_calls=max_calls,
                                    include_wrist=include_wrist)
    finally:
        cache.close()
    saved, refused = None, None
    with cz.transaction() as data:   # short lock: the reads above can take minutes
        data["estimates"].extend(snap["estimates"][logged_before:])
        top = snap.get("hr_max")
        if top:
            cz.update_hr_max(data, top["bpm"], activity=top.get("activity"), day=date.fromisoformat(top["date"]))
        if save and result["record"] is not None:
            try:
                saved = cz.add_record(data, result["record"], today=today)
            except PaceError as err:
                refused = err.message
    if saved is not None:
        result["record"] = saved
    return Result({**result, "saved": saved,
                   "save_refused": f"{refused}; the estimate was logged, no record saved" if refused else None},
                  tracker.report())


def threshold(hr: int | None, power: float | None) -> dict | None:
    return {"hr": hr, "power_w": power} if hr is not None or power is not None else None


async def add(record: dict) -> Result:
    with cz.transaction() as data:
        stored = cz.add_record(data, record, today=date.today())
        return Result({"record": stored, "current": current_view(data)})


async def accept(record_id: int, only: str | None) -> Result:
    with cz.transaction() as data:
        cz.accept(data, record_id, only=only)
        return Result({"current": current_view(data)})


async def remove(record_id: int, force: bool) -> Result:
    with cz.transaction() as data:
        removed = cz.remove(data, record_id, force=force)
        return Result({"removed": removed, "current": current_view(data)})


# --- field tests ---

def _stored_line(data: dict) -> dict | None:
    """The newest C2 line pace knows: the current LT1 record's, the current LT2 record's, else the last estimate's."""
    cur = cz.current(data)
    for rec in (cur["lt1"], cur["lt2"]):
        line = ((rec or {}).get("details") or {}).get("c2")
        if line:
            return line
    return next((e["c2"] for e in reversed(data["estimates"]) if e.get("c2")), None)


def _field_record(test: str, a: dict, *, activity_id: int, day: date, env: str, wrist: bool,
                  line: dict | None) -> tuple[dict | None, str | None]:
    """(record --save would store, why --save refuses): methods doc sections 7 and 8."""
    tag = {"drift": "CF1", "cp": "CF2", "race": "CR"}[test]
    if a["status"] != "ok" or not a.get("saveable"):
        why = "; ".join(a.get("reasons") or []) or "no reason given"
        if test == "drift" and a["status"] == "ok":
            why = ("at LT1 but with uneven power; repeat at a steadier power" if a["verdict"] == "at LT1"
                   else f"{a['verdict']} (drift {a['drift_pct']}%); next test at {a['retest_power_w']} W")
        return None, f"{tag} not saved, {'status ' + a['status'] + ': ' if a['status'] != 'ok' else ''}{why}"
    notes = list(a.get("reasons") or [])
    conf = a.get("confidence")
    base: dict[str, Any] = {"date": day.isoformat(), "source": "field_test", "activities": [activity_id],
                            "lt1": None, "lt2": None}
    details: dict[str, Any] = {"test": tag, "env": env, "bounds": a.get("bounds")}
    if test == "drift":
        if wrist:
            conf = "low"
            notes.append("wrist HR: confidence low")
        base.update(method="CF1", lt1=a["lt1"])
        details.update(drift_pct=a["drift_pct"], power_cv=a["power_cv"], temperature=a["temperature"])
    elif test == "cp":
        hr = cy.hr_at_cp(line, a["cp_w"])
        if hr is None:
            notes.append(f"no HR-power line reaches {cy.C2_REACH} x CP: LT2 HR unknown")
        base.update(method="CF2", lt2={"hr": hr, "power_w": a["power_w"]}, cp_w=a["cp_w"], w_prime_j=a["w_prime_j"])
        details.update(efforts=a["efforts"], c2=line)
    else:
        if wrist:
            notes.append("wrist HR")
        base.update(method="tt", lt2=a["lt2"])
        details.update(duration_s=a["duration_s"], power_w=a["power_w"], ftp_20min_rule_w=a.get("ftp_20min_rule_w"))
    return {**base, "confidence": conf, "notes": "; ".join(notes) or None, "details": details}, None


async def analyze(activity_id: int, *, test: str, laps_opt: str | None, save: bool, no_cache: bool) -> Result:
    if test not in cy.ANALYZE_TESTS:
        raise PaceError("bad_args", f"--test must be one of {', '.join(cy.ANALYZE_TESTS)} for cycling, got {test!r}")
    if laps_opt is not None and test != "race":
        raise PaceError("bad_args", "--laps applies to --test race only")
    lap_range = zcmd._lap_range(laps_opt)
    today = date.today()
    snap = cz.load()
    cache, tracker = Cache(), CacheTracker()
    try:
        fetcher = zcmd.GarminFetcher(cache, today=today, refresh=no_cache, tracker=tracker)
        act = await fetcher.activity(activity_id)
        day = zcmd._run_day(act) or today
        fetcher.learn_day(activity_id, day)
        elapsed = (act.get("summaryDTO") or {}).get("elapsedDuration")
        table = cy.samples(await fetcher.details(activity_id, maxchart=zcmd._maxchart({"elapsedDuration": elapsed})))
        laps = (await fetcher.splits(activity_id) or {}).get("lapDTOs") or []
        calls = fetcher.calls
    finally:
        cache.close()
    row = {"activityType": (act.get("activityTypeDTO") or {}).get("typeKey")}
    env, source = cy.env_of(row), cy.hr_source(act, row)
    if not any(r.get("power") is not None for r in table):
        raise PaceError("bad_args", f"activity {activity_id} has no power samples",
                        hint="Cycling field tests need a power meter or a smart trainer.")
    if test == "drift":
        analysis = cy.drift_test(table, laps=laps)
    elif test == "cp":
        analysis = cy.cp_test(table, laps=laps)
    else:
        analysis = cy.race_effort(table, laps=laps, lap_range=lap_range)
    candidate, refusal = _field_record(test, analysis, activity_id=activity_id, day=day, env=env,
                                       wrist=source == "wrist", line=_stored_line(snap))
    top = thresholds.max_hr(table) if source != "wrist" else None
    # A CP test whose three efforts gave no valid fit stores none of them: a full set carries later estimates alone.
    keep_cp = test == "cp" and (analysis["status"] == "ok" or len(analysis["efforts"]) < cy.DECLARED_MIN)
    points = (analysis["efforts"] if keep_cp
              else [analysis] if test == "race" and analysis.get("effort_point") else [])
    saved, efforts_saved = None, []
    with cz.transaction() as data:
        if top is not None:
            cz.update_hr_max(data, top, activity=activity_id, day=day)
        if save and candidate is not None:
            try:
                saved = cz.add_record(data, candidate, today=today)
            except PaceError as err:
                refusal = f"not saved: {err.message}"
        if save:
            efforts_saved = [cz.add_effort(data, {"activity": activity_id, "date": day.isoformat(),
                                                  "duration_s": e["duration_s"], "power_w": e["power_w"]}) for e in points]
        hr_max = data["hr_max"]
    refused = None
    if save and saved is None:
        kept = "hr_max and the efforts as critical-power points" if efforts_saved else "hr_max"
        refused = f"{refusal or 'not saved'}; nothing was stored except {kept}"
    return Result({**analysis, "sport": "cycling", "test": test, "activity_id": activity_id, "date": day.isoformat(),
                   "env": env, "hr_source": source, "calls": calls, "hr_max": hr_max, "record": saved or candidate,
                   "saved": saved, "save_refused": refused, "efforts_saved": efforts_saved}, tracker.report())


async def test_workout(kind: str) -> Result:
    if kind not in cy.TESTS:
        raise PaceError("bad_args", f"unknown test kind {kind!r} for cycling; one of {', '.join(cy.TESTS)}")
    data = cz.load()
    power = ((cz.current(data)["lt1"] or {}).get("lt1") or {}).get("power_w")
    est = next((e["lt1_power"] for e in reversed(data["estimates"]) if e.get("lt1_power") is not None), None)
    return Result({"workout": cy.test_workout(kind, lt1_power=power if power is not None else est,
                                              from_record=power is not None)})


# --- Garmin write ---

def _push_sets(only: str | None) -> tuple[dict[str, dict], dict[str, str], int | None]:
    """What can be pushed: {"hr": HR floors, "power": power floors}, why a set is left out, and the cycling max HR."""
    if only is not None and only not in cz.PUSH_KINDS:
        raise zcmd._bad(f"--only must be one of {', '.join(cz.PUSH_KINDS)}, got {only!r}")
    data = cz.load()
    cur = cz.current(data)
    hr_max = (data.get("hr_max") or {}).get("bpm")
    derived = cz.derive(cur["lt1"], cur["lt2"], hr_max=hr_max)
    sets: dict[str, dict] = {}
    skipped: dict[str, str] = {}
    for kind, floors, errors, need in (
            ("hr", derived["floors"], derived["floor_errors"], "a current LT1 and a current LT2 record, both with HR"),
            ("power", derived["power_floors"], derived["power_floor_errors"], "a current LT2 record with power")):
        if only not in (None, kind):
            continue
        if floors is None:
            skipped[kind] = f"needs {need}"
        elif errors:
            skipped[kind] = "the derived zones are invalid: " + "; ".join(errors)
        else:
            sets[kind] = floors
    if not sets:
        raise zcmd._bad("no cycling zones to push: " + "; ".join(f"{k} {v}" for k, v in skipped.items()),
                        hint="See `pace zones show --sport cycling`; make records current with `pace zones accept ID --sport cycling`.")
    return sets, skipped, hr_max


async def push(dry_run: bool, only: str | None) -> Result:
    """Write the cycling zones to Garmin: the five HR floors into the CYCLING HR entry, then CP as FTP with the
    seven power floors. Each body is built on a live read; a set pace cannot derive is reported in `skipped`."""
    sets, skipped, hr_max = _push_sets(only)
    plans: dict[str, dict] = {}
    if "hr" in sets:
        live = await cached_call("connectapi", zcmd.GARMIN_ZONES_PATH, cache=None, ttl=0)
        plans["hr"] = cz.push_body(live, sets["hr"], hr_max=hr_max)
    if "power" in sets:
        live = await cached_call("connectapi", GARMIN_POWER_PATH, cache=None, ttl=0)
        plans["power"] = cz.power_push_body(live, sets["power"])
    if dry_run:
        return Result({"dry_run": True, "payload": plans, "skipped": skipped})
    specs = {"hr": (zcmd.GARMIN_ZONES_PATH, (zcmd.GARMIN_ZONES_KEY,)),
             "power": (GARMIN_POWER_PUT_PATH, (GARMIN_POWER_KEY, FTP_KEY))}
    echo: dict[str, Any] = {}
    for kind, plan in plans.items():
        path, drop = specs[kind]
        spec = WriteSpec(resource=f"cycling_{kind}_zones", action="update", method="connectapi", args=(path,),
                         kwargs={"method": "PUT", "json": plan["body"]}, invalidate=drop)
        try:
            await run_write(spec, dry_run=False)
        except PaceError as err:
            if not echo:
                raise
            raise PaceError(err.code, f"{err.message} (the {', '.join(echo)} zones were written before this failed)",
                            err.http, err.hint) from None
        keys = zones.FLOOR_KEYS if kind == "hr" else (*cz.POWER_FLOOR_KEYS, "functionalThresholdPower")
        echo[kind] = {"floors": {k: sets[kind][k] for k in keys}}
        if kind == "hr":
            echo[kind].update(created=plan["created"], max_hr=plan["after"].get("maxHeartRateUsed"))
        try:
            with cz.transaction() as data:
                cz.stamp_push(data, kind, sets[kind], at=datetime.now(UTC))
        except PaceError as err:        # the write landed on Garmin: a local failure must not report it as failed
            log(f"push record not saved: {err.message}")
            echo[kind]["applied_check"] = f"unavailable: {err.message}"
    return Result({"action": "update", "resource": "cycling_zones", "id": None, "echo": {**echo, "skipped": skipped}})

