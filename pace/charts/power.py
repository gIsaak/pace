"""Power chart: the best mean power per duration over the range (Garmin's power curve of each ride) with the
critical-power model of the current cycling LT2 record."""

from datetime import date
from pathlib import Path
from typing import Any

from pace import cycling as cy
from pace import cyclingzones as cz
from pace.charts import style
from pace.commands._helpers import cached_call

DURATIONS = (1, 2, 5, 10, 20, 30, 60, 120, 300, 600, 1200, 1800, 3600, 7200, 18000)   # Garmin's `maxAvgPower_N`
MODEL_S = (120, 1800)        # the model is drawn a little beyond the 2-15 min it is fitted on (methods doc 2)
TICKS = ((1, "1 s"), (5, "5 s"), (30, "30 s"), (60, "1 min"), (300, "5 min"), (1200, "20 min"), (3600, "1 h"), (18000, "5 h"))
_LIST_TTL = 600


async def fetch(start: date, end: date, *, today: date, cache: Any, tracker: Any, refresh: bool, **_: Any) -> dict:
    """The rides with power in the range (one cached list call) and the current LT2 record with the stored efforts."""
    rows: list[dict] = []
    if start <= today:
        got = await cached_call("get_activities_by_date", start.isoformat(), min(end, today).isoformat(), None,
                                cache=cache, ttl=_LIST_TTL, tracker=tracker, refresh=refresh)
        rows = [r for r in got or [] if r.get("activityId") is not None and cy.is_power_ride(r)]
    data = cz.load()
    return {"rides": rows, "record": cz.current(data)["lt2"], "efforts": data["efforts"],
            "range": {"from": start.isoformat(), "to": end.isoformat()}, "today": today.isoformat()}


def _summary(data: dict) -> dict:
    curve = []
    for n in DURATIONS:
        best = max((r for r in data["rides"] if isinstance(r.get(f"maxAvgPower_{n}"), (int, float))),
                   key=lambda r: r[f"maxAvgPower_{n}"], default=None)
        if best is not None:
            curve.append({"duration_s": n, "power_w": round(best[f"maxAvgPower_{n}"]), "activity_id": best["activityId"],
                          "date": str(best.get("startTimeLocal") or "")[:10]})
    rec = data["record"] or {}
    lo, hi = data["range"]["from"], data["range"]["to"]
    efforts = [e for e in data["efforts"] if lo <= str(e.get("date")) <= hi]
    return {"rides": len(data["rides"]), "curve": curve, "cp_w": rec.get("cp_w"), "w_prime_j": rec.get("w_prime_j"),
            "record": {k: rec.get(k) for k in ("id", "date", "source", "method", "confidence")} if rec else None,
            "efforts": efforts, "empty": not curve}


def render(data: dict, out: Path, **_: Any) -> dict:
    """data = {rides: list rows with `maxAvgPower_N`, record: the current LT2 record or None, efforts, range, today}."""
    summary = _summary(data)
    fig, ax = style.figure()
    span = f"{data['range']['from']} to {data['range']['to']}"
    ax.set_title(f"Best power by duration, {span} ({summary['rides']} rides)")
    if summary["empty"]:
        ax.set_yticks([])
        ax.set_xticks([])
        style.empty_note(ax)
        style.save(fig, out)
        return summary

    ax.set_xscale("log")
    xs = [p["duration_s"] for p in summary["curve"]]
    handles: list[Any] = list(ax.plot(xs, [p["power_w"] for p in summary["curve"]], color=style.COLORS["actual"],
                                      marker="o", markersize=4, label="best mean power"))
    cp, w_prime = summary["cp_w"], summary["w_prime_j"]
    if cp is not None:
        ax.axhline(cp, color=style.COLORS["muted"], linewidth=0.8, linestyle=":", zorder=1)
        ax.annotate(f"CP {round(cp)} W", (xs[-1], cp), xytext=(0, 3), textcoords="offset points", ha="right",
                    fontsize=9, color=style.COLORS["muted"])
        if w_prime is not None:
            ts = list(range(MODEL_S[0], MODEL_S[1] + 1, 30))
            handles += ax.plot(ts, [cp + w_prime / t for t in ts], color=style.COLORS["line"], linestyle=(0, (3, 2)),
                               label="critical-power model")
    if summary["efforts"]:
        handles.append(ax.scatter([e["duration_s"] for e in summary["efforts"]], [e["power_w"] for e in summary["efforts"]],
                                  color=style.COLORS["line"], zorder=3, label="declared maximal effort"))
    ticks = [(t, label) for t, label in TICKS if xs[0] <= t <= xs[-1]]
    ax.set_xticks([t for t, _ in ticks], [label for _, label in ticks])
    ax.minorticks_off()
    ax.set_xlabel("duration")
    ax.set_ylabel("W")
    ax.set_ylim(bottom=0)
    fig.legend(handles=handles, loc="outside upper right", ncols=len(handles))
    style.save(fig, out)
    return summary
