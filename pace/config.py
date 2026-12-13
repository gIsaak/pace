"""Paths, environment-derived settings, and user TOML config."""

import os
import tomllib
from functools import cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from pace import folder



def _cwd() -> Path | None:
    try:
        return Path.cwd()
    except OSError:
        return None


PACE_HOME, TOKEN_STORE, FOLDER = folder.resolve(os.environ, _cwd(), Path.home())
CACHE_DB = PACE_HOME / "cache.db"
CONFIG_FILE = PACE_HOME / "config.toml"


def ensure_home() -> None:
    """Create PACE_HOME if missing."""
    PACE_HOME.mkdir(parents=True, exist_ok=True)


class PaceConfig(BaseModel):
    """User-tunable defaults loaded from ~/.pace/config.toml."""

    model_config = ConfigDict(extra="allow")

    cache_ttl_overrides: dict[str, int] = {}
    #: Default of `--sport` on `pace zones`, `pace load` and the charts: running or cycling.
    sport: str = "running"


@cache
def load_config() -> PaceConfig:
    """Read and cache the user config. Missing file -> defaults."""
    if not CONFIG_FILE.exists():
        return PaceConfig()
    try:
        with CONFIG_FILE.open("rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return PaceConfig()
    return PaceConfig.model_validate(data)
