"""Garmin's strength exercise catalog: the names a workout step's `exercise` may use.

The catalog is public JSON that needs no login and is not documented. It is cached with no
practical expiry: `pace auth login` drops it, and a push that names an unknown exercise
downloads it again once before refusing.
"""

import asyncio
from typing import Any

import requests

from pace.cache import Cache, CacheTracker
from pace.envelope import PaceError
from pace.workout import exercise_refs

URL = "https://connect.garmin.com/web-data/exercises/Exercises.json"
CACHE_KEY = "exercise_catalog:"
TTL_S = 100 * 365 * 86400
_TIMEOUT_S = 30


def _bad_download(why: str) -> PaceError:
    return PaceError("network", f"exercise catalog: {why}")


def _download() -> dict[str, dict]:
    """{category: {exercise: {"primaryMuscles": [...], "secondaryMuscles": [...]}}} from Garmin."""
    try:
        response = requests.get(URL, timeout=_TIMEOUT_S)
        if response.status_code != 200:
            raise _bad_download(f"HTTP {response.status_code}")
        categories = response.json()["categories"]
        catalog = {name: entry["exercises"] for name, entry in categories.items()}
    except requests.RequestException as err:
        raise _bad_download(str(err)) from err
    except (ValueError, KeyError, TypeError, AttributeError) as err:
        raise _bad_download("unexpected response") from err
    if not (all(isinstance(v, dict) and all(isinstance(m, dict) for m in v.values()) for v in catalog.values())
            and any(catalog.values())):
        raise _bad_download("unexpected response")  # never cache it over a good copy
    return catalog


async def load_catalog(*, refresh: bool = False, tracker: CacheTracker | None = None) -> dict[str, dict]:
    """The cached catalog, downloaded when there is none or on `refresh`. A failed download caches nothing."""
    async def fetch() -> Any:
        return await asyncio.to_thread(_download)

    cache = Cache()
    try:
        catalog, hit, age = await cache.get_or_fetch(CACHE_KEY, fetch, ttl=TTL_S, refresh=refresh)
    finally:
        cache.close()
    if tracker is not None:
        tracker.add(hit, age)
    return catalog


def _words(text: str) -> str:
    return text.lower().replace("_", " ")


def search(catalog: dict[str, dict], text: str | None = None, category: str | None = None) -> list[dict[str, Any]]:
    """Rows sorted by (category, exercise); every word of `text` must appear in "<category> <exercise>"."""
    words = _words(text or "").split()
    rows = []
    for cat in sorted(catalog):
        if category is not None and cat.lower() != category.lower():
            continue
        for name in sorted(catalog[cat]):
            if all(w in _words(f"{cat} {name}") for w in words):
                muscles = catalog[cat][name] or {}
                rows.append({"category": cat, "exercise": name,
                             "primary_muscles": muscles.get("primaryMuscles") or [],
                             "secondary_muscles": muscles.get("secondaryMuscles") or []})
    return rows


def _unknown(catalog: dict[str, dict], refs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    out = []
    for path, ref in refs:
        category, name = ref.split("/")
        if name not in catalog.get(category, {}):
            out.append((path, ref))
    return out


async def check_exercises(dsl: dict) -> None:
    """Refuse a workout naming an exercise Garmin's catalog lacks. No network for a workout without exercises.

    `dsl` must have passed `build_workout`.
    """
    refs = exercise_refs(dsl)
    if not refs:
        return
    unknown = _unknown(await load_catalog(), refs)
    if unknown:
        try:
            unknown = _unknown(await load_catalog(refresh=True), refs)
        except PaceError:
            pass  # offline: the cached copy stands
    if unknown:
        path, ref = unknown[0]
        raise PaceError("bad_args", f"{path}: unknown exercise {ref!r}",
                        hint="Search the catalog: pace workout exercises --search <words>")
