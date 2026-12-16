"""The MyWhoosh plugin: a first-party pace plugin (see docs/PLUGINS.md)."""

import shlex
from pathlib import Path

from pace import config, plugins

NAME = "mywhoosh"


def data_dir() -> Path:
    """The plugin's data folder (`$PACE_HOME/plugins/mywhoosh`), with a `.gitignore` of `*` written once."""
    d = plugins.data_dir(NAME)
    ignore = d / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    return d


def login_command() -> str:
    """The login command as the user types it, in the athlete folder when there is one."""
    if config.FOLDER:
        return f"`cd {shlex.quote(str(config.FOLDER))} && pace mywhoosh login`"
    return "`pace mywhoosh login`"


def login_hint() -> str:
    return f"Ask the user to run {login_command()} in their own terminal. Do not run it yourself."
