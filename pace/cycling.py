"""Cycling threshold methods: pure functions over ride samples and list rows.

Methods and numbers: docs/superpowers/specs/2026-12-13-cycling-zones-methods.md ("methods doc" below; section
numbers are its own). No Garmin calls and no files: the command layer fetches, this module computes.
A ride is {"id", "date", "env", "hr_source", "table"}; `table` comes from `samples`.
"""

import math
from datetime import datetime
from typing import Any

from pace.rules import HARD_EFFORT_TE, HR_MAX, HR_MIN, STOP_GAP_S, WARMUP_S
from pace.sports import family
from pace.thresholds import _ols
from pace.zones import R

# --- section 1 ---
MAX_POWER_W = 2500                 # samples above are spikes and are dropped (pace heuristic)
VIRTUAL_TYPES = ("virtual_ride", "indoor_cycling")
WRIST_REASON = "wrist HR (use --include-wrist)"

# --- section 3: C1 ---
EFFORT_S = (180, 420, 720)
BOUND_KEYS = {180: "maxAvgPower_120", 420: "maxAvgPower_300", 720: "maxAvgPower_600"}
BOUND_SLACK = 1.02                 # Garmin's curve can read about 1 % under the samples (seen live): examine a ride within 2 %
DECLARED_S = (120, 900)            # a stored effort in this range is a point of the fit
DECLARED_SHORT_S, DECLARED_LONG_S, DECLARED_MIN = 300, 600, 3
W_PRIME_RANGE_J = (3000, 50000)
MIXED_FLAG = "mixed_power_sources"

# --- section 4: C2 ---
C2_SEGMENT_S, C2_SUB_S, C2_HR_TAIL_S, C2_END_S = 360, 60, 240, 3600
C2_STEADY, C2_MAX_ZERO = 0.10, 0.05
C2_MIN_SEGMENTS, C2_MIN_RIDES, C2_MIN_SPAN_W = 8, 3, 50
C2_HR_COVERAGE = 0.9
C2_REACH = 0.90                    # LT2 HR is read only when the top segment power is at least this x CP
C2_RANGE_SLACK = 0.10              # the line is never read below 0.9 x its lowest segment power

# --- section 5: C5 ---
C5_START_S, C5_STEP_S, C5_SUB_S = 900, 60, 300
C5_MIN_S, C5_MAX_S = 2700, 5400
C5_RIDE_S = (3600, 18000)
C5_POWER_TOL, C5_MAX_ZERO = 0.10, 0.10
C5_FINE_TOL = 0.15                 # each 60 s sub-window: catches intervals that 300 s means average out
C5_SPLIT, C5_MAX_TEMP_C = 5.0, 24.0
C5_PREVIOUS_HARD_H, C5_HARD_TSS = 24, 150
HR_GAPS = (8, 15)                  # bpm: gap limits for medium and low confidence (running doc, section 7)
POWER_GAPS = (25, 45)              # W: the same limits on the power bounds (pace heuristic)

# --- section 5a: C3 ---
LT1_FRACTION = 0.70

# --- section 11: three-zone time ---
BAND_KEYS = ("below_lt1", "lt1_cp", "above_cp")


# --- samples and blocks (section 1) ---

def env_of(row: dict) -> str:
    """`indoor` for a virtual ride, else `outdoor`."""
    t = row.get("activityType")
    key = t.get("typeKey") if isinstance(t, dict) else t
    return "indoor" if key in VIRTUAL_TYPES else "outdoor"


def is_power_ride(row: dict) -> bool:
    t = row.get("activityType")
    key = t.get("typeKey") if isinstance(t, dict) else t
    return family(key) == "cycling" and row.get("avgPower") is not None


def hr_source(activity: dict, row: dict) -> str:
    """`strap` when get_activity lists a heart-rate sensor, `unknown` on a virtual ride (its file names no
    sensors), else `wrist`."""
    sensors = ((activity or {}).get("metadataDTO") or {}).get("sensors") or []
    for s in sensors:
        if isinstance(s, dict) and "HEART_RATE" in (s.get("bleDeviceType"), s.get("antplusDeviceType")):
            return "strap"
    return "unknown" if env_of(row) == "indoor" else "wrist"


def samples(details: dict) -> list[dict]:
    """Rows {t, hr, power, cadence, temp} from get_activity_details, t in seconds since the first sample."""
    index = {d.get("key"): d.get("metricsIndex") for d in (details or {}).get("metricDescriptors", [])
             if isinstance(d.get("metricsIndex"), int)}
    if "directTimestamp" not in index:
        return []

    def pick(m: list, key: str) -> Any:
        i = index.get(key)
        v = m[i] if i is not None and i < len(m) else None
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    raw = sorted(((pick(r.get("metrics") or [], "directTimestamp"), r.get("metrics") or [])
                  for r in details.get("activityDetailMetrics", [])
                  if pick(r.get("metrics") or [], "directTimestamp") is not None), key=lambda x: x[0])
    out = []
    t0 = raw[0][0] if raw else 0
    for ts, m in raw:
        t = (ts - t0) / 1000
        power = pick(m, "directPower")
        hr = pick(m, "directHeartRate")
        out.append({"t": int(t) if t == int(t) else t,
                    "hr": hr if hr is not None and HR_MIN <= hr <= HR_MAX else None,
                    "power": power if power is not None and 0 <= power <= MAX_POWER_W else None,
                    "cadence": pick(m, "directBikeCadence"), "temp": pick(m, "directAirTemperature")})
    return out


def _prefix(xs: list, f) -> list[float]:
    out = [0.0]
    for x in xs:
        out.append(out[-1] + f(x))
    return out


class _Block:
    """A pause-free stretch on a 1 s grid, with prefix sums for O(1) window means. Index i is second t0 + i."""

    def __init__(self, t0: int, power: list, hr: list, temp: list):
        self.t0, self.n = t0, len(power)
        self.watts = power
        self.p_sum = _prefix(power, lambda x: x or 0.0)
        self.p_bad = _prefix(power, lambda x: x is None)
        self.p_zero = _prefix(power, lambda x: x == 0)
        self.hr_sum = _prefix(hr, lambda x: x or 0.0)
        self.hr_bad = _prefix(hr, lambda x: x is None)
        self.t_sum = _prefix(temp, lambda x: x or 0.0)
        self.t_bad = _prefix(temp, lambda x: x is None)

    def complete(self, i: int, j: int) -> bool:
        """Every second of i..j-1 has power."""
        return self.p_bad[j] == self.p_bad[i]

    def power(self, i: int, j: int) -> float:
        return (self.p_sum[j] - self.p_sum[i]) / (j - i)

    def zero_share(self, i: int, j: int) -> float:
        return (self.p_zero[j] - self.p_zero[i]) / (j - i)

    def hr(self, i: int, j: int) -> tuple[float | None, float]:
        """Mean HR over i..j-1 and the share of seconds that have one."""
        n = (j - i) - (self.hr_bad[j] - self.hr_bad[i])
        return ((self.hr_sum[j] - self.hr_sum[i]) / n if n else None), n / (j - i)

    def temp(self, i: int, j: int) -> float | None:
        n = (j - i) - (self.t_bad[j] - self.t_bad[i])
        return (self.t_sum[j] - self.t_sum[i]) / n if n else None


def _lerp(a: float | None, b: float | None, f: float) -> float | None:
    return None if a is None or b is None else a + (b - a) * f


def blocks(table: list[dict]) -> list[_Block]:
    """Samples split at pauses (gaps above 5 s) and resampled to a 1 s grid, interpolating inside shorter gaps."""
    groups: list[list[dict]] = []
    for r in sorted(table, key=lambda r: r["t"]):
        if groups and r["t"] - groups[-1][-1]["t"] <= STOP_GAP_S:
            groups[-1].append(r)
        else:
            groups.append([r])
    out = []
    for g in groups:
        first, last = math.ceil(g[0]["t"]), math.floor(g[-1]["t"])
        if last <= first:
            continue
        power, hr, temp = [], [], []
        k = 0
        for t in range(first, last + 1):
            while k + 1 < len(g) - 1 and g[k + 1]["t"] <= t:
                k += 1
            a, b = g[k], g[min(k + 1, len(g) - 1)]
            span = b["t"] - a["t"]
            f = 0.0 if span <= 0 or t <= a["t"] else min((t - a["t"]) / span, 1.0)
            power.append(_lerp(a.get("power"), b.get("power"), f))
            hr.append(_lerp(a.get("hr"), b.get("hr"), f))
            temp.append(_lerp(a.get("temp"), b.get("temp"), f))
        out.append(_Block(first, power, hr, temp))
    return out


def power_bands(table: list[dict], lt1_w: float, cp_w: float) -> dict[str, int] | None:
    """Three-zone time by power (methods doc 11): seconds below LT1, from LT1 to below CP and at or above CP, on
    the 1 s grid of `blocks` (pauses left out, coasting at 0 W counted, a second without power not counted).
    None when the ride has no power sample."""
    out = dict.fromkeys(BAND_KEYS, 0)
    seen = False
    for blk in blocks(table):
        for p in blk.watts:
            if p is None:
                continue
            seen = True
            out["below_lt1" if p < lt1_w else "lt1_cp" if p < cp_w else "above_cp"] += 1
    return out if seen else None


def work_kj(row: dict) -> float | None:
    """Mechanical work of a ride from its list row: average power x timer time, in kJ; None without power.
    (Garmin's `totalWork` is in kcal and only on the activity itself.)"""
    power, secs = row.get("avgPower"), row.get("duration")
    if not is_power_ride(row) or not isinstance(secs, (int, float)) or secs <= 0:
        return None
    return power * secs / 1000


def _best_window(blks: list[_Block], seconds: int) -> tuple[float, int] | None:
    best: tuple[float, int] | None = None
    for blk in blks:
        for i in range(blk.n - seconds + 1):
            if blk.complete(i, i + seconds):
                p = blk.power(i, i + seconds)
                if best is None or p > best[0]:
                    best = (p, blk.t0 + i)
    return best


def mmp(table: list[dict], seconds: int) -> float | None:
    """Mean-maximal power: the highest mean power over a pause-free window of `seconds`; None without one."""
    best = _best_window(blocks(table), seconds)
    return best[0] if best else None


# --- C1 (section 3) ---

def _bound(row: dict, seconds: int) -> float | None:
    v = row.get(BOUND_KEYS[seconds])
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def next_ride(rows: list[dict], best: dict[int, float | None], examined: set[int]) -> dict | None:
    """The next ride C1 must examine, or None when no unexamined ride can beat a best effort.

    `best` maps each effort length to the best power found so far (None: none yet). A ride's list-row best power
    over a shorter duration bounds its power over the effort length, so a ride whose bound (plus 2 % slack) is not above the
    best cannot improve it. Among the rides that can, the one with the highest bound over its best goes first.
    """
    pick: tuple[float, dict] | None = None
    for row in rows:
        if row["activityId"] in examined:
            continue
        for T in EFFORT_S:
            b, top = _bound(row, T), best.get(T)
            if b is None or (top is not None and b * BOUND_SLACK <= top):
                continue
            margin = b - (top or 0)
            if pick is None or margin > pick[0]:
                pick = (margin, row)
    return pick[1] if pick else None


def ride_efforts(ride: dict) -> dict[int, dict]:
    """Best window per effort length in one ride: {T: {duration_s, power_w, activity, date, env, start_t}}."""
    blks = blocks(ride["table"])
    out = {}
    for T in EFFORT_S:
        w = _best_window(blks, T)
        if w is not None:
            out[T] = {"duration_s": T, "power_w": round(w[0], 1), "activity": ride["id"],
                      "date": str(ride["date"]) if ride.get("date") is not None else None,
                      "env": ride.get("env"), "start_t": w[1]}
    return out


def _declared_ok(declared: list[dict]) -> bool:
    return (len(declared) >= DECLARED_MIN and min(e["duration_s"] for e in declared) <= DECLARED_SHORT_S
            and max(e["duration_s"] for e in declared) >= DECLARED_LONG_S)


def fit_cp(points: list[dict]) -> tuple[float, float]:
    """CP (W) and W' (J) of the linear work-time model on points {duration_s, power_w}."""
    w_prime, cp = _ols([p["duration_s"] for p in points], [p["power_w"] * p["duration_s"] for p in points])
    return cp, w_prime


def critical_power(rides: list[dict], *, efforts: list[dict] | None = None) -> dict:
    """C1: critical power from the best 180/420/720 s windows of the examined rides and the declared efforts.

    efforts: stored maximal efforts {activity, date, duration_s, power_w} inside the window; those of 120..900 s
    are points, and their rides give no windows. With at least three declared efforts that span the range the
    fit uses them alone and is not a lower bound; a window above that fit is reported in `exceeded`.
    """
    declared = [dict(e, declared=True) for e in efforts or [] if DECLARED_S[0] <= e["duration_s"] <= DECLARED_S[1]]
    skip = {e["activity"] for e in declared}
    best: dict[int, dict] = {}
    report = []
    for r in rides:
        if r["id"] in skip:
            report.append({"id": r["id"], "used": False, "reason": "counts through its stored effort"})
            continue
        found = ride_efforts(r)
        for T, e in found.items():
            if T not in best or e["power_w"] > best[T]["power_w"]:
                best[T] = e
        report.append({"id": r["id"], "used": bool(found), **({} if found else {"reason": "no pause-free window"})})
    for T, e in best.items():
        for entry in report:
            if entry["id"] == e["activity"]:
                entry.setdefault("best_for", []).append(T)
    windows = [best[T] for T in EFFORT_S if T in best]
    base: dict[str, Any] = {"cp_w": None, "w_prime_j": None, "power_w": None, "windows": windows,
                            "declared": declared, "rides": report}
    missing = [T for T in EFFORT_S if T not in best]
    # A full set of declared efforts carries the fit alone; when that fit fails the gates (or there is no such
    # set), the windows plus the declared efforts are fitted instead, so a bad test never blocks the estimate.
    attempts = ([(declared, True)] if _declared_ok(declared) else []) + ([] if missing else [(windows + declared, False)])
    if not attempts:
        return {"status": "insufficient_data", "reasons": [f"no {T} s window" for T in missing], **base}
    failed: dict[str, Any] | None = None
    for points, full in attempts:
        cp, w_prime = fit_cp(points)
        longest = min(p["power_w"] for p in points if p["duration_s"] == max(q["duration_s"] for q in points))
        reasons = []
        if not W_PRIME_RANGE_J[0] <= w_prime <= W_PRIME_RANGE_J[1]:
            reasons.append(f"W' {w_prime:.0f} J outside {W_PRIME_RANGE_J[0]}..{W_PRIME_RANGE_J[1]} J")
        if cp >= longest:
            reasons.append("CP not below the power of the longest effort")
        if reasons:
            failed = failed or {"reasons": reasons, "rejected_fit": {"cp_w": round(cp, 1), "w_prime_j": R(w_prime)}}
            continue
        flags = [MIXED_FLAG] if len({p.get("env") for p in points if p.get("env")}) > 1 else []
        exceeded = [w for w in windows if w["power_w"] > cp + w_prime / w["duration_s"]] if full else []
        notes = [] if full else ["efforts are not declared maximal: CP is a lower bound"]
        if failed is not None:
            notes.append("the declared efforts alone gave no valid fit (" + "; ".join(failed["reasons"]) + "): ride windows were used")
        return {"status": "ok", **base, "cp_w": round(cp, 1), "w_prime_j": R(w_prime), "power_w": R(cp),
                "points": len(points), "lower_bound": not full, "w_prime_rough": True,
                "confidence": "medium" if full else "low", "flags": flags, "exceeded": exceeded, "reasons": notes}
    assert failed is not None
    return {"status": "insufficient_data", **base, **failed}


# --- C2 (section 4) ---

def _steady(blk: _Block, i: int, j: int, sub: int, tol: float, max_zero: float) -> bool:
    if not blk.complete(i, j) or blk.zero_share(i, j) > max_zero:
        return False
    mean = blk.power(i, j)
    return mean > 0 and all(abs(blk.power(k, k + sub) - mean) <= tol * mean for k in range(i, j, sub))


def _segments(blk: _Block) -> list[dict]:
    """Greedy non-overlapping 360 s steady segments with t in 600..3600 s."""
    out = []
    i = max(0, WARMUP_S - blk.t0)
    while i + C2_SEGMENT_S <= blk.n and blk.t0 + i + C2_SEGMENT_S <= C2_END_S:
        j = i + C2_SEGMENT_S
        hr, cover = blk.hr(j - C2_HR_TAIL_S, j)
        if hr is not None and cover >= C2_HR_COVERAGE and _steady(blk, i, j, C2_SUB_S, C2_STEADY, C2_MAX_ZERO):
            out.append({"start_t": blk.t0 + i, "p": blk.power(i, j), "hr": hr})
            i = j
        else:
            i += 1
    return out


def hr_power(rides: list[dict], *, include_wrist: bool = False) -> dict:
    """C2: HR = a + b * power from steady 360 s segments."""
    segs: list[dict] = []
    report = []
    for r in rides:
        if r.get("hr_source") == "wrist" and not include_wrist:
            report.append({"id": r["id"], "used": False, "reason": WRIST_REASON})
            continue
        found = [dict(s, ride=r["id"], env=r.get("env")) for blk in blocks(r["table"]) for s in _segments(blk)]
        segs += found
        report.append({"id": r["id"], "used": bool(found), **({} if found else {"reason": "no steady segment"})})
    n, n_rides = len(segs), len({s["ride"] for s in segs})
    extra: dict[str, Any] = {"n": n, "n_rides": n_rides, "segments": segs, "wrist_included": include_wrist,
                             "rides": report}
    reasons = []
    if n < C2_MIN_SEGMENTS:
        reasons.append(f"{n} steady segments, need {C2_MIN_SEGMENTS}")
    if n_rides < C2_MIN_RIDES:
        reasons.append(f"segments from {n_rides} different rides, need {C2_MIN_RIDES}")
    if n and max(s["p"] for s in segs) - min(s["p"] for s in segs) < C2_MIN_SPAN_W:
        reasons.append(f"power range below {C2_MIN_SPAN_W} W")
    if reasons:
        return {"status": "insufficient_data", "reasons": reasons, **extra}
    a, b = _ols([s["p"] for s in segs], [s["hr"] for s in segs])
    if b <= 0:
        return {"status": "insufficient_data", "reasons": ["HR does not rise with power (b <= 0)"], **extra}
    see = (sum((s["hr"] - a - b * s["p"]) ** 2 for s in segs) / (n - 2)) ** 0.5
    indoor = [s["hr"] - a - b * s["p"] for s in segs if s["env"] == "indoor"]
    offset = round(sum(indoor) / len(indoor), 1) if indoor and len(indoor) < n else None
    return {"status": "ok", "a": a, "b": b, "see": see, "p_min": min(s["p"] for s in segs),
            "p_max": max(s["p"] for s in segs), "indoor_offset_bpm": offset, "reasons": [], **extra}


def hr_at_cp(c2: dict | None, cp_w: float) -> int | None:
    """HR on the C2 line at CP, read only when the line's segments reach C2_REACH x CP (sections 4 and 6)."""
    if not c2 or not isinstance(c2.get("p_max"), (int, float)) or c2["p_max"] < C2_REACH * cp_w:
        return None
    return hr_at(c2, cp_w)


def hr_at(c2: dict | None, power: float) -> int | None:
    """HR on the C2 line at `power`; None without a line or below 0.9 x its lowest segment power."""
    if not c2 or not c2.get("b") or power < (1 - C2_RANGE_SLACK) * c2["p_min"]:
        return None
    return R(c2["a"] + c2["b"] * power)


def power_at(c2: dict | None, hr: float) -> int | None:
    if not c2 or not c2.get("b"):
        return None
    p = (hr - c2["a"]) / c2["b"]
    return R(p) if p > 0 else None


def lt2(c1: dict, c2: dict | None) -> dict:
    """LT2 from C1, with the HR of the C2 line at CP when its segments reach 0.90 x CP (section 6)."""
    out: dict[str, Any] = {"status": c1["status"], "power_w": c1.get("power_w"), "hr": None, "method": "C1",
                           "confidence": c1.get("confidence"), "lower_bound": c1.get("lower_bound"),
                           "notes": [], "reasons": list(c1.get("reasons") or [])}
    if c1["status"] != "ok":
        return out
    if not c2 or c2.get("status") != "ok":
        out["notes"].append("no HR-power line: LT2 HR unknown")
    elif c2["p_max"] < C2_REACH * c1["cp_w"]:
        out["notes"].append(f"steady segments stop at {c2['p_max']:.0f} W, below {C2_REACH} x CP: LT2 HR not read")
    else:
        out.update(hr=R(c2["a"] + c2["b"] * c1["cp_w"]), method="C1+C2")
    return out


# --- C5 (section 5) ---

def _start(row: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(str(row.get("startTimeLocal")))
    except ValueError:
        return None


def _hard(row: dict) -> bool:
    event = row.get("eventType")
    race = (event.get("typeKey") if isinstance(event, dict) else event) == "race"
    return (race or (row.get("aerobicTrainingEffect") or 0) >= HARD_EFFORT_TE
            or (row.get("trainingStressScore") or 0) >= C5_HARD_TSS)


def drift_candidate(row: dict, rows: list[dict]) -> bool:
    """C5 list-row filter: a power ride of 60-300 min with HR, not starting within 24 h after the start of a race
    or of a hard ride or run (`rows` holds every activity of the window; a row never excludes itself)."""
    if not is_power_ride(row) or row.get("averageHR") is None:
        return False
    if not C5_RIDE_S[0] <= (row.get("duration") or 0) <= C5_RIDE_S[1]:
        return False
    start = _start(row)
    if start is None:
        return True
    for other in rows:
        o = _start(other)
        if other is not row and _hard(other) and o is not None and 0 < (start - o).total_seconds() < C5_PREVIOUS_HARD_H * 3600:
            return False
    return True


def _grow(blk: _Block, i: int) -> int:
    """Longest C5 segment (s, a multiple of the 300 s sub-window) starting at grid index i; 0 if none."""
    best, length = 0, C5_STEP_S
    while i + length <= blk.n and length <= C5_MAX_S:
        j = i + length
        if not blk.complete(j - C5_STEP_S, j):
            return best
        if length >= C5_SUB_S and length % C5_SUB_S == 0:
            mean = blk.power(i, j)
            subs = range(i, j, C5_SUB_S)
            if mean <= 0 or any(abs(blk.power(k, k + C5_SUB_S) - mean) > C5_POWER_TOL * mean
                                or blk.zero_share(k, k + C5_SUB_S) > C5_MAX_ZERO for k in subs):
                return best
            if any(abs(blk.power(k, k + C5_STEP_S) - mean) > C5_FINE_TOL * mean for k in range(i, j, C5_STEP_S)):
                return best
            best = length
        length += C5_STEP_S
    return best


def _halves(blk: _Block, i: int, j: int) -> tuple[dict, dict] | None:
    mid = i + (j - i) // 2
    out = []
    for a, b in ((i, mid), (mid, j)):
        hr, cover = blk.hr(a, b)
        if hr is None or cover < C2_HR_COVERAGE or not blk.complete(a, b):
            return None
        out.append({"power": blk.power(a, b), "hr": hr})
    return out[0], out[1]


def drift_pct(h1: dict, h2: dict) -> float | None:
    """Decoupling of power from HR between two halves, in percent; None without power in the second half."""
    if h1["hr"] <= 0 or h2["hr"] <= 0 or h2["power"] <= 0:
        return None
    return ((h1["power"] / h1["hr"]) / (h2["power"] / h2["hr"]) - 1) * 100


def drift_segment(ride: dict, *, include_wrist: bool = False) -> dict:
    """C5 step 1: the longest steady pause-free segment of one ride -> an evidence row or a rejection.

    Evidence row: {id, h, p, drift, label, bounds [start_t, end_t], length_s, temperature, env, hr_source};
    rejection: {id, rejected}.
    """
    rid = ride["id"]
    if ride.get("hr_source") == "wrist" and not include_wrist:
        return {"id": rid, "rejected": WRIST_REASON}
    best: tuple[int, _Block, int] | None = None
    for blk in blocks(ride["table"]):
        s = C5_START_S + C5_STEP_S * math.ceil(max(0, blk.t0 - C5_START_S) / C5_STEP_S)
        while s - blk.t0 + C5_STEP_S <= blk.n:
            length = _grow(blk, s - blk.t0)
            if length and (best is None or length > best[0]):
                best = (length, blk, s)
            s += C5_STEP_S
    if best is None or best[0] < C5_MIN_S:
        return {"id": rid, "rejected": f"segment shorter than {C5_MIN_S} s" if best else "no steady segment"}
    length, blk, s = best
    i, j = s - blk.t0, s - blk.t0 + length
    temp = blk.temp(i, j)
    if temp is not None and temp >= C5_MAX_TEMP_C:
        return {"id": rid, "rejected": f"mean temperature >= {C5_MAX_TEMP_C:g} C"}
    halves = _halves(blk, i, j)
    d = drift_pct(*halves) if halves else None
    if halves is None or d is None:
        return {"id": rid, "rejected": "HR or power missing in the segment"}
    return {"id": rid, "h": R(halves[0]["hr"]), "p": R(halves[0]["power"]), "drift": round(d, 2),
            "label": "below" if d <= C5_SPLIT else "above", "bounds": [s, s + length], "length_s": length,
            "temperature": round(temp, 1) if temp is not None else "unknown", "env": ride.get("env"),
            "hr_source": ride.get("hr_source")}


def _bounds(evidence: list[dict], key: str, gaps: tuple[int, int], unit: str) -> dict:
    """The bound combination of the running doc, section 7, on rows (value, label)."""
    out: dict[str, Any] = {"status": "insufficient_data", "estimate": None, "confidence": None, "errors": None,
                           "gap": None, "bounds": {"lower": None, "upper": None}, "notes": [], "reasons": []}
    below = [e[key] for e in evidence if e["label"] == "below"]
    above = [e[key] for e in evidence if e["label"] == "above"]
    if not evidence:
        out["reasons"].append("no accepted rides")
        return out
    if not above:
        out["bounds"]["lower"] = max(below)
        out["notes"].append(f"LT1 >= {max(below)} {unit}")
        out["reasons"].append("one-sided evidence: only below rides")
        return out
    if not below:
        out["bounds"]["upper"] = min(above)
        out["notes"].append(f"LT1 <= {min(above)} {unit}")
        out["reasons"].append("one-sided evidence: only above rides")
        return out
    values = below + above
    scores = {c: sum(v > c for v in below) + sum(v < c for v in above) for c in range(min(values) - 1, max(values) + 2)}
    errors = min(scores.values())
    best = [c for c, v in scores.items() if v == errors]
    lo, hi = min(best), max(best)
    out.update(errors=errors, gap=hi - lo, bounds={"lower": lo, "upper": hi})
    if errors == 0 and hi - lo <= gaps[0] and len(below) >= 2 and len(above) >= 2:
        conf = "medium"
    elif (errors == 0 and hi - lo <= gaps[1]) or (errors == 1 and len(evidence) >= 5):
        conf = "low"
    else:
        out["reasons"].append("bounds too wide" if errors == 0 else "inconsistent drift evidence")
        return out
    if any(e.get("hr_source") == "wrist" for e in evidence):
        conf = "low"
        out["notes"].append("wrist HR evidence included: confidence low")
    out.update(status="ok", estimate=R((lo + hi) / 2), confidence=conf)
    return out


def lt1_bounds(evidence: list[dict], c2: dict | None = None) -> dict:
    """C5 step 2: LT1 HR and power from the evidence rows, each from its own bounds; the one without an estimate
    is read off the C2 line at the other. Returns {status, hr, power_w, confidence, hr_bounds, power_bounds, n,
    indoor, rides, notes, reasons}; ok when either set of bounds gives an estimate."""
    line = c2 if c2 and c2.get("status") == "ok" else None
    hr = _bounds(evidence, "h", HR_GAPS, "bpm")
    pw = _bounds(evidence, "p", POWER_GAPS, "W")
    hr_e, pw_e = hr["estimate"], pw["estimate"]
    notes = [*hr["notes"], *(n for n in pw["notes"] if n not in hr["notes"])]
    if pw_e is None and hr_e is not None:
        pw_e = power_at(line, hr_e)
        if pw_e is not None:
            notes.append("LT1 power read off the HR-power line (the power bounds gave no estimate)")
    elif hr_e is None and pw_e is not None:
        hr_e = hr_at(line, pw_e)
        if hr_e is not None:
            notes.append("LT1 HR read off the HR-power line (the HR bounds gave no estimate)")
    ok = [b for b in (hr, pw) if b["status"] == "ok"]
    conf = None if not ok else "medium" if all(b["confidence"] == "medium" for b in ok) else "low"
    return {"status": "ok" if ok else "insufficient_data", "hr": hr_e, "power_w": pw_e, "confidence": conf,
            "hr_bounds": hr, "power_bounds": pw, "n": len(evidence),
            "indoor": sum(e.get("env") == "indoor" for e in evidence),
            "rides": [{k: e.get(k) for k in ("id", "h", "p", "drift", "label", "length_s", "env")} for e in evidence],
            "notes": notes, "reasons": [] if ok else list(dict.fromkeys(hr["reasons"] + pw["reasons"]))}


# --- C3 (section 5a) and the LT1 choice (section 6) ---

def lt1_proxy(c1: dict, c2: dict | None) -> dict:
    """C3: LT1 power as 0.70 x CP, HR from the C2 line; always low confidence and flagged proxy."""
    if c1.get("status") != "ok":
        return {"status": "insufficient_data", "power_w": None, "hr": None, "reasons": ["no CP"]}
    power = R(LT1_FRACTION * c1["cp_w"])
    return {"status": "ok", "power_w": power, "hr": hr_at(c2 if c2 and c2.get("status") == "ok" else None, power),
            "confidence": "low", "proxy": True, "lower_bound": bool(c1.get("lower_bound")), "reasons": []}


def lt1(c5: dict | None, c3: dict | None) -> dict:
    """LT1 = C5 when it gives an estimate, else the C3 proxy; never an average of the two."""
    notes = list((c5 or {}).get("notes") or [])
    if c5 and c5.get("status") == "ok":
        return {"status": "ok", "hr": c5["hr"], "power_w": c5["power_w"], "method": "C5",
                "confidence": c5["confidence"], "proxy": False, "notes": notes, "reasons": []}
    if c3 and c3.get("status") == "ok":
        notes.append(f"LT1 is a proxy ({LT1_FRACTION:g} x CP): ride the drift test at {c3['power_w']} W")
        return {"status": "ok", "hr": c3["hr"], "power_w": c3["power_w"], "method": "C3", "confidence": "low",
                "proxy": True, "notes": notes, "reasons": list((c5 or {}).get("reasons") or [])}
    return {"status": "insufficient_data", "hr": None, "power_w": None, "method": None, "confidence": None,
            "proxy": False, "notes": notes, "reasons": list((c5 or {}).get("reasons") or ["no CP"])}


# --- field tests (sections 7 and 8) ---

TESTS = ("drift", "cp")                      # `zones test-workout --sport cycling`
ANALYZE_TESTS = (*TESTS, "race")            # `zones analyze --sport cycling`
CF1_MIN_S, CF1_MAX_PAUSE_S, CF1_MAX_ZERO = 2400, 60, 0.05
CF1_BAND, CF1_STEP_W, CF1_CV_LIMIT = (3.5, 5.0), 10, 0.05
CF2_TOL = 0.15                               # a lap within 15 % of 180, 420 or 720 s is that effort
RACE_EFFORT_S, RACE_TT_S = (120, 900), (1200, 3600)
TT_HR_TAIL_S, FTP_FACTOR = 1200, 0.95


def _span(table: list[dict], a: float, b: float) -> dict[str, Any]:
    """Means over the samples with a <= t < b: power (zeros counted), HR, the share of zero-power samples and the
    paused seconds (timestamp gaps above 5 s) inside the span."""
    rows = [r for r in table if a <= r["t"] < b]
    power = [r["power"] for r in rows if r.get("power") is not None]
    hr = [r["hr"] for r in rows if r.get("hr") is not None]
    temp = [r["temp"] for r in rows if r.get("temp") is not None]
    gaps = [y["t"] - x["t"] for x, y in zip(rows, rows[1:], strict=False) if y["t"] - x["t"] > STOP_GAP_S]
    return {"power": sum(power) / len(power) if power else None, "hr": sum(hr) / len(hr) if hr else None,
            "zero_share": sum(p == 0 for p in power) / len(power) if power else None, "paused_s": sum(gaps),
            "temp": sum(temp) / len(temp) if temp else None, "n": len(power)}


def _power_cv(table: list[dict], a: float, b: float) -> float | None:
    means = [m["power"] for k in range(int(a), int(b) - 59, 60) if (m := _span(table, k, k + 60))["power"] is not None]
    if len(means) < 2:
        return None
    mean = sum(means) / len(means)
    return (sum((m - mean) ** 2 for m in means) / len(means)) ** 0.5 / mean if mean > 0 else None


def drift_test(table: list[dict], *, laps: list[dict]) -> dict:
    """CF1: drift % between the two equal-time halves of the steady part (the longest lap, else 900..4500 s).

    "at LT1" gives lt1 {hr, power_w}; otherwise `retest_power_w` is the first-half power 10 W higher or lower.
    Saveable when at LT1 with even power (60 s power CV at most 5 %).
    """
    from pace.thresholds import F1_STEADY_S, F1_WARMUP_S, _steady_window   # the F1 window rule: the user's lap, else the protocol times
    start, end = _steady_window(table, laps)
    if end - start < CF1_MIN_S:     # bike auto-laps (5 km, 10 min) pass the running auto-lap rule: they are no test lap
        start, end = F1_WARMUP_S, min(F1_WARMUP_S + F1_STEADY_S, max((r["t"] for r in table), default=0))
    whole = _span(table, start, end)
    base: dict[str, Any] = {"bounds": [start, end], "duration_s": end - start,
                            "temperature": round(whole["temp"], 1) if whole["temp"] is not None else "unknown"}
    reasons = []
    if end - start < CF1_MIN_S:
        reasons.append(f"steady part shorter than {CF1_MIN_S} s")
    if whole["paused_s"] > CF1_MAX_PAUSE_S:
        reasons.append(f"paused time above {CF1_MAX_PAUSE_S} s")
    if whole["zero_share"] is not None and whole["zero_share"] > CF1_MAX_ZERO:
        reasons.append(f"zero-power samples above {CF1_MAX_ZERO:.0%} (coasting)")
    mid = start + (end - start) / 2
    h1, h2 = _span(table, start, mid), _span(table, mid, end)
    ok = all(h[k] for h in (h1, h2) for k in ("power", "hr"))
    d = drift_pct(h1, h2) if ok else None
    if d is None and not reasons:
        reasons.append("HR or power missing in the steady part")
    if reasons or d is None:
        return {"status": "rejected", "reasons": reasons, **base}
    cv = _power_cv(table, start, end)
    uneven = cv is not None and cv > CF1_CV_LIMIT
    p1, hr1 = R(h1["power"]), R(h1["hr"])
    verdict, step = (("below LT1", CF1_STEP_W) if d < CF1_BAND[0] else ("at LT1", None) if d <= CF1_BAND[1]
                     else ("above LT1", -CF1_STEP_W))
    at = verdict == "at LT1"
    return {"status": "ok", "drift_pct": round(d, 2), "verdict": verdict, "uneven_power": uneven,
            "power_cv": round(cv, 4) if cv is not None else None,
            "lt1": {"hr": hr1, "power_w": p1} if at else None, "retest_power_w": None if step is None else p1 + step,
            "saveable": at and not uneven, "confidence": "medium" if at and not uneven else None,
            "reasons": ["uneven power"] if uneven else [],
            "halves": [{"power_w": round(h["power"], 1), "hr": round(h["hr"], 1)} for h in (h1, h2)], **base}


def _laps(laps: list[dict]) -> list[tuple[float, float]]:
    from pace.thresholds import _lap_spans
    return _lap_spans(laps) if laps else []


def cp_test(table: list[dict], *, laps: list[dict]) -> dict:
    """CF2: the three maximal efforts of a CP test, each ridden as a lap of about 180, 420 and 720 s (within 15 %;
    the hardest matching lap counts), fitted as in C1. `efforts` lists the valid ones even when the fit fails."""
    found: list[dict] = []
    for T in EFFORT_S:
        best: dict | None = None
        for a, b in _laps(laps):
            if abs((b - a) - T) > CF2_TOL * T:
                continue
            s = _span(table, a, b)
            if s["power"] is None or s["paused_s"] > 0:
                continue
            if best is None or s["power"] > best["power_w"]:
                best = {"duration_s": R(b - a), "power_w": round(s["power"], 1), "bounds": [a, b], "target_s": T}
        if best is not None:
            found.append(best)
    base: dict[str, Any] = {"efforts": found, "cp_w": None, "w_prime_j": None, "power_w": None}
    missing = [T for T in EFFORT_S if T not in {e["target_s"] for e in found}]
    if missing:
        return {"status": "rejected", **base, "saveable": False,
                "reasons": [f"no pause-free lap of about {T} s" for T in missing]}
    cp, w_prime = fit_cp(found)
    reasons = []
    if not W_PRIME_RANGE_J[0] <= w_prime <= W_PRIME_RANGE_J[1]:
        reasons.append(f"W' {w_prime:.0f} J outside {W_PRIME_RANGE_J[0]}..{W_PRIME_RANGE_J[1]} J")
    if cp >= found[-1]["power_w"]:
        reasons.append("CP not below the power of the longest effort")
    if reasons:
        return {"status": "rejected", **base, "saveable": False, "reasons": reasons,
                "rejected_fit": {"cp_w": round(cp, 1), "w_prime_j": R(w_prime)}}
    return {"status": "ok", "efforts": found, "cp_w": round(cp, 1), "w_prime_j": R(w_prime), "power_w": R(cp),
            "w_prime_rough": True, "saveable": True, "confidence": "medium", "reasons": []}


def race_effort(table: list[dict], *, laps: list[dict], lap_range: tuple[int, int] | None) -> dict:
    """CR: one all-out effort, the laps `lap_range` (1-based, inclusive) or the whole ride.

    120..900 s: `class` "effort", a point for C1 (`effort_point`). 1200..3600 s: `class` "tt": LT2 HR from the last
    1200 s, no threshold power; mean power and 0.95 x the best 1200 s power are reported. Else `class` "check".
    """
    spans = _laps(laps)
    if lap_range is not None:
        lo, hi = lap_range
        if not spans or not 1 <= lo <= hi <= len(spans):
            return {"status": "rejected", "class": None, "effort_point": False, "saveable": False,
                    "reasons": [f"--laps {lo}-{hi} is outside the {len(spans)} laps of the ride"]}
        a, b = spans[lo - 1][0], spans[hi - 1][1]
    else:
        ts = [r["t"] for r in table if r.get("power") is not None]
        a, b = (min(ts), max(ts) + 1) if ts else (0, 0)
    s = _span(table, a, b)
    duration = b - a
    out: dict[str, Any] = {"status": "ok", "bounds": [a, b], "duration_s": R(duration), "class": "check",
                           "power_w": round(s["power"], 1) if s["power"] is not None else None,
                           "hr": round(s["hr"], 1) if s["hr"] is not None else None, "paused_s": s["paused_s"],
                           "effort_point": False, "saveable": False, "lt2": None, "confidence": None, "reasons": []}
    if s["power"] is None:
        return {**out, "status": "rejected", "reasons": ["no power in the effort"]}
    if s["paused_s"] > 0:
        out["reasons"].append(f"{s['paused_s']:.0f} s paused inside the effort: not a continuous effort")
        return out
    if RACE_EFFORT_S[0] <= duration <= RACE_EFFORT_S[1]:
        out.update({"class": "effort", "effort_point": True})
        out["reasons"].append("stored as a critical-power point with --save; one effort gives no record")
    elif RACE_TT_S[0] <= duration <= RACE_TT_S[1]:
        tail = _span(table, b - TT_HR_TAIL_S, b)
        best20 = mmp([r for r in table if a <= r["t"] < b], TT_HR_TAIL_S)
        out.update({"class": "tt", "ftp_20min_rule_w": R(FTP_FACTOR * best20) if best20 else None})
        if tail["hr"] is None:
            out["reasons"].append("no HR in the last 1200 s")
        else:
            out.update(lt2={"hr": R(tail["hr"]), "power_w": None}, saveable=True, confidence="low")
            out["reasons"].append("LT2 HR is the HR of the last 20 min; a long effort sets no threshold power")
    else:
        out["reasons"].append(f"{R(duration)} s is outside the effort ({RACE_EFFORT_S[0]}-{RACE_EFFORT_S[1]} s) "
                              f"and time-trial ({RACE_TT_S[0]}-{RACE_TT_S[1]} s) ranges: check only")
    return out


def test_workout(kind: str, *, lt1_power: float | None, from_record: bool) -> dict:
    """Workout DSL for the cycling field tests "drift" (CF1) and "cp" (CF2), valid for build_workout.

    lt1_power: the current LT1 power, else the newest estimate's (`from_record` False), else None (by feel)."""
    if kind == "drift":
        steady: dict[str, Any] = {"type": "interval", "duration": "60m"}
        last3: dict[str, Any] = {"type": "warmup", "duration": "3m"}
        build = {"type": "warmup", "duration": "12m", "note": "build gradually towards the target"}
        if lt1_power is not None:
            target = {"power": f"{R(lt1_power) - 5}-{R(lt1_power) + 5}"}
            last3.update(target=target, note="hold the target power")
            steady.update(target=dict(target), note="constant power, no coasting; let HR drift"
                          + ("" if from_record else " (target from an estimate)"))
        else:
            build["note"] = "build to conversational effort, RPE 3-4"
            last3["note"] = "conversational effort, RPE 3-4"
            steady["note"] = "conversational, constant power, no coasting"
        return {"name": "LT1 drift test (CF1)", "sport": "cycling",
                "description": "Hold power, not HR; conversational effort, RPE 3-4 of 10. Trainer in ERG mode with a "
                               "fan, or a steady road without stops. Press lap at the start and end of the 60 min.",
                "steps": [build, last3, steady, {"type": "cooldown", "duration": "10m"}]}
    if kind == "cp":
        easy = {"type": "recovery", "duration": "30m", "note": "very easy"}
        return {"name": "Critical power test (CF2)", "sport": "cycling",
                "description": "Three maximal efforts of 12, 7 and 3 min with 30 min easy between them, each as its "
                               "own lap. Pace each one evenly for the best average power; fresh legs, same bike and "
                               "power meter throughout.",
                "steps": [{"type": "warmup", "duration": "20m", "note": "easy, with two or three short pick-ups"},
                          {"type": "interval", "duration": "12m", "note": "maximal for 12 min, even power"}, dict(easy),
                          {"type": "interval", "duration": "7m", "note": "maximal for 7 min, even power"}, dict(easy),
                          {"type": "interval", "duration": "3m", "note": "maximal for 3 min"},
                          {"type": "cooldown", "duration": "10m"}]}
    raise ValueError(f"unknown test kind {kind!r}; one of {', '.join(TESTS)}")
