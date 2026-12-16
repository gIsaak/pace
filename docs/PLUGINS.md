# Pace plugins

A plugin adds a top-level command group to pace.
It is a Python package that names a `pace.plugins.Plugin` object under the `pace.commands` entry point.
Pace lists the plugin's commands in `pace schema`, so the coach finds them and treats their writes like Garmin writes (dry run, then an explicit yes).
A broken or clashing plugin is left out and never breaks pace.

## Contract

The entry point names a `Plugin` object:

```toml
[project.entry-points."pace.commands"]
demo = "pace_demo.cli:plugin"
```

1. The entry-point name is the plugin's name and its command group: `pace demo ...`.
2. The name matches `^[a-z][a-z0-9-]*$`, differs from every built-in group or command, and is used by no other entry point (a name two entry points share refuses both).
3. `Plugin(app, commands, extra={}, notes=None)` has four fields.
   - `app` is a `typer.Typer`. Its group help is the `help=` of the app or its callback docstring, and must not be empty.
   - `commands` is a list with one schema entry per leaf command of the app, and no other.
   - `extra` is a dict of free-form extra schema keys, only echoed under `plugins.<name>.extra` (for example `{"service": "demo.example"}`). Pace does not act on it.
   - `notes` is optional coach notes: a file, for example `resources.files("pace_demo") / "notes.md"`. It must exist and be UTF-8, and pace reads it once, at load.

Each entry in `commands` has these keys:

- `name` (required): a string starting with `"<plugin> "`, for example `"demo send"`.
- `help` (required): a non-empty string.
- `write` (required): true or false. A `write: true` command must have a `--dry-run` option.
- `args` and `flags`: argument names upper-cased in order, and each option's long name (`--help` excluded). Pace fills them from the command when absent, and refuses the plugin when they differ from the command.
- `local_write`: true when the command writes a local file only. Defaults to false.
  Unlike a built-in local write, a plugin command with `local_write: true` also needs the coach to show the planned write and get an explicit yes first.
- `human_only`: true for a command the coach must never run, such as a login that asks for a password. Defaults to false.
- `exportable` is always false: `true` is refused, so a plugin command never enters a dashboard recipe.
- `plugin` is set by pace: a plugin that sets it is refused.

Pace refuses a plugin (status `refused`) when:

- its name is invalid, equal to a built-in command or group, or shared by two entry points (which refuses both);
- the entry point is not a `Plugin`;
- `notes` is set but is not a file, or cannot be read as UTF-8;
- the group help is empty;
- a group, the root one or a nested one, has `invoke_without_command=True` or a parameter other than `--help`, since its callback would run outside any declared command;
- `commands` is not a list, or an entry is invalid: not a dict, a `name` not starting with `"<plugin> "`, `plugin` set, an empty `help`, a missing or non-bool `write`, a non-bool `local_write` or `human_only`, `exportable` true, or `args` or `flags` that differ from the command;
- a `write: true` command has no `--dry-run`;
- a command with `--dry-run` is declared neither `write` nor `local_write`;
- an entry is declared twice;
- an entry is declared but not in the app, or a leaf command of the app is not declared.

A plugin that cannot be imported or built, or that raises while loading, is `failed`.
Either way it is left out, and pace runs as if it were not installed.
Its import-time `print` goes to stderr, never to stdout.

## Minimal example

A `demo` plugin with one read and one write.

```toml
# plugins/pace-demo/pyproject.toml
[project]
name = "pace-demo"
version = "0.1.0"
requires-python = ">=3.14"
dependencies = ["pace-cli"]

[project.entry-points."pace.commands"]
demo = "pace_demo.cli:plugin"

[tool.uv.sources]
pace-cli = { workspace = true }

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/pace_demo"]
```

```python
# plugins/pace-demo/src/pace_demo/cli.py
from importlib import resources

import typer

from pace.envelope import PaceError, Result, run
from pace.plugins import Plugin
from pace.writes import DRY_RUN_OPT, run_call

app = typer.Typer(help="Demo plugin: say hello, and send a greeting.")


@app.command("hello")
def hello(name: str = typer.Argument("world")) -> None:
    """Say hello (a read)."""
    async def work() -> Result:
        return Result({"greeting": f"hello {name}"})

    run("demo hello", {"name": name}, work)


@app.command("send")
def send(message: str = typer.Argument(...), dry_run: bool = DRY_RUN_OPT) -> None:
    """Send a message to the demo service (a write)."""
    async def work() -> Result:
        async def call() -> dict:
            if not message.strip():
                raise PaceError("rejected", "the message is empty")
            return {"id": 1}

        return await run_call(call, resource="message", action="send", payload={"message": message},
                              echo={"message": message}, id_of=lambda resp: resp["id"], dry_run=dry_run)

    run("demo send", {"message": message, "dry_run": dry_run}, work)


plugin = Plugin(
    app=app,
    commands=[
        {"name": "demo hello", "help": "Say hello (a read).", "write": False},
        {"name": "demo send", "help": "Send a message to the demo service. --dry-run shows the payload.",
         "write": True},
    ],
    notes=resources.files("pace_demo") / "notes.md",
)
```

```markdown
<!-- plugins/pace-demo/src/pace_demo/notes.md -->
# demo

Use `pace demo hello` to check the plugin is installed.
`pace demo send` is an external write: show the `--dry-run` payload and wait for an explicit yes.
```

Plugin commands print one JSON envelope on stdout through `pace.envelope.run`, like every other pace command.
While a plugin command (or a group callback) runs, pace sends its bare `print` and `typer.echo` to stderr, so they cannot break that contract.
A `sys.exit` in a plugin command that has not printed an envelope becomes one `internal` envelope naming the exit code; after an envelope, pace exits with that code.

## What pace offers plugins

- `pace.envelope.run(command, args, work)` runs an async `work() -> Result` and prints the envelope.
- `pace.envelope.fail(command, err)` prints an error envelope for a `PaceError` and exits.
- `pace.envelope.Result` carries the data of a success.
- `pace.envelope.PaceError(code, message, http=None, hint=None)` is the one error type. Raise it with the right code. Anything else surfaces as `internal`.
  - `network` for a transport error. The envelope hint is "Transient. Retry once after a few seconds. For writes, verify with the matching read before retrying", and the coach retries once, and for a write first checks with the matching read that it did not land.
  - `rejected` when the service refused the input. The coach reads the reason, fixes the input, and never retries unchanged.
  - `auth_required` when the plugin's own login is missing or rejected, for example ``PaceError("auth_required", "Demo login expired", hint="Ask the user to run `pace demo login`.")``.
    The coach asks the user to run the login the hint names.
    Mark the login command `human_only`.
  - Pass your own `hint=` for `rejected` and `not_found` too, as for `auth_required`: the default hints name Garmin.
- `pace.writes.run_call(call, *, resource, action, payload, echo=None, id_of=None, dry_run)` runs one write. On a dry run it returns the payload and never calls `call`. Otherwise it awaits `call()`, lets a `PaceError` propagate, and returns the action, resource, id and echo. An `id_of` that raises is logged and gives a null id, since the write has landed. It has no rate limiter and no error mapping, and it does not invalidate the cache (call `pace.writes.invalidate(prefixes)` yourself after a write that changes cached Garmin data).
- `pace.writes.DRY_RUN_OPT` is the shared `--dry-run` option.
- `pace.plugins.data_dir(name)` is `$PACE_HOME/plugins/<name>/`, created with mode 0700.
- `pace.plugins.secrets_dir(name)` is `<data_dir>/secrets`, mode 0700, holding a `.gitignore` of `*`, so a token kept there is never committed. In an athlete folder it sits next to the Garmin login.
- `pace.upload.upload_file(path, *, name=None, type_key=None, dry_run=False)` is an async function that puts a FIT or GPX file on Garmin Connect. It returns the `data` of `pace activity upload` and raises `PaceError` only before the upload lands.
- `pace.api.safe_call(method, ...)` is the rate-limited Garmin client. It returns `(ok, data, ApiError | None)`.
- `pace.commands._helpers.cached_call(method, *args, cache=, ttl=, tracker=, key_prefix=)` is a cached Garmin read that raises `PaceError`. Pass `key_prefix=<your plugin name>` so your cache keys and TTL are your own.

There is no versioned plugin API and no compatibility promise beyond this: first-party plugins are tested with pace.

## Plugins that push plan sessions

A plugin that puts plan sessions on a remote service (a second destination next to Garmin) records them in the plan.
The plan keeps the state, so its checks cover the plugin's sessions too.

- A session has `remote`: `null`, or `{"plugin": "<name>", "active": bool, "ids": {...}}`. `active` is true while the plugin holds something on the remote side for the session (for example a workout using a slot); the plugin sets it false once cleanup has freed everything. `ids` is whatever the plugin needs to find and delete its objects. `remote` and `garmin` are never both set. Pace does not let `plan add` or `plan set` change it.
- A remote push reuses `pushed_as` and `status: "pushed"`, as a Garmin push does. `plan show` and `plan status` add `pushed_to` per session: `"garmin"`, the plugin name, or `null`.
- `plan push`, `plan unpush`, `plan remove`, `plan new` and status changes refuse a session on a plugin and name the plugin's own command in the hint (also for a past session). `plan remove` and the status rule accept a plugin session whose `remote.active` is false: its remote objects are already freed. The `plan push` dry run instead reports `moves_from: "<plugin>"`, so a move between destinations is previewed.
- `pace plan unpush ID --forget` clears `remote` and `pushed_as` locally and sets the status back to `planned`, only for a session whose plugin is not installed: it is refused while the plugin is loaded, and also while it is installed but failed to load (fix or uninstall it first). It is a `write` command with `--dry-run` (the `plan unpush` entry of the schema), and it leaves the remote objects in place. The hint that offers it carries the rule ("only if the athlete decides the plugin is gone for good"); the coach runs it only on the athlete's explicit decision.

Plugins use three functions of `pace.plan`:

- `check_pushable(data, sid, plugin, *, sports, today, dry_run)` runs the shared refusals before any remote call (session missing, past, skipped or done, wrong sport, no workout, on another destination). A session already on this plugin passes (a re-push). On a dry run a session on another destination passes with `moves_from` set.
- `mark_pushed(sid, plugin, ids, *, active, snapshot=None, status=None)` records `remote`; sets `pushed_as` when `snapshot` is given and `status` when given; `None` leaves it unchanged.
- `clear_pushed(sid, plugin)` clears `remote` and `pushed_as` and resets the status to `planned`.

Hold core's push lock (`planpush.push_lock()`) for a whole push, unpush or cleanup, and save state after each remote step, so a failure halfway leaves the plan accurate.
Save an id before the call that creates the remote object, so a lost answer never orphans it.

The `mywhoosh` plugin (`plugins/pace-mywhoosh/`) is the worked example: it pushes cycling sessions to MyWhoosh as custom workouts and calendar entries, syncs MyWhoosh rides to Garmin Connect through `pace.upload.upload_file`, and keeps the MyWhoosh FTP and weight in line with pace.
Its design is in `docs/superpowers/specs/2026-12-16-mywhoosh-plugin-design.md`.

## Coach notes

`pace auth status` lists the loaded plugins under `plugins`, which is how the coach learns at session start that an extension is installed.
When `notes` is set, `pace schema <name>` returns its text as `plugins.<name>.notes`.
The full `pace schema` carries only `has_notes`.
The notes always match the installed plugin and need no file in the athlete folder.
They never relax the coach's rule of a dry run and an explicit yes before a write.

## First-party layout

A plugin that ships in this repository is a uv workspace member:

- `plugins/<package>/pyproject.toml` with `pace-cli = { workspace = true }` under `[tool.uv.sources]`;
- `plugins/<package>/src/<module>/` with the code and `notes.md`;
- `plugins/<package>/tests/` for its tests, with no `__init__.py`.

The root `pyproject.toml` sets `testpaths = ["tests", "plugins"]`, so a plain `pytest` from the repo root runs the core and every plugin's tests.
Run plugin tests from the repo root (`.venv/bin/python -m pytest -q plugins/<package>` for one plugin), so the root `conftest.py` keeps installed plugins out of the run.
An `__init__.py` in `plugins/<package>/tests/` would make that folder a second `tests` package, which clashes with the core one and stops collection.
Without it, each test module is imported by its file name, so give test files names no other plugin uses (e.g. `test_<package>_cli.py`).

A plugin's test `conftest.py` should guard against real accounts and the network, with an autouse fixture that:

- points `pace.config.PACE_HOME` and `pace.config.CACHE_DB` into `tmp_path` and sets `pace.config.FOLDER` to `None`;
- makes `pace.api.get_api` raise `AssertionError`, so no test reaches Garmin;
- replaces the plugin's one HTTP function with a fake that raises on a call no test routed;
- turns every module-level `_sleep` into a no-op.

Use synthetic data only.

To develop, run `uv sync --all-packages`, which installs every member into the repo venv.
Before merging a plugin or a core change, run `uv sync --all-packages && .venv/bin/python -m pytest -q`.
There is no CI, and `test_installed_plugins_load` is what catches a core change that breaks a first-party plugin.

## Install and remove

Install a first-party plugin together with pace:

```bash
uv tool install --python 3.14 git+https://github.com/gIsaak/pace \
  --with "<pkg> @ git+https://github.com/gIsaak/pace#subdirectory=plugins/<pkg>"
```

The workspace source on `pace-cli` causes no conflict with this form.
`uv tool upgrade pace-cli` keeps the `--with` plugin and reinstalls it from the same new commit as pace.

To remove a plugin, reinstall without `--with`:

```bash
uv tool install --python 3.14 --force git+https://github.com/gIsaak/pace
```

Then delete `$PACE_HOME/plugins/<name>/` (`.pace/` in an athlete folder, `~/.pace/` outside one) to drop the plugin's login and data.

## Errors

Load failures never reach stdout.
`pace -v ...` logs each plugin that is not `loaded` on stderr, with its error.
`pace schema` has a `plugins` block with one entry per installed entry point: `status` (`loaded`, `failed` or `refused`), `error`, `module`, and for loaded ones `extra` and `has_notes`.
`pace schema <name>` shows that plugin's block, with its `notes`, only for a loaded plugin.
For a `failed` or `refused` plugin it returns no group view: its error shows only in the full `pace schema` `plugins` block and with `pace -v`.
Keep top-level imports cheap: they run on every pace invocation.
