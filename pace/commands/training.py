"""Training commands: generated from pace.spec.REGISTRY, plus the hand-written `lactate-threshold`."""

from datetime import date
from typing import Any

from pace.cache import Cache, CacheTracker, ttl_for_day
from pace.commands._helpers import cached_call
from pace.config import load_config
from pace.dates import resolve_range
from pace.envelope import PaceError, Result, fail, run
from pace.factory import MAX_DAYS, NO_CACHE_OPT, RAW_OPT, SPAN_DAYS_OPT, SPAN_FROM_OPT, SPAN_TO_OPT, build_group
from pace.spec import TTL_TRAINING

app = build_group("training")

COMMAND = "training lactate-threshold"
#: Garmin stores the lactate-threshold speed in units of 10 m/s (0.35 = 3.5 m/s = 4:46/km). Inferred from one
#: account (the watch showed the same pace), not documented: a converted speed outside SANE_MPS is dropped as suspect.
LT_SPEED_FACTOR = 10.0
SANE_MPS = (1.5, 7.0)
#: The library's latest read raises TypeError when Garmin answers 204 (no LT yet), which pace reports as bad_args,
#: so the latest mode reads the two endpoints itself; the range mode survives an empty answer and uses the library.
LATEST_LT_PATH = "/biometric-service/biometric/latestLactateThreshold"
LATEST_POWER_PATH = "/biometric-service/biometric/powerToWeight/latest/{day}?sport=Running"
LT_HELP = ("Garmin's running lactate threshold (the watch's auto-detected or set LT, an LT2-type marker): HR, pace "
           "and running FTP. Latest by default; with --from/--to/--days one row per day a value was set. Garmin's "
           "estimate, not one of pace's zones records.")


def _num(v: Any) -> int | float | None:
    """A positive number (0 and below are Garmin's 'none'), ints kept as ints; anything else None."""
    if isinstance(v, bool) or not isinstance(v, int | float) or v <= 0:
        return None
    return int(v) if float(v).is_integer() else v


def _day(v: Any) -> str | None:
    return v[:10] if isinstance(v, str) and len(v) >= 10 else None


def speed_fields(raw: Any) -> dict[str, Any]:
    """Garmin's stored LT speed (10 m/s units) as {speed_mps, pace_s_per_km, pace}; pace from the unrounded speed.
    A missing value gives nulls; one outside SANE_MPS gives nulls plus speed_suspect (the raw value)."""
    out: dict[str, Any] = {"pace_s_per_km": None, "pace": None, "speed_mps": None}
    raw = _num(raw)
    if raw is None:
        return out
    mps = raw * LT_SPEED_FACTOR
    if not SANE_MPS[0] <= mps <= SANE_MPS[1]:
        return {**out, "speed_suspect": raw}
    s = round(1000 / mps)
    return {"pace_s_per_km": s, "pace": f"{s // 60}:{s % 60:02d}/km", "speed_mps": round(mps, 3)}


def latest_row(lt: Any, power: Any) -> dict[str, Any]:
    """The latest LT answer (a list of near-identical dicts, HR and speed possibly in different ones; Garmin once
    spelled HR `hearRate`) and the running power-to-weight answer (a dict or a one-item list) as one flat row."""
    entries = [e for e in (lt if isinstance(lt, list) else [lt]) if isinstance(e, dict)]
    pick = lambda *keys: next((e[k] for e in entries for k in keys if _num(e.get(k)) is not None), None)  # noqa: E731
    speed_entry = next((e for e in entries if _num(e.get("speed")) is not None), entries[0] if entries else {})
    pw = power[0] if isinstance(power, list) and power else power
    pw = pw if isinstance(pw, dict) else {}
    ptw = _num(pw.get("powerToWeight"))
    row = {
        "date": _day(speed_entry.get("calendarDate")),
        "hr": _num(pick("heartRate", "hearRate")),
        **speed_fields(speed_entry.get("speed")),
        "run_ftp_w": _num(pw.get("functionalThresholdPower")),
        "run_ftp_date": _day(pw.get("calendarDate")),
        "power_to_weight": round(ptw, 2) if ptw else None,
        "weight_kg": _num(pw.get("weight")),
    }
    hrc = _num(pick("heartRateCycling"))
    if hrc is not None:
        row["hr_cycling"] = hrc
    return row


def range_rows(raw: Any) -> list[dict[str, Any]]:
    """The library's range payload {speed, heart_rate, power} (each a list of {from, value}) as rows by day, oldest
    first. A day where one series has no entry has null there. The first row can be a value set before the range."""
    raw = raw if isinstance(raw, dict) else {}
    by_day: dict[str, dict[str, Any]] = {}
    for key in ("heart_rate", "speed", "power"):
        series = raw.get(key)
        for entry in series if isinstance(series, list) else []:
            day = _day(entry.get("from")) if isinstance(entry, dict) else None
            if day is None:
                continue
            row = by_day.setdefault(day, {"date": day, "hr": None, "pace_s_per_km": None, "pace": None,
                                          "speed_mps": None, "run_ftp_w": None})
            if key == "speed":
                row.update(speed_fields(entry.get("value")))
            else:
                row["hr" if key == "heart_rate" else "run_ftp_w"] = _num(entry.get("value"))
    return [by_day[d] for d in sorted(by_day)]


def resolve_span(from_: str | None, to: str | None, days: int | None) -> tuple[date, date] | None:
    """A span command's --from/--to/--days as factory.build_command reads them: None without any of them."""
    if from_ is None and to is None and days is None:
        return None
    span = resolve_range(from_, to or "today", days if days is not None else 1)
    if (span[1] - span[0]).days + 1 > MAX_DAYS:
        raise PaceError("bad_args", f"Range too long ({(span[1] - span[0]).days + 1} days); max {MAX_DAYS}.")
    return span


@app.command("lactate-threshold", help=LT_HELP)
def lactate_threshold(from_: str | None = SPAN_FROM_OPT, to: str | None = SPAN_TO_OPT,
                      days: int | None = SPAN_DAYS_OPT, raw: bool = RAW_OPT,
                      no_cache: bool = NO_CACHE_OPT) -> None:
    try:
        span = resolve_span(from_, to, days)
    except PaceError as err:
        fail(COMMAND, err)
    args = {"from": span[0].isoformat() if span else None, "to": span[1].isoformat() if span else None, "raw": raw}
    ttl = load_config().cache_ttl_overrides.get("training.lactate-threshold", TTL_TRAINING)

    async def work() -> Result:
        cache = Cache()
        tracker = CacheTracker()
        call = lambda *a, ttl=ttl, **kw: cached_call(*a, cache=cache, ttl=ttl, tracker=tracker,  # noqa: E731
                                                     refresh=no_cache, **kw)
        try:
            if span is None:
                lt = await call("connectapi", LATEST_LT_PATH)
                power = await call("connectapi", LATEST_POWER_PATH.format(day=date.today().isoformat()))
                data: Any = {"lactate_threshold": lt, "power": power}
                shaped: Any = latest_row(lt, power)
            else:
                data = await call("get_lactate_threshold", ttl=ttl_for_day(span[1], ttl), latest=False,
                                  start_date=span[0].isoformat(), end_date=span[1].isoformat(), aggregation="daily")
                shaped = range_rows(data)
        finally:
            cache.close()
        return Result(data if raw else shaped, tracker.report())

    run(COMMAND, args, work)
