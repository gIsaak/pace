"""Chart registry: kind names and default output paths. Imports no matplotlib."""

from datetime import date
from pathlib import Path

from pace import config

KINDS: tuple[str, ...] = ("volume", "plan", "recovery", "sleep", "weight", "intensity", "activity", "power")


def default_out(kind: str, *, start: date | None, end: date | None, metric: str | None = None,
                sport: str | None = None, activity_id: int | None = None) -> Path:
    """$PACE_HOME/charts/<name>.png: volume-<metric>[-<sport>]-<from>-<to>, intensity[-<sport>]-<from>-<to>,
    activity-<id> or <kind>-<from>-<to>; the sport is named unless it is running."""
    if kind == "activity":
        name = f"activity-{activity_id}"
    elif kind == "volume":
        name = f"volume-{metric}{'' if sport in (None, 'running') else f'-{sport}'}-{start}-{end}"
    elif kind == "intensity":
        name = f"intensity{'' if sport in (None, 'running') else f'-{sport}'}-{start}-{end}"
    else:
        name = f"{kind}-{start}-{end}"
    return config.PACE_HOME / "charts" / f"{name}.png"
