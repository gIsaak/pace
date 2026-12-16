"""First-party command groups, registered under the `pace.commands` entry point.

A plugin's pyproject.toml names a `Plugin` object; the entry-point name is the plugin's name and its command group:

    [project.entry-points."pace.commands"]
    mywhoosh = "pace_mywhoosh.cli:plugin"

A plugin is refused when:
- its name does not match `^[a-z][a-z0-9-]*$`, is a built-in group or command, or is shared by two entry points
  (which refuses both);
- the entry point is not a `Plugin`;
- `notes` is set but is not a file, or cannot be read as UTF-8 (its text is read once, at load);
- the group help (the app's `help=` or its callback docstring) is empty;
- a group (the root one or a nested one) has `invoke_without_command=True` or a parameter other than `--help`:
  its callback would run outside any declared command;
- `commands` is not a list, or an entry is invalid: not a dict; `name` not starting with "<plugin> "; `plugin`
  set (pace sets it); `help` empty; `write` missing or not a bool, `local_write` or `human_only` not a bool;
  `exportable` true; `args` (argument names upper-cased, in order) or `flags` (option long names) given and
  different from the command's (absent, they are filled from it); a write without `--dry-run`; a command with
  `--dry-run` declared neither write nor local_write;
- an entry is declared twice, declared but not in the app, or a leaf command of the app is not declared.

A plugin that cannot be imported or built is `failed`, one that breaks a rule is `refused`; either way it is left
out and pace runs as if it were not installed. Its status is in `STATUSES` (logged by the root callback with
`--verbose`), and the plugins that attached are in `LOADED`. Both are only ever changed in place, so read them
through this module (`plugins.LOADED`). An attached plugin's callbacks run with their prints sent to stderr, and
a `sys.exit` that did not answer becomes one `internal` envelope (`_guarded`).
"""

import contextlib
import functools
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from importlib.metadata import EntryPoint, entry_points
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any, Literal

import click
import typer
import typer.main

from pace import config, envelope
from pace.envelope import PaceError

_GROUP = "pace.commands"
_NAME = re.compile(r"[a-z][a-z0-9-]*")


@dataclass(frozen=True)
class Plugin:
    """What a plugin's entry point names: its Typer app, a schema entry per command (same keys as the built-in
    ones), extra schema keys, and optional coach notes (e.g. `resources.files("pace_mywhoosh") / "notes.md"`)."""

    app: typer.Typer
    commands: list[dict[str, Any]]
    extra: dict[str, Any] = field(default_factory=dict)
    notes: Traversable | None = None


@dataclass(frozen=True)
class PluginStatus:
    name: str
    status: Literal["loaded", "failed", "refused"]
    error: str | None
    module: str  # the entry point's value, "package.module:attr"


@dataclass(frozen=True)
class Loaded:
    """An attached plugin: its group help (without the `[plugin] ` prefix), its entries, checked and filled, and
    the text of its notes, read once at load (None without notes)."""

    plugin: Plugin
    help: str
    commands: list[dict[str, Any]]
    notes_text: str | None = None


LOADED: dict[str, Loaded] = {}
STATUSES: list[PluginStatus] = []


def installed_not_loaded(name: str) -> bool:
    """The plugin is installed but did not load (its status is `failed` or `refused`)."""
    return any(s.name == name and s.status != "loaded" for s in STATUSES)


class _Refused(Exception):
    """A plugin breaks a rule; the message says which (the first one found)."""


def discover() -> list[EntryPoint]:
    """The installed `pace.commands` entry points; the root conftest replaces it before `pace.cli` is imported."""
    return list(entry_points(group=_GROUP))


def _leaves(cmd: click.Command, path: str) -> dict[str, click.Command]:
    if isinstance(cmd, click.Group):
        return {k: v for name, sub in cmd.commands.items() for k, v in _leaves(sub, f"{path} {name}").items()}
    return {path: cmd}


def _groups(cmd: click.Command, path: str) -> dict[str, click.Group]:
    if not isinstance(cmd, click.Group):
        return {}
    return {path: cmd} | {k: v for name, sub in cmd.commands.items() for k, v in _groups(sub, f"{path} {name}").items()}


def leaf_names(app: typer.Typer, prefix: str) -> set[str]:
    """Every leaf command of `app` as `"<prefix> <path>"`. Walks `get_group`, not `get_command`: the latter
    collapses an app with one command and no callback into that bare command, losing its name."""
    return set(_leaves(typer.main.get_group(app), prefix))


def _long_name(opt: click.Option) -> str:
    return next((o for o in opt.opts if o.startswith("--")), opt.opts[0])


def _entry(name: str, e: Any, leaves: dict[str, click.Command]) -> dict[str, Any]:
    """One declared entry, checked against its built command and filled with every key code may read."""
    if not isinstance(e, dict):
        raise _Refused(f"command entry {e!r} is not a dict")
    if not isinstance(cmd_name := e.get("name"), str) or not cmd_name.startswith(name + " "):
        raise _Refused(f"command name {cmd_name!r} does not start with {name + ' '!r}")
    where = f"command {cmd_name!r}"
    if "plugin" in e:
        raise _Refused(f"{where}: key 'plugin' is set by pace")
    if not isinstance(e.get("help"), str) or not e["help"].strip():
        raise _Refused(f"{where}: help must be a non-empty string")
    if not all(isinstance(e.get(k, False), bool) for k in ("local_write", "human_only")) \
            or not isinstance(e.get("write"), bool):
        raise _Refused(f"{where}: write (required), local_write and human_only must be true or false")
    if e.get("exportable", False) is not False:
        raise _Refused(f"{where}: plugin commands cannot be exportable")
    if (cmd := leaves.get(cmd_name)) is None:
        raise _Refused(f"{where} is declared but not in the plugin's app")
    built = {"args": [p.name.upper() for p in cmd.params if isinstance(p, click.Argument) and p.name],
             "flags": [f for p in cmd.params if isinstance(p, click.Option) and (f := _long_name(p)) != "--help"]}
    for key, value in built.items():
        if key in e and e[key] != value:
            raise _Refused(f"{where}: {key} {e[key]!r} differ from the command's {value!r}")
    if e["write"] and "--dry-run" not in built["flags"]:
        raise _Refused(f"{where}: a write command needs --dry-run")
    if "--dry-run" in built["flags"] and not (e["write"] or e.get("local_write", False)):
        raise _Refused(f"{where}: has --dry-run but is declared neither write nor local_write")
    return {**e, **built, "local_write": e.get("local_write", False), "human_only": e.get("human_only", False),
            "exportable": False}


def _check(name: str, plugin: Any, builtins: set[str]) -> Loaded:
    """Refuse a plugin that breaks a rule; building its click group is part of the check, so a parameter type
    Typer cannot build fails here instead of in every later command."""
    if not isinstance(plugin, Plugin):
        raise _Refused(f"the entry point is a {type(plugin).__name__}, not a pace.plugins.Plugin")
    if name in builtins:
        raise _Refused(f"{name!r} is already a pace command")
    notes_text = None
    if plugin.notes is not None:
        if not plugin.notes.is_file():
            raise _Refused(f"notes file {plugin.notes} does not exist")
        try:
            notes_text = plugin.notes.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as err:
            raise _Refused(f"notes file {plugin.notes} cannot be read as UTF-8: {type(err).__name__}: {err}") from None
    group = typer.main.get_group(plugin.app)  # help is read from here: app.info.help may be a placeholder
    if not (help_ := (group.help or "").strip()):
        raise _Refused("the app has no help (Typer(help=...) or a callback docstring)")
    if not isinstance(plugin.commands, list):
        raise _Refused("commands is not a list")
    for path, g in _groups(group, name).items():  # a group callback runs outside every declared command
        if g.invoke_without_command:
            raise _Refused(f"group {path!r} has invoke_without_command=True: it would run without a declared command")
        if params := [p.name for p in g.params if not (isinstance(p, click.Option) and _long_name(p) == "--help")]:
            raise _Refused(f"group {path!r} takes parameters {params}: a group callback may only take --help")
    leaves = _leaves(group, name)
    commands = [_entry(name, e, leaves) for e in plugin.commands]
    declared = [c["name"] for c in commands]
    if twice := sorted(n for n, k in Counter(declared).items() if k > 1):
        raise _Refused(f"commands declared twice: {twice}")
    if undeclared := sorted(set(leaves) - set(declared)):
        raise _Refused(f"commands in the app but not declared: {undeclared}")
    return Loaded(plugin, help_, commands, notes_text)


def _command_name() -> str:
    """The running command's path below the root (`"demo sub say"`), from click's context."""
    ctx, parts = click.get_current_context(silent=True), []
    while ctx is not None and ctx.parent is not None:
        parts.append(ctx.info_name or "")
        ctx = ctx.parent
    return " ".join(reversed(parts))


def _guarded(fn: Callable[..., Any]) -> Callable[..., Any]:
    """`fn` run with its prints sent to stderr, the envelope still on stdout, and a `sys.exit` that did not
    answer turned into one `internal` envelope. `functools.wraps` keeps the signature Typer builds from."""
    if getattr(fn, "_pace_guarded", False):
        return fn

    @functools.wraps(fn)
    def guarded(*args: Any, **kwargs: Any) -> Any:
        before = envelope.EMITTED
        with envelope.stdout_to_stderr():
            try:
                return fn(*args, **kwargs)
            except SystemExit as exc:  # typer.Exit and click's exceptions are not SystemExit: they pass as before
                if envelope.EMITTED > before:  # the command answered, then exited: keep its code
                    raise typer.Exit(exc.code if isinstance(exc.code, int) else int(exc.code is not None)) from None
                envelope.fail(_command_name(), PaceError(
                    "internal", f"the plugin command exited with code {exc.code!r} without an envelope"))

    guarded._pace_guarded = True  # type: ignore[attr-defined]
    return guarded


def _guard(app: typer.Typer) -> None:
    """Wrap every callback of a plugin's app in `_guarded`, at every level: commands and group callbacks (which
    run before each command below them). Built-in commands are never wrapped."""
    for cmd in app.registered_commands:
        if cmd.callback is not None:
            cmd.callback = _guarded(cmd.callback)
    if app.registered_callback is not None and callable(app.registered_callback.callback):
        app.registered_callback.callback = _guarded(app.registered_callback.callback)
    if callable(app.info.callback):
        app.info.callback = _guarded(app.info.callback)
    for grp in app.registered_groups:
        if callable(grp.callback):
            grp.callback = _guarded(grp.callback)
        if grp.typer_instance is not None:
            _guard(grp.typer_instance)


def load_plugins(app: typer.Typer, eps: Iterable[Any] | None = None) -> None:
    """Attach every valid plugin in `eps` (default: `discover()`) to `app` and record a status per entry point.

    Each plugin's whole pipeline runs with stdout sent to stderr and every exception but Ctrl-C caught, so a
    plugin's import-time print, `sys.exit` or build error can neither end pace nor add to its one envelope.
    Nothing is logged here: `--verbose` is not known yet, so the root callback logs the statuses."""
    if eps is None:
        try:
            eps = discover()
        except Exception as err:  # noqa: BLE001 -- a broken installed package must never end pace
            STATUSES.append(PluginStatus("*", "failed", f"{type(err).__name__}: {err}", _GROUP))
            return
    eps = list(eps)
    if not eps:
        return
    uses = Counter(ep.name for ep in eps)
    values = {n: " and ".join(sorted(e.value for e in eps if e.name == n)) for n, k in uses.items() if k > 1}
    builtins = set(typer.main.get_group(app).commands)  # before any plugin attaches
    for ep in eps:
        status: Literal["loaded", "failed", "refused"] = "loaded"
        error = None
        with contextlib.redirect_stdout(sys.stderr):
            try:
                if not isinstance(ep.name, str) or not _NAME.fullmatch(ep.name):
                    raise _Refused(f"invalid name {ep.name!r}: a lowercase letter, then lowercase letters, digits or '-'")
                if uses[ep.name] > 1:
                    raise _Refused(f"{uses[ep.name]} entry points are named {ep.name!r}: {values[ep.name]}")
                loaded = _check(ep.name, ep.load(), builtins)
                _guard(loaded.plugin.app)
                app.add_typer(loaded.plugin.app, name=ep.name, help="[plugin] " + loaded.help)
                LOADED[ep.name] = loaded
            except KeyboardInterrupt:
                raise
            except _Refused as err:
                status, error = "refused", str(err)
            except BaseException as err:  # noqa: BLE001 -- a broken plugin must never end pace
                status, error = "failed", f"{type(err).__name__}: {err}"
        STATUSES.append(PluginStatus(ep.name, status, error, ep.value))


def _check_name(name: str) -> None:
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise PaceError("internal", f"invalid plugin name {name!r}: a lowercase letter, then lowercase letters, digits or '-'")


def data_dir(name: str) -> Path:
    """$PACE_HOME/plugins/<name>, created (mode 0700) on every call."""
    _check_name(name)
    d = config.PACE_HOME / "plugins" / name
    d.mkdir(parents=True, exist_ok=True)
    d.chmod(0o700)  # mkdir's mode is cut by the umask
    return d


def ensure_gitignore(d: Path) -> None:
    """Write a `.gitignore` of `*` in `d` once, never through a symlink (refused with `internal`)."""
    ignore = d / ".gitignore"
    if ignore.is_symlink():
        raise PaceError("internal", f"refusing to write through a symlink: {ignore}")
    try:
        with open(ignore, "x") as f:
            f.write("*\n")
    except FileExistsError:
        if ignore.is_symlink():  # raced into place after the check
            raise PaceError("internal", f"refusing to write through a symlink: {ignore}") from None


def secrets_dir(name: str) -> Path:
    """<data_dir>/secrets (mode 0700) holding a `.gitignore` of `*`, so a secret there is never committed."""
    d = data_dir(name) / "secrets"
    d.mkdir(exist_ok=True)
    d.chmod(0o700)
    ensure_gitignore(d)
    return d
