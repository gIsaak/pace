"""Compact workout DSL -> Garmin Connect workout JSON.

IDs and keys below were read from a real workout on the user's account
(2026-09-06); the garminconnect `ConditionType` and `TargetType` constants
are NOT used because they disagree with Garmin: `ConditionType` for
`distance`/`lap.button`, and `TargetType` for the pace/target zone keys.
"""

import re
from typing import Any

from pace.envelope import PaceError

SPORTS: dict[str, tuple[int, str]] = {
    "running": (1, "running"), "cycling": (2, "cycling"), "swimming": (3, "swimming"),
    "walking": (4, "walking"), "hiking": (7, "hiking"), "strength": (5, "strength_training"),
}
#: Garmin's displayOrder of a sport type where it differs from its id.
_DISPLAY_ORDER = {"strength": 3}
STEP_TYPES = {"warmup": 1, "cooldown": 2, "interval": 3, "recovery": 4, "rest": 5}
REPEAT_TYPE = 6
END = {"lap.button": 1, "time": 2, "distance": 3, "iterations": 7, "reps": 10}
TARGET = {"no.target": 1, "power.zone": 2, "cadence.zone": 3, "heart.rate.zone": 4,
          "speed.zone": 5,  # reserved: Garmin's id, but no DSL target key maps to it
          "pace.zone": 6}
TARGET_KEYS = ("pace", "hr", "power", "cadence")
END_KEYS = ("duration", "distance", "open")
TOP_KEYS = {"name", "sport", "description", "steps"}
EXEC_KEYS = {"type", "duration", "distance", "open", "target", "note"}
# No `note`: a RepeatGroupDTO carries no description, so accepting one would drop it silently.
REPEAT_KEYS = {"repeat", "steps"}
# Strength only: exercise steps (names from Garmin's catalog, see pace/exercises.py) end on reps, time or lap press.
STRENGTH_STEP_KEYS = ("exercise", "reps", "weight")
STRENGTH_END_KEYS = ("reps", "duration", "open")
EXERCISE_REQUIRED = ("interval", "warmup", "cooldown")
LOADS = ("light", "moderate", "heavy", "very_heavy")
WEIGHT_UNIT_KG = {"unitId": 8, "unitKey": "kilogram", "factor": 1000.0}

_DURATION = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")
_DISTANCE = re.compile(r"^(\d+(?:\.\d+)?)\s*(m|km)$")
_PACE = re.compile(r"^(\d{1,2}):([0-5]\d)$")
_RANGE = re.compile(r"^(\d+(?:\.\d+)?)(?:\s*-\s*(\d+(?:\.\d+)?))?$")
_ZONE = re.compile(r"^z([1-5])$", re.IGNORECASE)
_EXERCISE = re.compile(r"[A-Z0-9_]+/[A-Z0-9_]+")
_WEIGHT = re.compile(r"(\d+(?:\.\d+)?)\s*kg")


def _bad(path: str, why: str) -> PaceError:
    return PaceError("bad_args", f"{path}: {why}")


def _check_keys(obj: dict, allowed: set[str], path: str) -> None:
    for key in obj:
        if key not in allowed:
            raise _bad(path, f"unknown key {key!r}")


def parse_duration(text: str, path: str) -> int:
    m = _DURATION.match(str(text).strip()) if text else None
    if not m or not any(m.groups()):
        raise _bad(path, f"invalid duration {text!r}; use 45s, 10m, 1h, 1h30m")
    h, mi, s = (int(g) if g else 0 for g in m.groups())
    total = h * 3600 + mi * 60 + s
    if total <= 0:
        raise _bad(path, "duration must be positive")
    return total


def parse_distance(text: str, path: str) -> float:
    m = _DISTANCE.match(str(text).strip()) if text else None
    if not m:
        raise _bad(path, f"invalid distance {text!r}; use 400m, 1km, 5.5km")
    value, unit = float(m.group(1)), m.group(2)
    return value * 1000.0 if unit == "km" else value


def parse_pace(text: str, path: str) -> float:
    """min:sec per km -> m/s."""
    m = _PACE.match(str(text).strip())
    if not m:
        raise _bad(path, f"invalid pace {text!r}; use min:sec per km like 4:15")
    secs = int(m.group(1)) * 60 + int(m.group(2))
    if secs <= 0:
        raise _bad(path, "pace must be positive")
    return 1000.0 / secs


def parse_range(text: str, path: str, kind: str) -> tuple[float, float]:
    m = _RANGE.match(str(text).strip())
    if not m:
        raise _bad(path, f"invalid {kind} {text!r}; use low-high like 140-150")
    lo = float(m.group(1))
    hi = float(m.group(2)) if m.group(2) else lo
    if lo > hi:
        raise _bad(path, f"{kind} range low > high")
    return lo, hi


def _sport(dsl: dict, path: str) -> dict[str, Any]:
    key = dsl.get("sport")
    if key not in SPORTS:
        raise _bad(f"{path}sport", f"unknown sport {key!r}; one of {', '.join(SPORTS)}")
    sid, skey = SPORTS[key]
    return {"sportTypeId": sid, "sportTypeKey": skey, "displayOrder": _DISPLAY_ORDER.get(key, sid)}


def _target(step: dict, path: str) -> dict[str, Any]:
    tgt = step.get("target")
    if tgt is None:
        return {"targetType": _ttype("no.target"), "targetValueOne": None, "targetValueTwo": None, "zoneNumber": None}
    if not isinstance(tgt, dict):
        raise _bad(f"{path}.target", "must be an object")
    _check_keys(tgt, set(TARGET_KEYS), f"{path}.target")
    keys = [k for k in TARGET_KEYS if k in tgt]
    if len(keys) != 1:
        raise _bad(f"{path}.target", f"exactly one of {', '.join(TARGET_KEYS)}")
    kind = keys[0]
    raw = str(tgt[kind])
    if kind == "pace":
        parts = [p.strip() for p in raw.split("-")]
        if len(parts) not in (1, 2):
            raise _bad(f"{path}.target.pace", f"invalid pace range {raw!r}; use 4:15-4:25")
        speeds = sorted(parse_pace(p, f"{path}.target.pace") for p in parts)
        fast, slow = speeds[-1], speeds[0]
        return {"targetType": _ttype("pace.zone"), "targetValueOne": fast, "targetValueTwo": slow, "zoneNumber": None}
    if kind == "hr":
        z = _ZONE.match(raw.strip())
        if z:
            return {"targetType": _ttype("heart.rate.zone"), "targetValueOne": None, "targetValueTwo": None,
                    "zoneNumber": int(z.group(1))}
        if raw.strip().lower().startswith("z"):
            raise _bad(f"{path}.target.hr", f"invalid zone {raw!r}; use z1..z5")
        lo, hi = parse_range(raw, f"{path}.target.hr", "hr")
        return {"targetType": _ttype("heart.rate.zone"), "targetValueOne": lo, "targetValueTwo": hi, "zoneNumber": None}
    tkey = "power.zone" if kind == "power" else "cadence.zone"
    lo, hi = parse_range(raw, f"{path}.target.{kind}", kind)
    return {"targetType": _ttype(tkey), "targetValueOne": lo, "targetValueTwo": hi, "zoneNumber": None}


def _ttype(key: str) -> dict[str, Any]:
    return {"workoutTargetTypeId": TARGET[key], "workoutTargetTypeKey": key, "displayOrder": TARGET[key]}


def _end(step: dict, path: str) -> tuple[dict[str, Any], float]:
    keys = [k for k in END_KEYS if k in step]
    if len(keys) != 1:
        raise _bad(path, f"exactly one of {', '.join(END_KEYS)} is required")
    k = keys[0]
    if k == "duration":
        return _econd("time", True), float(parse_duration(step[k], f"{path}.duration"))
    if k == "distance":
        return _econd("distance", True), parse_distance(step[k], f"{path}.distance")
    if step[k] is not True:
        raise _bad(f"{path}.open", "must be true")
    return _econd("lap.button", True), 0.0


def _econd(key: str, displayable: bool) -> dict[str, Any]:
    return {"conditionTypeId": END[key], "conditionTypeKey": key, "displayOrder": END[key], "displayable": displayable}


def _strength_end(step: dict, path: str) -> tuple[dict[str, Any], float]:
    for key in ("distance", "target"):
        if key in step:
            raise _bad(path, f"{key!r} is not allowed in strength workouts")
    keys = [k for k in STRENGTH_END_KEYS if k in step]
    if len(keys) != 1:
        raise _bad(path, f"exactly one of {', '.join(STRENGTH_END_KEYS)} is required")
    if keys[0] != "reps":
        return _end(step, path)
    n = step["reps"]
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        raise _bad(f"{path}.reps", "must be an integer >= 1")
    return _econd("reps", True), float(n)


def _exercise_fields(step: dict, kind: str, path: str) -> dict[str, Any]:
    """The Garmin keys of a strength step's `exercise` and `weight`."""
    out: dict[str, Any] = {}
    if "exercise" in step:
        name = step["exercise"]
        if not isinstance(name, str) or not _EXERCISE.fullmatch(name):
            raise _bad(f"{path}.exercise", f"invalid exercise {name!r}; use CATEGORY/EXERCISE from "
                                           "`pace workout exercises`, like PLANK/SIDE_PLANK")
        out["category"], out["exerciseName"] = name.split("/")
    elif kind in EXERCISE_REQUIRED:
        raise _bad(path, f"a {kind} step of a strength workout needs an exercise")
    if "weight" in step:
        if "exercise" not in step:
            raise _bad(f"{path}.weight", "a weight needs an exercise")
        raw = step["weight"]
        m = _WEIGHT.fullmatch(raw.strip()) if isinstance(raw, str) else None
        if raw in LOADS:
            out["relativeWeight"] = raw.upper()
        elif m and float(m.group(1)) > 0:
            out["weightValue"], out["weightUnit"] = float(m.group(1)), dict(WEIGHT_UNIT_KG)
        else:
            raise _bad(f"{path}.weight", f"invalid weight {raw!r}; use kg like 12.5kg, or one of {', '.join(LOADS)}")
    return out


def _steps(items: Any, path: str, order: list[int], strength: bool) -> list[dict[str, Any]]:
    if not isinstance(items, list) or not items:
        raise _bad(path, "must be a non-empty list of steps")
    out: list[dict[str, Any]] = []
    for i, step in enumerate(items):
        p = f"{path}[{i}]"
        if not isinstance(step, dict):
            raise _bad(p, "must be an object")
        if "repeat" in step:
            if "skip_last_rest" in step and not strength:
                raise _bad(p, "'skip_last_rest' is only for strength workouts")
            _check_keys(step, REPEAT_KEYS | {"skip_last_rest"}, p)
            n = step["repeat"]
            if not isinstance(n, int) or isinstance(n, bool) or n < 1:
                raise _bad(f"{p}.repeat", "must be an integer >= 1")
            order[0] += 1
            my_order = order[0]
            children = _steps(step.get("steps"), f"{p}.steps", order, strength)
            extra = {}
            if strength:
                skip = step.get("skip_last_rest", False)
                if not isinstance(skip, bool):
                    raise _bad(f"{p}.skip_last_rest", "must be true or false")
                extra["skipLastRestStep"] = skip
            out.append({
                "type": "RepeatGroupDTO", "stepOrder": my_order,
                "stepType": {"stepTypeId": REPEAT_TYPE, "stepTypeKey": "repeat", "displayOrder": REPEAT_TYPE},
                "numberOfIterations": n, "workoutSteps": children,
                "endCondition": _econd("iterations", False), "endConditionValue": float(n),
                "smartRepeat": False, "childStepId": None, **extra,
            })
            continue
        for key in STRENGTH_STEP_KEYS:
            if key in step and not strength:
                raise _bad(p, f"{key!r} is only for strength workouts")
        _check_keys(step, EXEC_KEYS | set(STRENGTH_STEP_KEYS), p)
        kind = step.get("type")
        if kind not in STEP_TYPES:
            raise _bad(f"{p}.type", f"unknown step type {kind!r}; one of {', '.join(STEP_TYPES)}")
        end, value = _strength_end(step, p) if strength else _end(step, p)
        exercise = _exercise_fields(step, kind, p) if strength else {}
        order[0] += 1
        out.append({
            "type": "ExecutableStepDTO", "stepOrder": order[0],
            "stepType": {"stepTypeId": STEP_TYPES[kind], "stepTypeKey": kind, "displayOrder": STEP_TYPES[kind]},
            "endCondition": end, "endConditionValue": value,
            **_target(step, p),
            "description": step.get("note") or None, "childStepId": None, **exercise,
        })
    return out


RIDE_KMH = 30.0     # nominal speed for a ride distance step, which has no pace target to convert (set by the user)
REP_SECONDS = 3.0   # nominal time of one rep, for the duration estimate of a strength workout


def _step_seconds(step: dict, sport: str | None = None) -> float:
    if "repeat" in step:
        steps = step.get("steps", [])
        total = step["repeat"] * sum(_step_seconds(s, sport) for s in steps)
        if step.get("skip_last_rest") and steps and steps[-1].get("type") == "rest":
            total -= _step_seconds(steps[-1], sport)
        return total
    if "duration" in step:
        return parse_duration(step["duration"], "steps")
    if "reps" in step:
        return step["reps"] * REP_SECONDS
    if "distance" in step and isinstance(step.get("target"), dict) and "pace" in step["target"]:
        parts = [p.strip() for p in str(step["target"]["pace"]).split("-")]
        secs_per_km = [1000.0 / parse_pace(p, "steps") for p in parts]
        mid_secs_per_km = sum(secs_per_km) / len(secs_per_km)
        return parse_distance(step["distance"], "steps") / 1000.0 * mid_secs_per_km
    if "distance" in step and sport == "cycling":
        return parse_distance(step["distance"], "steps") / 1000.0 / RIDE_KMH * 3600.0
    return 0.0


def estimate_duration_s(dsl_steps: list[dict], sport: str | None = None) -> int:
    """Seconds of the timed steps and of distance steps with a pace target; a cycling distance step counts at
    RIDE_KMH, a rep at REP_SECONDS, and any other distance or open step counts as 0."""
    return int(round(sum(_step_seconds(s, sport) for s in dsl_steps)))


def build_workout(dsl: Any) -> dict[str, Any]:
    if not isinstance(dsl, dict):
        raise _bad("<root>", "workout must be a JSON object")
    _check_keys(dsl, TOP_KEYS, "<root>")
    name = dsl.get("name")
    if not isinstance(name, str) or not name.strip():
        raise _bad("name", "required non-empty string")
    sport = _sport(dsl, "")
    steps = _steps(dsl.get("steps"), "steps", [0], dsl["sport"] == "strength")
    return {
        "workoutName": name.strip(),
        "description": dsl.get("description") or None,
        "sportType": sport,
        "estimatedDurationInSecs": estimate_duration_s(dsl["steps"], dsl.get("sport")),
        "workoutSegments": [{"segmentOrder": 1, "sportType": sport, "workoutSteps": steps}],
    }


def exercise_refs(dsl: dict) -> list[tuple[str, str]]:
    """(path, "CATEGORY/EXERCISE") of every exercise step, in order. `dsl` must have passed `build_workout`."""
    def walk(items: list[dict], path: str) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for i, step in enumerate(items):
            p = f"{path}[{i}]"
            if "repeat" in step:
                out += walk(step["steps"], f"{p}.steps")
            elif "exercise" in step:
                out.append((f"{p}.exercise", step["exercise"]))
        return out

    return walk(dsl["steps"], "steps") if dsl.get("sport") == "strength" else []


DSL_REFERENCE: dict[str, Any] = {
    "sports": list(SPORTS),
    "step_types": list(STEP_TYPES),
    "repeat": {"repeat": "N (int >= 1)", "steps": "[nested steps]"},
    "end_condition": {"exactly_one_of": ["duration", "distance", "open"],
                      "duration": "45s | 10m | 1h | 1h30m", "distance": "400m | 1km | 5.5km", "open": True},
    "target": {"optional_exactly_one_of": ["pace", "hr", "power", "cadence"],
               "pace": "min:sec per km, single or range, e.g. 4:15-4:25",
               "hr": "z1..z5 or bpm range 140-150", "power": "W range 200-220", "cadence": "range 170-180"},
    "optional": {"description": "workout description", "note": "per-step description (executable steps only)"},
    "strength": {
        "exercise": "CATEGORY/EXERCISE from `pace workout exercises`; required on interval, warmup and cooldown steps",
        "end_condition": {"exactly_one_of": list(STRENGTH_END_KEYS), "reps": "int >= 1", "open": "lap button press"},
        "weight": f"optional: kg like 32kg, or one of {', '.join(LOADS)}",
        "skip_last_rest": "optional on a repeat block: true skips the rest after its last set",
        "not_allowed": ["target", "distance"],
        "one_sided": "one step for both sides: reps and duration are totals, the note gives the per-side figure; weight is what is held in one rep",
        "example": {
            "name": "Strength demo", "sport": "strength",
            "steps": [
                {"repeat": 2, "steps": [
                    {"type": "interval", "exercise": "PUSH_UP/PUSH_UP", "reps": 8},
                    {"type": "rest", "duration": "60s"}]}]},
    },
    "verified": "round-tripped live (push, read back, delete): running with pace and hr-zone targets; cycling with "
                "power, cadence and hr bpm-range targets and a distance step; strength with reps, time and lap-button "
                "ends, kg weights, the four load categories, skip_last_rest and supersets (also checked in Garmin "
                "Connect). Scheduling a ride or strength workout, running one on a device and other sports are untested",
    "example": {
        "name": "Tempo 3x10", "sport": "running",
        "steps": [
            {"type": "warmup", "duration": "15m"},
            {"repeat": 3, "steps": [
                {"type": "interval", "duration": "10m", "target": {"pace": "4:15-4:25"}},
                {"type": "recovery", "duration": "3m"}]},
            {"type": "cooldown", "distance": "1km"}]},
}
