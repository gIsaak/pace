"""Garmin's exercise catalog: download, cache, search, the push-time check and `workout exercises`."""

import asyncio
import copy
import json

import pytest
import requests
from typer.testing import CliRunner

from pace import exercises
from pace.cache import Cache
from pace.cli import app
from pace.envelope import PaceError

REAL_DOWNLOAD = exercises._download  # taken before conftest's guard replaces it
runner = CliRunner()

CATALOG = {"PLANK": {"SIDE_PLANK": {"primaryMuscles": ["ABS"], "secondaryMuscles": []}},
           "LUNGE": {"DUMBBELL_REVERSE_LUNGE": {"primaryMuscles": ["QUADS"], "secondaryMuscles": ["GLUTES"]}}}
REVERSE_LUNGE = {"category": "LUNGE", "exercise": "DUMBBELL_REVERSE_LUNGE", "primary_muscles": ["QUADS"],
                 "secondary_muscles": ["GLUTES"]}


@pytest.fixture(autouse=True)
def _tmp_home(tmp_path, monkeypatch):
    monkeypatch.setattr("pace.config.PACE_HOME", tmp_path)
    monkeypatch.setattr("pace.config.CACHE_DB", tmp_path / "cache.db")


@pytest.fixture
def downloads(monkeypatch):
    state = {"catalog": copy.deepcopy(CATALOG), "count": 0, "err": None}

    def download():
        state["count"] += 1
        if state["err"] is not None:
            raise state["err"]
        return copy.deepcopy(state["catalog"])

    monkeypatch.setattr(exercises, "_download", download)
    return state


def _load(**kw):
    return asyncio.run(exercises.load_catalog(**kw))


def _workout(name="PLANK/SIDE_PLANK"):
    return {"name": "S", "sport": "strength", "steps": [{"type": "interval", "exercise": name, "reps": 10}]}


def _check(dsl):
    asyncio.run(exercises.check_exercises(dsl))


def _doc(res):
    assert res.stdout.count("\n") == 1, res.stdout
    return json.loads(res.stdout)


def test_catalog_is_downloaded_once(downloads) -> None:
    assert _load() == CATALOG
    assert _load() == CATALOG and downloads["count"] == 1
    _load(refresh=True)
    assert downloads["count"] == 2


class _Response:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return json.loads(self._body)


@pytest.mark.parametrize("status, body", [
    (200, "<!DOCTYPE html><html></html>"), (200, '{"x": 1}'), (200, '{"categories": {}}'),
    (200, '{"categories": {"PLANK": []}}'), (404, '{"categories": {"PLANK": {"exercises": {}}}}'),
    (200, '{"categories": {"PLANK": {"exercises": {}}}}'),
    (200, '{"categories": {"PLANK": {"exercises": {"SIDE_PLANK": "x"}}}}')])
def test_bad_response_is_network_error_and_not_cached(monkeypatch, status, body) -> None:
    monkeypatch.setattr(exercises, "_download", REAL_DOWNLOAD)
    monkeypatch.setattr(requests, "get", lambda url, timeout: _Response(status, body))
    with pytest.raises(PaceError) as exc:
        _load()
    assert exc.value.code == "network"
    cache = Cache()
    assert cache.stats()["entries"] == 0
    cache.close()


def test_download_reads_categories(monkeypatch) -> None:
    body = json.dumps({"categories": {"PLANK": {"exercises": CATALOG["PLANK"]}}})
    monkeypatch.setattr(requests, "get", lambda url, timeout: _Response(200, body))
    assert REAL_DOWNLOAD() == {"PLANK": CATALOG["PLANK"]}


def test_transport_error_is_network_error(monkeypatch) -> None:
    def get(url, timeout):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(requests, "get", get)
    with pytest.raises(PaceError) as exc:
        REAL_DOWNLOAD()
    assert exc.value.code == "network"


def test_search() -> None:
    assert exercises.search(CATALOG, "reverse lunge") == [REVERSE_LUNGE]
    assert exercises.search(CATALOG, "REVERSE_LUNGE") == [REVERSE_LUNGE]
    assert [r["exercise"] for r in exercises.search(CATALOG, category="plank")] == ["SIDE_PLANK"]
    assert [r["category"] for r in exercises.search(CATALOG)] == ["LUNGE", "PLANK"]


def test_check_refreshes_once_for_a_new_exercise(downloads) -> None:
    _load()
    downloads["catalog"]["PLANK"]["NEW_ONE"] = {"primaryMuscles": [], "secondaryMuscles": []}
    _check(_workout("PLANK/NEW_ONE"))
    assert downloads["count"] == 2


def test_check_refuses_unknown(downloads) -> None:
    with pytest.raises(PaceError) as exc:
        _check(_workout("PLANK/NOPE"))
    assert exc.value.code == "bad_args"
    assert exc.value.message == "steps[0].exercise: unknown exercise 'PLANK/NOPE'"
    assert "pace workout exercises" in (exc.value.hint or "")


def test_check_with_cached_copy_survives_network_failure(downloads) -> None:
    _load()
    downloads["err"] = PaceError("network", "down")
    _check(_workout())
    with pytest.raises(PaceError) as exc:
        _check(_workout("PLANK/NOPE"))
    assert exc.value.code == "bad_args"


def test_check_without_copy_or_network(downloads) -> None:
    downloads["err"] = PaceError("network", "down")
    with pytest.raises(PaceError) as exc:
        _check(_workout())
    assert exc.value.code == "network"


def test_no_exercise_no_download(downloads) -> None:
    _check({"name": "r", "sport": "running", "steps": [{"type": "warmup", "duration": "10m"}]})
    assert downloads["count"] == 0


def test_command_limits_and_filters(downloads) -> None:
    doc = _doc(runner.invoke(app, ["workout", "exercises", "--limit", "1"]))
    assert doc["command"] == "workout exercises" and doc["data"] == [REVERSE_LUNGE] and doc["truncated"] is True
    doc = _doc(runner.invoke(app, ["workout", "exercises", "--search", "plank"]))
    assert len(doc["data"]) == 1 and doc["truncated"] is False and doc["cache"]["hit"] is True
    doc = _doc(runner.invoke(app, ["workout", "exercises", "--category", "NOPE"]))
    assert doc["error"]["code"] == "bad_args" and "LUNGE, PLANK" in doc["error"]["message"]
    before = downloads["count"]
    assert _doc(runner.invoke(app, ["workout", "exercises", "--no-cache"]))["ok"]
    assert downloads["count"] == before + 1


def test_login_drops_the_catalog(downloads, monkeypatch) -> None:
    from pace.commands import auth as auth_cmd

    monkeypatch.setattr(auth_cmd.auth_mod, "init_api", lambda *a, **k: object())
    _load()
    assert runner.invoke(app, ["auth", "login"]).exit_code == 0
    _load()
    assert downloads["count"] == 2
