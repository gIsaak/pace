"""Fake entry points and a demo plugin for the loader tests."""

import contextlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import typer

import pace.cli
import pace.exporter
from pace import plugins
from pace.plugins import Plugin
from pace.writes import DRY_RUN_OPT


@dataclass(frozen=True)
class FakeEP:
    """Stands in for an `importlib.metadata.EntryPoint`: `.load()` calls `load`, so a test can return an object,
    raise or print."""

    name: str
    load: Callable[[], Any]
    value: str = "fake.mod:plugin"


def demo_plugin(*, notes: Path | None = None, help: str = "Demo plugin.", extra: dict | None = None) -> Plugin:
    """A `demo` group with a read (`demo show ID`) and a write (`demo push --dry-run`); its entries leave `args`
    and `flags` for the loader to fill."""
    app = typer.Typer(help=help, rich_markup_mode=None)

    @app.command("show")
    def show(id: str) -> None:
        """Show one item."""

    @app.command("push")
    def push(dry_run: bool = DRY_RUN_OPT) -> None:
        """Push one item."""

    commands = [{"name": "demo show", "help": "Show one item.", "write": False},
                {"name": "demo push", "help": "Push one item.", "write": True}]
    return Plugin(app=app, commands=commands, extra=extra or {}, notes=notes)


@contextlib.contextmanager
def attached(*eps: Any) -> Iterator[None]:
    """Load `eps` onto the real `pace.cli.app`; on exit put back its groups, the registry and the exporter's
    cached click tree, so no later test sees the plugin."""
    app = pace.cli.app
    groups, loaded, statuses = list(app.registered_groups), dict(plugins.LOADED), list(plugins.STATUSES)
    try:
        plugins.load_plugins(app, eps)
        yield
    finally:
        app.registered_groups[:] = groups
        plugins.LOADED.clear()
        plugins.LOADED.update(loaded)
        plugins.STATUSES.clear()
        plugins.STATUSES.extend(statuses)
        if clear := getattr(pace.exporter._root, "cache_clear", None):
            clear()
