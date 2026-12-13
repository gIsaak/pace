"""Three-zone power time of rides: seconds below LT1, from LT1 to CP and at or above CP.

Coggan's power floors hold neither LT1 nor CP (methods doc 11), so this split cannot be summed from Garmin's
zone seconds: it is counted from each ride's power samples against the current cycling LT1 power and CP.
One `get_activity_details` call per ride, through the zones fetcher: the same cache rows as `zones estimate`
(60 days for a ride older than a day) and a hard call cap, past which a ride is listed as missing.
"""

from datetime import date
from typing import Any

from pace import cycling as cy
from pace import cyclingzones as cz
from pace.cache import Cache, CacheTracker
from pace.envelope import PaceError

DEFAULT_MAX_CALLS = 20


def thresholds() -> dict[str, int] | None:
    """The current cycling LT1 power and CP in watts; None unless both have a current record with power."""
    cur = cz.current(cz.load())
    three = cz.derive(cur["lt1"], cur["lt2"], hr_max=None)["three_power"]
    return None if three is None else {"lt1_w": three[1]["power_min"], "cp_w": three[2]["power_min"]}


async def ride_bands(rows: list[dict], *, today: date, cache: Cache, tracker: CacheTracker | None, refresh: bool,
                     max_calls: int | None = DEFAULT_MAX_CALLS) -> dict[str, Any]:
    """{"thresholds": {"lt1_w", "cp_w"} | None, "bands": {activity id: {below_lt1, lt1_cp, above_cp}},
    "missing": [activity ids]} for the rides with power among `rows`, newest first so the cap leaves out the
    oldest. Without thresholds nothing is read and every ride is missing. Today's thresholds are applied to
    every ride, whenever it was ridden."""
    from pace.commands import zones as zcmd      # imported late: that module imports the command helpers

    rides = sorted((r for r in rows if cy.is_power_ride(r)), key=lambda r: str(r.get("startTimeLocal") or ""), reverse=True)
    th = thresholds()
    out: dict[str, Any] = {"thresholds": th, "bands": {}, "missing": []}
    if th is None:
        out["missing"] = [r["activityId"] for r in rides]
        return out
    fetcher = zcmd.GarminFetcher(cache, today=today, refresh=refresh, tracker=tracker)
    fetcher.max_calls = max_calls
    for r in rides:
        rid = r["activityId"]
        day = zcmd._row_day(r)
        if day is not None:
            fetcher.learn_day(rid, day)
        try:
            details = await fetcher.details(rid, maxchart=zcmd._maxchart(r))
        except zcmd.Deferred:
            out["missing"].append(rid)
            continue
        except PaceError as err:
            if err.code == "auth_required":
                raise
            if err.code in ("rate_limited", "network"):     # no further calls: the rides left come from the cache or are missing
                fetcher.max_calls = fetcher.calls
            out["missing"].append(rid)
            continue
        bands = cy.power_bands(cy.samples(details), th["lt1_w"], th["cp_w"])
        if bands is None:
            out["missing"].append(rid)
        else:
            out["bands"][rid] = bands
    return out
