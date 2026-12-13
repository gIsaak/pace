"""Intensity chart: per ISO week, actual time in HR zones 1-5 next to the planned time by session intensity.

For cycling with a current LT1 power and CP the actual bars are the three-zone power time instead (below LT1,
LT1 to CP, at or above CP), counted from the rides' power samples; without them it falls back to HR zones."""

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from pace import cycling as cy
from pace import ridebands
from pace.charts import style
from pace.load import fetch_inputs, week_key
from pace.sports import family

ZONES = (1, 2, 3, 4, 5)
LEVELS = ("easy", "moderate", "hard")
BAND_LABELS = {"below_lt1": "below LT1", "lt1_cp": "LT1 to CP", "above_cp": "CP and above"}
BAND_COLORS = {"below_lt1": "zone2", "lt1_cp": "zone3", "above_cp": "zone5"}
LIGHT = ("zone1", "zone2", "easy")     # fills that take dark text; the others take light text
MIN_LABEL = 0.045                      # a bar part thinner than this share of the axis height gets no label


async def fetch(start: date, end: date, *, today: date, cache: Any, tracker: Any, refresh: bool,
                sport: str = "running", **_: Any) -> dict:
    activities, sessions = await fetch_inputs(start, end, today=today, cache=cache, tracker=tracker, refresh=refresh)
    bands = None
    if sport == "cycling":
        in_range = [a for a in activities if start.isoformat() <= str(a.get("startTimeLocal"))[:10] <= end.isoformat()]
        bands = await ridebands.ride_bands(in_range, today=today, cache=cache, tracker=tracker, refresh=refresh)
    return {"activities": activities, "sessions": sessions, "sport": sport, "bands": bands,
            "range": {"from": start.isoformat(), "to": end.isoformat()}, "today": today.isoformat()}


def _weeks(start: date, end: date) -> list[tuple[str, date]]:
    out: dict[str, date] = {}
    d = start
    while d <= end:
        out.setdefault(week_key(d), d - timedelta(days=d.weekday()))
        d += timedelta(days=1)
    return list(out.items())


def _summary(data: dict) -> dict:
    lo, hi, sport = data["range"]["from"], data["range"]["to"], data["sport"]
    bands = data.get("bands") or {}
    by_power = bool(bands.get("bands"))        # the rides' three-zone power time is known: draw it instead of HR zones
    weeks: dict[str, dict[str, Any]] = {
        key: {"week": key, "start": mon.isoformat(), "zones_s": dict.fromkeys(ZONES, 0.0),
              "bands_s": dict.fromkeys(cy.BAND_KEYS, 0), "bands_missing": 0, "no_power": 0,
              "planned_s": dict.fromkeys(LEVELS, 0.0), "planned_missing": 0}
        for key, mon in _weeks(date.fromisoformat(lo), date.fromisoformat(hi))}
    for a in data["activities"]:
        day = (a.get("startTimeLocal") or "")[:10]
        if not lo <= day <= hi or (sport != "all" and family(a.get("activityType")) != sport):
            continue
        w = weeks[week_key(date.fromisoformat(day))]
        for z in ZONES:
            w["zones_s"][z] += a.get(f"hrTimeInZone_{z}") or 0
        if by_power:
            got = bands["bands"].get(a.get("activityId"))
            for k in cy.BAND_KEYS:
                w["bands_s"][k] += got[k] if got else 0
            w["bands_missing"] += int(got is None and cy.is_power_ride(a))
            w["no_power"] += int(not cy.is_power_ride(a))
    for s in data["sessions"]:
        if not lo <= s["date"] <= hi or s.get("status") == "skipped" or s.get("intensity") not in LEVELS:
            continue
        if sport != "all" and s.get("sport") != sport:
            continue
        w = weeks[week_key(date.fromisoformat(s["date"]))]
        duration = (s.get("target") or {}).get("duration_s")
        if duration is None:
            w["planned_missing"] += 1
        else:
            w["planned_s"][s["intensity"]] += duration
    rows = []
    for w in weeks.values():
        total = sum(w["zones_s"].values())
        row = {"week": w["week"], "start": w["start"], "zones_s": [round(w["zones_s"][z]) for z in ZONES],
               "planned_s": {k: round(v) for k, v in w["planned_s"].items()},
               "planned_missing": w["planned_missing"],
               "low_share": round((w["zones_s"][1] + w["zones_s"][2]) / total, 2) if total else None}
        row["zones_share"] = [round(w["zones_s"][z] / total, 2) for z in ZONES] if total else None
        if by_power:
            ptotal = sum(w["bands_s"].values())
            row.update(power_bands_s=dict(w["bands_s"]), power_bands_missing=w["bands_missing"], rides_without_power=w["no_power"],
                       power_bands_share={k: round(v / ptotal, 2) for k, v in w["bands_s"].items()} if ptotal else None,
                       low_share=round(w["bands_s"]["below_lt1"] / ptotal, 2) if ptotal else None)
        rows.append(row)
    empty = not any(sum(r["zones_s"]) or sum(r["planned_s"].values()) or r["planned_missing"] for r in rows)
    out = {"sport": sport, "measure": "power" if by_power else "hr", "weeks": rows, "empty": empty}
    if by_power:
        out["power_thresholds"] = bands["thresholds"]
    return out


def render(data: dict, out: Path, **_: Any) -> dict:
    """data = {activities, sessions (both from fetch_inputs), sport, range, today}."""
    summary = _summary(data)
    fig, ax = style.figure()
    by_power = summary["measure"] == "power"
    if by_power:
        th = summary["power_thresholds"]
        ax.set_title(f"Weekly intensity: power time (LT1 {th['lt1_w']} W, CP {th['cp_w']} W) and plan (hours)")
    else:
        ax.set_title("Weekly intensity: HR zones and plan (hours)")
    if summary["empty"]:
        ax.set_yticks([])
        ax.set_xticks([])
        style.empty_note(ax)
        style.save(fig, out)
        return summary

    weeks = summary["weeks"]
    xs = list(range(len(weeks)))
    width = 0.38
    handles = []
    bottoms = [0.0] * len(weeks)
    if by_power:
        stacks = [([w["power_bands_s"][k] / 3600 for w in weeks], BAND_COLORS[k], BAND_LABELS[k]) for k in cy.BAND_KEYS]
    else:
        stacks = [([w["zones_s"][i] / 3600 for w in weeks], f"zone{z}", f"zone {z}") for i, z in enumerate(ZONES)]
    parts: list[tuple[float, float, float, str]] = []          # (x, bottom, height, fill) of every bar part, for its share label
    for heights, color, label in stacks:
        handles.append(ax.bar([x - width / 2 for x in xs], heights, width, bottom=bottoms,
                              color=style.COLORS[color], label=label, edgecolor=style.COLORS["surface"],
                              linewidth=0.5))
        parts += [(x - width / 2, b, h, color) for x, b, h in zip(xs, bottoms, heights, strict=True)]
        bottoms = [b + h for b, h in zip(bottoms, heights, strict=True)]
    if by_power:
        for x, w, b in zip(xs, weeks, bottoms, strict=True):
            left_out = w["power_bands_missing"] + w["rides_without_power"]
            if left_out:
                ax.annotate(f"+{left_out} not counted", (x - width / 2, b), xytext=(0, 3), textcoords="offset points",
                            ha="center", fontsize=8, color=style.COLORS["muted"])
    top = max(bottoms)
    pbottoms = [0.0] * len(weeks)
    for level in LEVELS:
        heights = [w["planned_s"][level] / 3600 for w in weeks]
        handles.append(ax.bar([x + width / 2 for x in xs], heights, width, bottom=pbottoms,
                              color=style.COLORS[level], label=f"plan {level}", edgecolor=style.COLORS["surface"],
                              linewidth=0.5))
        parts += [(x + width / 2, b, h, level) for x, b, h in zip(xs, pbottoms, heights, strict=True)]
        pbottoms = [b + h for b, h in zip(pbottoms, heights, strict=True)]
    top = max(top, max(pbottoms))
    for x, w, b in zip(xs, weeks, pbottoms, strict=True):
        if w["planned_missing"]:
            ax.annotate(f"+{w['planned_missing']} no duration", (x + width / 2, b), xytext=(0, 3),
                        textcoords="offset points", ha="center", fontsize=8, color=style.COLORS["muted"])
    ax.set_ylim(0, (top or 1) * 1.2)
    totals = {x - width / 2: b for x, b in zip(xs, bottoms, strict=True)} | {x + width / 2: b for x, b in zip(xs, pbottoms, strict=True)}
    for x, bottom, height, fill in parts:       # each part's share of its own bar
        if height >= MIN_LABEL * (top or 1) * 1.2:
            ax.text(x, bottom + height / 2, f"{height / totals[x]:.0%}", ha="center", va="center", fontsize=7,
                    color=style.COLORS["text" if fill in LIGHT else "surface"])
    ax.set_xticks(xs, [w["start"][5:] for w in weeks])
    ax.tick_params(axis="x", length=0)
    ax.set_xlabel("week starting (left: actual, right: planned)")
    ax.set_ylabel("hours")
    fig.legend(handles=handles, loc="outside upper right", ncols=4, fontsize=8)
    style.save(fig, out)
    return summary
