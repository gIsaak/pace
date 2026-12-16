"""Guards for every plugin test: nothing reaches the real home, Garmin, MyWhoosh or a sleep."""

import importlib
import pkgutil
import sys

import pytest
from mywhoosh_fakes import FakeHttp

import pace_mywhoosh
from pace import api, config


@pytest.fixture(autouse=True)
def _isolated_home(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "PACE_HOME", tmp_path / ".pace")
    monkeypatch.setattr(config, "CACHE_DB", tmp_path / ".pace" / "cache.db")
    monkeypatch.setattr(config, "FOLDER", None)


def _no_real_garmin():
    raise AssertionError("test reached the real Garmin client: monkeypatch pace.api.get_api")


@pytest.fixture(autouse=True)
def _no_real_garmin_client(monkeypatch):
    monkeypatch.setattr(api, "get_api", _no_real_garmin)


@pytest.fixture(autouse=True)
def http(monkeypatch) -> FakeHttp:
    """The fake transport: unrouted calls raise. Tests add routes on it."""
    fake = FakeHttp()
    monkeypatch.setattr("pace_mywhoosh.http.send", fake)
    return fake


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """Every module-level `_sleep` of the plugin becomes a no-op (modules not imported yet are imported first)."""
    for info in pkgutil.walk_packages(pace_mywhoosh.__path__, "pace_mywhoosh."):
        importlib.import_module(info.name)
    for name, module in list(sys.modules.items()):
        if name.startswith("pace_mywhoosh") and hasattr(module, "_sleep"):
            monkeypatch.setattr(module, "_sleep", lambda *_a, **_k: None)
