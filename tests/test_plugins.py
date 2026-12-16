"""The plugin loader: what attaches, what is refused or failed and why, and that no plugin can break the one
JSON envelope on stdout."""

import dataclasses
import json
import shutil
import subprocess
import sys
from importlib.metadata import entry_points

import pytest
import typer
from typer.main import get_command
from typer.testing import CliRunner

import pace.cli
from pace import config, envelope, plugins
from pace.plugins import Plugin, load_plugins
from tests.plugin_fakes import FakeEP, attached, demo_plugin

KEYS = {"name", "help", "args", "flags", "write", "local_write", "human_only", "exportable"}


@pytest.fixture(autouse=True)
def _clean_registry():
    plugins.LOADED.clear()
    plugins.STATUSES.clear()
    yield
    plugins.LOADED.clear()
    plugins.STATUSES.clear()


def _root() -> typer.Typer:
    """A small stand-in for `pace.cli.app`: one group and one top-level command."""
    root = typer.Typer(rich_markup_mode=None)
    activity = typer.Typer()

    @activity.command("list")
    def list_() -> None:
        """List."""

    @root.command("schema")
    def schema() -> None:
        """Schema."""

    root.add_typer(activity, name="activity")
    return root


def _load(*eps: FakeEP) -> typer.Typer:
    root = _root()
    load_plugins(root, eps)
    return root


def _status(name: str = "demo") -> plugins.PluginStatus:
    [status] = [s for s in plugins.STATUSES if s.name == name]
    return status


def _raise(exc: BaseException):
    def load():
        raise exc
    return load


def test_loaded_plugin_attaches() -> None:
    root = _load(FakeEP("demo", demo_plugin))
    assert _status() == plugins.PluginStatus("demo", "loaded", None, "fake.mod:plugin")
    group = get_command(root).commands["demo"]
    assert group.help == "[plugin] Demo plugin."
    entries = {c["name"]: c for c in plugins.LOADED["demo"].commands}
    assert all(set(c) == KEYS for c in entries.values())
    assert entries["demo show"]["args"] == ["ID"] and entries["demo show"]["flags"] == []
    assert entries["demo push"]["flags"] == ["--dry-run"] and entries["demo push"]["args"] == []
    assert not any(c["exportable"] or c["local_write"] or c["human_only"] for c in entries.values())


def _with_app(app: typer.Typer, commands: list[dict]) -> Plugin:
    return Plugin(app=app, commands=commands)


def _two_command_app(**kw) -> typer.Typer:
    app = typer.Typer(rich_markup_mode=None, **kw)
    app.command("show")(lambda: None)
    app.command("list")(lambda: None)
    return app


TWO = [{"name": "demo show", "help": "Show.", "write": False}, {"name": "demo list", "help": "List.", "write": False}]


def test_help_from_callback_docstring() -> None:
    app = _two_command_app()

    @app.callback()
    def cb() -> None:
        """Doc help."""

    root = _load(FakeEP("demo", lambda: _with_app(app, TWO)))
    assert _status().status == "loaded"
    assert plugins.LOADED["demo"].help == "Doc help."
    assert get_command(root).commands["demo"].help == "[plugin] Doc help."


def test_missing_help_refused() -> None:
    _load(FakeEP("demo", lambda: _with_app(_two_command_app(), TWO)))
    status = _status()
    assert status.status == "refused" and "help" in status.error
    assert "Default" not in status.error


def test_import_error_is_failed() -> None:
    _load(FakeEP("demo", _raise(ImportError("no module named demo"))))
    status = _status()
    assert status.status == "failed" and status.error.startswith("ImportError")
    assert not plugins.LOADED


def test_system_exit_is_failed() -> None:
    _load(FakeEP("demo", _raise(SystemExit(3))))
    status = _status()
    assert status.status == "failed" and status.error.startswith("SystemExit")


def test_unbuildable_plugin_is_failed() -> None:
    app = _two_command_app(help="Demo.")

    @app.command("c")
    def c(v: object) -> None:
        """Takes a type Typer cannot build."""

    commands = TWO + [{"name": "demo c", "help": "C.", "write": False}]
    root = _load(FakeEP("demo", lambda: _with_app(app, commands)))
    assert _status().status == "failed"
    assert "demo" not in get_command(root).commands


def test_keyboard_interrupt_propagates() -> None:
    with pytest.raises(KeyboardInterrupt):
        _load(FakeEP("demo", _raise(KeyboardInterrupt())))


def test_import_print_goes_to_stderr(capsys) -> None:
    def load():
        print("hi")
        return demo_plugin()

    _load(FakeEP("demo", load))
    out, err = capsys.readouterr()
    assert "hi" in err and out == ""
    assert _status().status == "loaded"


def test_bare_typer_refused() -> None:
    _load(FakeEP("demo", typer.Typer))
    status = _status()
    assert status.status == "refused" and "Plugin" in status.error


@pytest.mark.parametrize("name", ["activity", "schema"])
def test_builtin_name_refused(name) -> None:
    root = _load(FakeEP(name, demo_plugin))
    assert _status(name).status == "refused"
    assert not plugins.LOADED
    assert len(root.registered_groups) == 1


def test_duplicate_name_error_names_both_modules() -> None:
    _load(FakeEP("demo", demo_plugin), FakeEP("demo", demo_plugin, value="other.mod:plugin"))
    for st in plugins.STATUSES:
        assert "fake.mod:plugin" in st.error and "other.mod:plugin" in st.error


def test_discover_failure_is_one_failed_status(monkeypatch) -> None:
    def boom():
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")
    monkeypatch.setattr(plugins, "discover", boom)
    root = _root()
    load_plugins(root)
    [st] = plugins.STATUSES
    assert (st.name, st.status, st.module) == ("*", "failed", "pace.commands")
    assert st.error.startswith("UnicodeDecodeError: ")
    assert not plugins.LOADED and len(root.registered_groups) == 1


def test_duplicate_name_refuses_both() -> None:
    root = _load(FakeEP("demo", demo_plugin), FakeEP("demo", demo_plugin, value="other.mod:plugin"))
    assert [s.status for s in plugins.STATUSES] == ["refused", "refused"]
    assert [s.module for s in plugins.STATUSES] == ["fake.mod:plugin", "other.mod:plugin"]
    assert not plugins.LOADED and "demo" not in get_command(root).commands


@pytest.mark.parametrize("name", ["Demo", "de mo", "../x", ""])
def test_invalid_name_refused(name) -> None:
    _load(FakeEP(name, demo_plugin))
    assert _status(name).status == "refused"
    assert not plugins.LOADED


@pytest.mark.parametrize(("change", "reason"), [
    pytest.param(lambda cs: cs + [{"name": "demo gone", "help": "Gone.", "write": False}], "'demo gone' is declared",
                 id="declared-not-in-app"),
    pytest.param(lambda cs: [c for c in cs if c["name"] != "demo push"], "not declared: ['demo push']",
                 id="app-not-declared"),
])
def test_declared_mismatch_refused(change, reason) -> None:
    plugin = demo_plugin()
    _load(FakeEP("demo", lambda: dataclasses.replace(plugin, commands=change(plugin.commands))))
    status = _status()
    assert status.status == "refused" and reason in status.error
    assert not plugins.LOADED


def _show(**kw):
    """The demo commands with `demo show`'s entry changed by `kw` (a None value drops the key)."""
    show = {"name": "demo show", "help": "Show one item.", "write": False} | kw
    return [{k: v for k, v in show.items() if v is not None}, {"name": "demo push", "help": "Push.", "write": True}]


def _show_dry_read():
    """`demo push` declared a plain read although its command has --dry-run."""
    return [{"name": "demo show", "help": "Show.", "write": False}, {"name": "demo push", "help": "Push.", "write": False}]


@pytest.mark.parametrize(("commands", "reason"), [
    pytest.param(None, "not a list", id="not-list"),
    pytest.param(["demo show", {"name": "demo push", "help": "Push.", "write": True}], "not a dict", id="entry-str"),
    pytest.param(_show(help=None), "help", id="no-help"),
    pytest.param(_show(help=" "), "help", id="blank-help"),
    pytest.param(_show(write="no"), "true or false", id="write-not-bool"),
    pytest.param(_show(local_write="yes"), "true or false", id="local-write-not-bool"),
    pytest.param(_show(name="show"), "does not start with 'demo '", id="bad-prefix"),
    pytest.param(_show(plugin="demo"), "'plugin'", id="plugin-key"),
    pytest.param(_show(exportable=True), "exportable", id="exportable"),
    pytest.param(_show(flags=["--nope"]), "flags", id="wrong-flags"),
    pytest.param(_show(args=["X"]), "args", id="wrong-args"),
    pytest.param(_show(write=True), "--dry-run", id="write-without-dry-run"),
    pytest.param(_show_dry_read(), "neither write nor local_write", id="dry-run-undeclared"),
    pytest.param(_show() + [{"name": "demo show", "help": "Again.", "write": False}], "twice", id="twice"),
])
def test_invalid_commands_refused(commands, reason) -> None:
    _load(FakeEP("demo", lambda: dataclasses.replace(demo_plugin(), commands=commands)))
    status = _status()
    assert status.status == "refused" and reason in status.error
    assert not plugins.LOADED


def test_declared_args_and_flags_that_match_are_kept() -> None:
    commands = _show(args=["ID"], flags=[], local_write=True)
    _load(FakeEP("demo", lambda: dataclasses.replace(demo_plugin(), commands=commands, extra={"k": 1})))
    show = plugins.LOADED["demo"].commands[0]
    assert show["args"] == ["ID"] and show["local_write"] is True
    assert commands[0] == {"name": "demo show", "help": "Show one item.", "write": False, "args": ["ID"],
                           "flags": [], "local_write": True}  # the plugin's own list is not changed


def test_missing_notes_refused(tmp_path) -> None:
    _load(FakeEP("demo", lambda: demo_plugin(notes=tmp_path / "missing.md")))
    assert _status().status == "refused"
    (tmp_path / "notes.md").write_text("Notes.")
    plugins.STATUSES.clear()
    _load(FakeEP("demo", lambda: demo_plugin(notes=tmp_path / "notes.md")))
    assert _status().status == "loaded"


def test_undecodable_notes_refused(tmp_path) -> None:
    notes = tmp_path / "notes.md"
    notes.write_bytes(b"caf\xe9\n")
    _load(FakeEP("demo", lambda: demo_plugin(notes=notes)))
    status = _status()
    assert status.status == "refused" and "notes" in status.error and "UnicodeDecodeError" in status.error
    assert not plugins.LOADED


def test_notes_read_once_at_load(tmp_path) -> None:
    notes = _notes(tmp_path)
    with attached(FakeEP("demo", lambda: demo_plugin(notes=notes))):
        assert plugins.LOADED["demo"].notes_text == "Coach notes.\n"
        notes.unlink()  # `pace schema demo` serves the text read at load, not the file
        out = json.loads(CliRunner().invoke(pace.cli.app, ["schema", "demo"]).stdout)
    assert out["ok"] is True and out["data"]["plugins"]["demo"]["notes"] == "Coach notes.\n"


def test_single_command_plugin_loads() -> None:
    app = typer.Typer(help="One command.", rich_markup_mode=None)

    @app.command("sync")
    def sync() -> None:
        """Sync."""

    root = _load(FakeEP("demo", lambda: _with_app(app, [{"name": "demo sync", "help": "Sync.", "write": False}])))
    assert _status().status == "loaded"
    assert set(get_command(root).commands["demo"].commands) == {"sync"}


def test_nested_group_names() -> None:
    app = typer.Typer(help="Nested.", rich_markup_mode=None)
    workout = typer.Typer(help="Workouts.")

    @workout.command("push")
    def push(dry_run: bool = typer.Option(False, "--dry-run")) -> None:
        """Push."""

    app.add_typer(workout, name="workout")
    assert plugins.leaf_names(app, "demo") == {"demo workout push"}
    _load(FakeEP("demo", lambda: _with_app(app, [{"name": "demo workout push", "help": "Push.", "write": True}])))
    assert _status().status == "loaded"
    assert plugins.LOADED["demo"].commands[0]["flags"] == ["--dry-run"]


def _nested_app(**callback_kw) -> typer.Typer:
    """A `demo workout push` app whose `workout` group gets `callback_kw` passed to its callback."""
    app = typer.Typer(help="Nested.", rich_markup_mode=None)
    workout = typer.Typer(help="Workouts.")
    workout.command("push")(lambda: None)
    workout.command("list")(lambda: None)
    app.add_typer(workout, name="workout", **callback_kw)
    return app


NESTED = [{"name": "demo workout push", "help": "Push.", "write": False},
          {"name": "demo workout list", "help": "List.", "write": False}]


def _root_callback_app(*, invoke: bool = False, option: bool = False) -> typer.Typer:
    app = _two_command_app(help="Demo.", invoke_without_command=invoke)
    if option:
        @app.callback()
        def cb(fast: bool = typer.Option(False, "--fast")) -> None:
            """Demo."""
    return app


def _workout_callback(fast: bool = typer.Option(False, "--fast")) -> None:
    """Workouts."""


@pytest.mark.parametrize(("make", "commands", "group"), [
    pytest.param(lambda: _root_callback_app(invoke=True), TWO, "'demo'", id="root-invoke-without-command"),
    pytest.param(lambda: _root_callback_app(option=True), TWO, "'demo'", id="root-option"),
    pytest.param(lambda: _nested_app(invoke_without_command=True), NESTED, "'demo workout'",
                 id="nested-invoke-without-command"),
    pytest.param(lambda: _nested_app(callback=_workout_callback), NESTED, "'demo workout'", id="nested-option"),
])
def test_group_callback_that_can_run_refused(make, commands, group) -> None:
    """A group callback runs outside any declared command, so it may not run alone or take parameters."""
    _load(FakeEP("demo", lambda: _with_app(make(), commands)))
    status = _status()
    assert status.status == "refused" and f"group {group}" in status.error
    assert not plugins.LOADED


def test_nested_group_without_callback_options_loads() -> None:
    _load(FakeEP("demo", lambda: _with_app(_nested_app(), NESTED)))
    assert _status().status == "loaded"


def test_verbose_logs_statuses_on_stderr_only(monkeypatch) -> None:
    monkeypatch.setattr(envelope, "VERBOSE", False)
    runner = CliRunner()
    with attached(FakeEP("bad", _raise(ImportError("gone")))):
        result = runner.invoke(pace.cli.app, ["-v", "schema"])
        assert json.loads(result.stdout)["ok"] is True
        assert "plugin 'bad' failed: ImportError: gone" in result.stderr
        result = runner.invoke(pace.cli.app, ["schema"])
        assert json.loads(result.stdout)["ok"] is True and result.stderr == ""


def test_attached_restores_state() -> None:
    before = (len(pace.cli.app.registered_groups), dict(plugins.LOADED), list(plugins.STATUSES))
    with attached(FakeEP("demo", demo_plugin)):
        assert "demo" in get_command(pace.cli.app).commands
        assert plugins.LOADED
    assert (len(pace.cli.app.registered_groups), dict(plugins.LOADED), list(plugins.STATUSES)) == before
    assert "demo" not in get_command(pace.cli.app).commands


def _noisy_plugin(*, group_print: bool = False) -> Plugin:
    """A `demo` plugin whose commands print, exit or both, at the top level and one group down."""
    app = typer.Typer(help="Noisy.", rich_markup_mode=None)
    sub = typer.Typer(help="Sub.")

    @app.command("say")
    def say(word: str) -> None:
        """Print, then answer."""
        print("debug")
        envelope.run("demo say", {"word": word}, lambda: _ret(word))

    @app.command("quit")
    def quit_() -> None:
        """Exit without an envelope."""
        print("bye")
        sys.exit(5)

    @app.command("done")
    def done() -> None:
        """Answer, then exit."""
        envelope.emit(envelope.ok("demo done", {}, envelope.Result(None)))
        sys.exit(3)

    @sub.command("say")
    def sub_say(word: str = typer.Option("x", "--word")) -> None:
        """Print, then answer, one group down."""
        print("deep debug")
        envelope.run("demo sub say", {"word": word}, lambda: _ret(word))

    if group_print:
        @sub.callback()
        def sub_cb() -> None:
            """Sub."""
            print("group debug")

    app.add_typer(sub, name="sub")
    names = ["demo say", "demo quit", "demo done", "demo sub say"]
    return Plugin(app=app, commands=[{"name": n, "help": "H.", "write": False} for n in names])


async def _ret(value) -> envelope.Result:
    return envelope.Result({"value": value})


def _one_envelope(stdout: str) -> dict:
    [line] = stdout.splitlines()
    return json.loads(line)


@pytest.mark.parametrize(("argv", "printed"), [
    pytest.param(["demo", "say", "hi"], "debug", id="top"),
    pytest.param(["demo", "sub", "say", "--word", "hi"], "deep debug", id="nested"),
])
def test_plugin_command_print_goes_to_stderr(argv, printed) -> None:
    with attached(FakeEP("demo", _noisy_plugin)):
        result = CliRunner().invoke(pace.cli.app, argv)
    out = _one_envelope(result.stdout)
    assert out["ok"] is True and out["data"] == {"value": "hi"}
    assert printed in result.stderr and printed not in result.stdout
    assert result.exit_code == 0


def test_plugin_group_callback_print_goes_to_stderr() -> None:
    with attached(FakeEP("demo", lambda: _noisy_plugin(group_print=True))):
        result = CliRunner().invoke(pace.cli.app, ["demo", "sub", "say"])
    assert _one_envelope(result.stdout)["ok"] is True
    assert "group debug" in result.stderr


def test_plugin_sys_exit_becomes_internal_envelope() -> None:
    with attached(FakeEP("demo", _noisy_plugin)):
        result = CliRunner().invoke(pace.cli.app, ["demo", "quit"])
    out = _one_envelope(result.stdout)
    assert out["ok"] is False and out["command"] == "demo quit"
    assert out["error"]["code"] == "internal" and "5" in out["error"]["message"]
    assert result.exit_code == 1 and "bye" in result.stderr


def test_plugin_sys_exit_through_main(monkeypatch, capsys) -> None:
    """The console entry point (standalone_mode=False) gives the same one envelope and exit code."""
    monkeypatch.setattr(sys, "argv", ["pace", "demo", "quit"])
    with attached(FakeEP("demo", _noisy_plugin)), pytest.raises(SystemExit) as exc:
        pace.cli.main()
    out, err = capsys.readouterr()
    assert exc.value.code == 1 and _one_envelope(out)["error"]["code"] == "internal" and "bye" in err


def test_plugin_sys_exit_after_envelope_keeps_it() -> None:
    with attached(FakeEP("demo", _noisy_plugin)):
        result = CliRunner().invoke(pace.cli.app, ["demo", "done"])
    assert _one_envelope(result.stdout) == {"ok": True, "command": "demo done", "args": {}, "cache": None,
                                            "shape": None, "truncated": False, "data": None}
    assert result.exit_code == 3


def test_plugin_failure_envelope_unchanged() -> None:
    """`envelope.fail` (typer.Exit) inside a plugin command keeps its envelope and exit code."""
    app = typer.Typer(help="Demo.", rich_markup_mode=None)

    @app.command("auth")
    def auth() -> None:
        """Needs a login."""
        envelope.fail("demo auth", envelope.PaceError("auth_required", "log in", hint="Run demo login."))

    app.command("other")(lambda: None)
    commands = [{"name": "demo auth", "help": "A.", "write": False}, {"name": "demo other", "help": "O.", "write": False}]
    with attached(FakeEP("demo", lambda: _with_app(app, commands))):
        result = CliRunner().invoke(pace.cli.app, ["demo", "auth"])
    assert _one_envelope(result.stdout)["error"]["code"] == "auth_required"
    assert result.exit_code == 3


def test_builtin_print_not_redirected(monkeypatch) -> None:
    """Only plugin callbacks are wrapped: the real stdout is unset outside them."""
    with attached(FakeEP("demo", _noisy_plugin)):
        result = CliRunner().invoke(pace.cli.app, ["schema", "auth"])
        assert _one_envelope(result.stdout)["ok"] is True
    assert envelope._REAL_STDOUT is None


def _real_entry_points() -> list:
    try:
        from conftest import REAL_DISCOVER  # the root conftest's saved real discovery
    except ImportError:
        return list(entry_points(group="pace.commands"))
    return REAL_DISCOVER()


def test_installed_plugins_load() -> None:
    """Every plugin really installed in this environment loads onto the real app, next to every built-in
    (vacuous with none installed): this is what catches a core change that breaks a first-party plugin."""
    import tomllib
    from pathlib import Path

    declared = set()  # first-party plugins: must be installed (`uv sync --all-packages`), not just present
    for toml in sorted((Path(__file__).resolve().parents[1] / "plugins").glob("*/pyproject.toml")):
        project = tomllib.loads(toml.read_text(encoding="utf-8"))["project"]
        declared |= set(project.get("entry-points", {}).get("pace.commands", {}))
    eps = _real_entry_points()
    assert declared <= {ep.name for ep in eps}, "a plugin in plugins/ is not installed: run `uv sync --all-packages`"
    with attached(*eps):
        statuses = list(plugins.STATUSES)
        assert set(plugins.LOADED) == {ep.name for ep in eps}
    assert [s for s in statuses if s.status != "loaded"] == []
    assert len(statuses) == len(eps)
    assert declared <= {s.name for s in statuses if s.status == "loaded"}


def _notes(tmp_path, text: str = "Coach notes.\n"):
    path = tmp_path / "notes.md"
    path.write_text(text, encoding="utf-8")
    return path


def _bad_plugin() -> Plugin:
    raise RuntimeError("boom")


def test_schema_lists_plugin_commands(tmp_path) -> None:
    from pace.commands.schema import build_schema
    notes = _notes(tmp_path)
    with attached(FakeEP("demo", lambda: demo_plugin(notes=notes, extra={"k": 1}))):
        data = build_schema(None)
    cmds = {c["name"]: c for c in data["commands"]}
    assert cmds["demo show"]["plugin"] == "demo" and cmds["demo push"]["plugin"] == "demo"
    assert cmds["demo push"]["write"] is True
    assert cmds["demo show"]["exportable"] is False and cmds["demo push"]["exportable"] is False
    assert data["groups"]["demo"] == "Demo plugin."
    assert data["plugins"]["demo"] == {"status": "loaded", "error": None, "module": "fake.mod:plugin",
                                       "extra": {"k": 1}, "has_notes": True}


def test_schema_group_plugin(tmp_path) -> None:
    notes = _notes(tmp_path)
    with attached(FakeEP("demo", lambda: demo_plugin(notes=notes))):
        result = CliRunner().invoke(pace.cli.app, ["schema", "demo"])
    out = json.loads(result.stdout)
    assert out["ok"] is True
    data = out["data"]
    assert data["commands"] and all(c["name"].startswith("demo ") for c in data["commands"])
    assert data["plugins"] == {"demo": {"status": "loaded", "error": None, "module": "fake.mod:plugin",
                                        "extra": {}, "has_notes": True, "notes": "Coach notes.\n"}}


def test_schema_builtin_group_has_no_plugins_block() -> None:
    with attached(FakeEP("demo", demo_plugin)):
        out = json.loads(CliRunner().invoke(pace.cli.app, ["schema", "wellness"]).stdout)
    assert out["ok"] is True and "plugins" not in out["data"]


def test_schema_reports_failed_plugin() -> None:
    from pace.commands.schema import build_schema
    with attached(FakeEP("bad", _bad_plugin)):
        data = build_schema(None)
        out = json.loads(CliRunner().invoke(pace.cli.app, ["schema", "bad"]).stdout)
    entry = data["plugins"]["bad"]
    assert entry["status"] == "failed" and entry["error"] and entry["module"] == "fake.mod:plugin"
    assert "extra" not in entry and "has_notes" not in entry
    assert out["ok"] is False and out["error"]["code"] == "bad_args" and "Unknown group" in out["error"]["message"]


def test_plugin_without_notes() -> None:
    from pace.commands.schema import build_schema
    with attached(FakeEP("demo", demo_plugin)):
        assert build_schema(None)["plugins"]["demo"]["has_notes"] is False
        assert build_schema("demo")["plugins"]["demo"]["notes"] is None


def test_cli_schema_parity_with_plugin() -> None:
    from pace.commands.schema import build_schema
    from tests.test_schema import EXEMPT, _walk
    with attached(FakeEP("demo", demo_plugin)):
        cli_cmds = _walk(get_command(pace.cli.app)) - EXEMPT
        schema_cmds = {c["name"] for c in build_schema(None)["commands"]} - EXEMPT
    assert cli_cmds == schema_cmds


def test_recipe_refuses_plugin_command() -> None:
    from pace.commands.schema import build_schema
    from pace.recipe import parse_recipe
    with attached(FakeEP("demo", demo_plugin)):
        commands = {c["name"]: c for c in build_schema(None)["commands"]}
    raw = {"version": 1, "datasets": [{"id": "d", "command": "demo show", "columns": {"a": "x"}}]}
    with pytest.raises(envelope.PaceError, match="not exportable"):
        parse_recipe(raw, commands)


def test_data_and_secrets_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PACE_HOME", tmp_path)
    d = plugins.data_dir("demo")
    s = plugins.secrets_dir("demo")
    assert d == tmp_path / "plugins" / "demo"
    assert s == d / "secrets"
    assert d.stat().st_mode & 0o777 == 0o700
    assert s.stat().st_mode & 0o777 == 0o700
    assert (s / ".gitignore").read_text() == "*\n"
    (s / ".gitignore").write_text("*\n# kept\n")
    assert plugins.secrets_dir("demo") == s
    assert (s / ".gitignore").read_text() == "*\n# kept\n"


@pytest.mark.skipif(shutil.which("git") is None, reason="git missing")
def test_secrets_ignored_by_git(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PACE_HOME", tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    s = plugins.secrets_dir("demo")
    (s / "token.json").write_text("{}")
    r = subprocess.run(["git", "check-ignore", "-q", "plugins/demo/secrets/token.json"], cwd=tmp_path)
    assert r.returncode == 0


def test_secrets_gitignore_symlink_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PACE_HOME", tmp_path)
    target = tmp_path / "victim.txt"
    target.write_bytes(b"keep")
    s = tmp_path / "plugins" / "demo" / "secrets"
    s.mkdir(parents=True)
    (s / ".gitignore").symlink_to(target)
    with pytest.raises(envelope.PaceError) as e:
        plugins.secrets_dir("demo")
    assert e.value.code == "internal"
    assert target.read_bytes() == b"keep"


@pytest.mark.parametrize("name", ["../x", "/abs", "", "..", "Demo", "a/b"])
def test_dirs_reject_bad_names(name, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(config, "PACE_HOME", home)
    for fn in (plugins.data_dir, plugins.secrets_dir):
        with pytest.raises(envelope.PaceError) as e:
            fn(name)
        assert e.value.code == "internal"
    assert list(home.iterdir()) == [] and list(tmp_path.iterdir()) == [home]
