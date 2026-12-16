"""pace workout DSL -> MyWhoosh custom workout JSON. Pure: no network, no state."""

import unicodedata
from typing import Any

from pace.envelope import PaceError
from pace.workout import RIDE_KMH, build_workout, parse_distance, parse_duration, parse_range

FTP_MIN, FTP_MAX = 50.0, 600.0
MAX_POWER_X_FTP = 4.0
FREE_RIDE_FRACTION = 0.7  # what a free ride counts as in the totals

_REPLACEMENTS = str.maketrans({
    "–": "-", "—": "-", "−": "-", "‐": "-", "‑": "-",
    "‘": "'", "’": "'", "“": '"', "”": '"', "×": "x",
})


def ascii_text(s: str) -> str:
    """Transliterate to plain ASCII: accents stripped, dashes and quotes simplified."""
    text = unicodedata.normalize("NFKD", str(s).translate(_REPLACEMENTS)).translate(_REPLACEMENTS)
    return text.encode("ascii", "ignore").decode("ascii").strip()


def _bad(message: str, hint: str) -> PaceError:
    return PaceError("bad_args", message, hint=hint)


def _frac(x: float) -> float:
    return round(x, 6)


def _target(step: dict) -> tuple[str, str]:
    tgt = step.get("target")
    if not tgt:
        return "", ""
    kind = next(iter(tgt))
    return kind, str(tgt[kind]).strip()


class _Walker:
    def __init__(self, ftp: float) -> None:
        self.ftp = ftp
        self.steps: list[dict[str, Any]] = []
        self.groups = 0

    def walk(self, items: list[dict], interval_id: int) -> None:
        for item in items:
            if "repeat" in item:
                self.groups += 1
                gid = self.groups
                for _ in range(item["repeat"]):
                    self.walk(item["steps"], gid)
            else:
                self.steps.append(self._step(item, interval_id))

    def _step(self, item: dict, interval_id: int) -> dict[str, Any]:
        if item.get("open"):
            raise _bad("an open (lap button) step cannot be sent to MyWhoosh",
                       "give the step a duration or a distance")
        messages: list[str] = []
        if item.get("note"):
            messages.append(str(item["note"]))
        if "duration" in item:
            seconds = parse_duration(item["duration"], "steps")
        else:
            metres = parse_distance(item["distance"], "steps")
            seconds = int(round(metres / 1000.0 / RIDE_KMH * 3600.0))
            messages.append(f"Ride {str(item['distance']).replace(' ', '')}")
        kind, raw = _target(item)
        out: dict[str, Any] = {
            "IntervalId": interval_id, "StepType": "E_FreeRide", "Id": len(self.steps) + 1,
            "WorkoutMessage": [], "Rpm": 0, "Power": 0, "Pace": 0, "StartPower": 0, "EndPower": 0,
            "Time": seconds, "IsManualGrade": False, "ManualGradeValue": 0, "ShowAveragePower": True,
            "FlatRoad": 0,
        }
        if kind == "power":
            lo, hi = parse_range(raw, "steps.target.power", "power")
            if hi > MAX_POWER_X_FTP * self.ftp:
                raise _bad(f"power target {raw} W is above 4x FTP ({self.ftp:g} W)",
                           "check the watts or the FTP the workout is built for")
            if item["type"] == "warmup":
                out.update(StepType="E_WarmUp", StartPower=_frac(lo / self.ftp), EndPower=_frac(hi / self.ftp))
            elif item["type"] == "cooldown":
                out.update(StepType="E_CoolDown", StartPower=_frac(hi / self.ftp), EndPower=_frac(lo / self.ftp))
            else:
                out.update(StepType="E_Normal", Power=_frac((lo + hi) / 2 / self.ftp))
        elif kind == "cadence":
            lo, hi = parse_range(raw, "steps.target.cadence", "cadence")
            out["Rpm"] = int(round((lo + hi) / 2))
        elif kind == "hr":
            if raw.lower().startswith("z"):
                messages.append(f"HR zone {raw[1:]}")
            else:
                messages.append(f"HR {raw.replace(' ', '')} bpm")
        elif kind == "pace":
            messages.append(f"Pace {raw.replace(' ', '')} /km")
        out["WorkoutMessage"] = [
            {"Id": i, "Time": 0, "Message": ascii_text(m)} for i, m in enumerate(messages, 1)]
        return out


def _series(steps: list[dict]) -> list[float]:
    """Intensity (fraction of FTP) per second."""
    out: list[float] = []
    for s in steps:
        n = int(s["Time"])
        if s["StepType"] == "E_Normal":
            out += [s["Power"]] * n
        elif s["StepType"] in ("E_WarmUp", "E_CoolDown"):
            a, b = s["StartPower"], s["EndPower"]
            out += [a + (b - a) * (i + 0.5) / n for i in range(n)]
        else:
            out += [FREE_RIDE_FRACTION] * n
    return out


def metrics(steps: list[dict], ftp: float) -> dict[str, float]:
    """TSS, IF and KJ from the step fractions (ramps linear, free ride 0.7, 30 s rolling mean)."""
    series = _series(steps)
    if not series:
        return {"TSS": 0.0, "IF": 0.0, "KJ": 0.0}
    cum = [0.0]
    for x in series:
        cum.append(cum[-1] + x)
    rolling = [(cum[i + 1] - cum[max(0, i - 29)]) / (i + 1 - max(0, i - 29)) for i in range(len(series))]
    intensity = (sum(r ** 4 for r in rolling) / len(rolling)) ** 0.25
    hours = len(series) / 3600.0
    return {"TSS": round(hours * intensity ** 2 * 100, 1), "IF": round(intensity, 3),
            "KJ": round(sum(series) * ftp / 1000.0, 1)}


def to_mywhoosh(dsl: dict, *, ftp: float, workout_id: int, name: str, description: str) -> dict[str, Any]:
    if ftp is None or isinstance(ftp, bool) or not FTP_MIN <= ftp <= FTP_MAX:
        raise _bad(f"FTP {ftp!r} is outside {FTP_MIN:g}..{FTP_MAX:g} W",
                   "set the MyWhoosh FTP with `pace mywhoosh profile set --ftp W`")
    build_workout(dsl)  # validates the DSL, raising bad_args
    if dsl.get("sport") != "cycling":
        raise _bad(f"MyWhoosh only runs cycling workouts, not {dsl.get('sport')!r}",
                   "push this session to Garmin with `pace plan push`")
    walker = _Walker(float(ftp))
    walker.walk(dsl["steps"], 0)
    steps = walker.steps
    total = sum(s["Time"] for s in steps)
    if total <= 0:
        raise _bad("the workout has no duration", "give each step a duration or a distance")
    clean_name = ascii_text(name) or "Workout"
    totals = metrics(steps, float(ftp))
    return {
        "Id": workout_id, "Name": clean_name, "Description": ascii_text(description) or clean_name,
        "Mode": "E_Ride", "ERGMode": "E_ON", "IsRecovery": False, "IsIntervals": walker.groups > 0,
        "FTPMode": "E_NoFTP", "IsTT": False, "IsTSS": False, "IsIF": False, "FTPMultiplier": 1,
        "StressPoint": 0, "Time": total, "CustomTagDescription": "", "CategoryId": 1, "SubcategoryId": 0,
        "Type": "E_Custom", "DisplayType": "E_byWatts", "StepCount": len(steps), "IsFavorite": False,
        "CompletedCount": 0, "WorkoutStepsArray": steps,
        "WorkoutSteps": {str(s["Id"]): s for s in steps}, "WorkoutstepsTMap": [],
        "WokoutAssociationId": 0, "AuthorName": "pace", **totals, "IsVODAvailable": False,
        "Environment": "E_Outside", "ScheduledDate": "",
    }
