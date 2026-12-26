"""Suite-wide guards: no test may read or write the real $PACE_HOME/fit (FIT cache and no_rr.json),
nor adopt (move) the real home's data."""

from pathlib import Path

import pytest

from pace import api, config, exercises, fit, initfolder

REAL_PACE_HOME = config.PACE_HOME
_fit_dir = fit.fit_dir


def guarded_fit_dir():
    if config.PACE_HOME == REAL_PACE_HOME:
        raise AssertionError("test reached the real PACE_HOME fit dir: monkeypatch pace.config.PACE_HOME")
    return _fit_dir()


@pytest.fixture(autouse=True)
def _no_real_fit_dir(monkeypatch):
    monkeypatch.setattr(fit, "fit_dir", guarded_fit_dir)


REAL_HOME = Path.home().resolve()
_adopt = initfolder._adopt


def guarded_adopt(home, data_dir):
    if Path(home).resolve() == REAL_HOME:
        raise AssertionError("test reached pace init --adopt on the real home: pass home= inside tmp_path")
    return _adopt(home, data_dir)


@pytest.fixture(autouse=True)
def _no_real_adopt(monkeypatch):
    monkeypatch.setattr(initfolder, "_adopt", guarded_adopt)


@pytest.fixture(autouse=True)
def _no_athlete_folder(monkeypatch):
    """A clone living inside an athlete folder must not change what tests see."""
    monkeypatch.setattr(config, "FOLDER", None)


#: The real get_api, for tests that fake the Garmin class itself (the guard below replaces get_api).
REAL_GET_API = api.get_api


def _no_real_garmin():
    raise AssertionError("test reached the real Garmin client: monkeypatch pace.api.get_api")


@pytest.fixture(autouse=True)
def _no_real_garmin_client(monkeypatch):
    monkeypatch.setattr(api, "get_api", _no_real_garmin)


def _no_real_catalog():
    raise AssertionError("test reached the real exercise catalog: monkeypatch pace.exercises._download")


@pytest.fixture(autouse=True)
def _no_real_exercise_catalog(monkeypatch):
    monkeypatch.setattr(exercises, "_download", _no_real_catalog)
