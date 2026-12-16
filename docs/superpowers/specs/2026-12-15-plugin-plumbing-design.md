# Plugin plumbing: design

Date: 2026-12-15.

## Intent

pace should be extendable with opt-in command groups that the coach can discover and drive safely.
The first one will be a MyWhoosh plugin (sync rides to Garmin, push plan workouts, set FTP and weight), designed separately after this lands.
MyWhoosh is a plugin, not core, because it rests on an unofficial API that can break, has its own login, and is useless to athletes who do not ride on MyWhoosh.

Today `pace/plugins.py` attaches any Typer app registered under the `pace.commands` entry point, and nothing else.
The design review in GitHub issue #4 found that plugin commands are invisible to `pace schema`, so the coach cannot find them and cannot tell a plugin write from a read, which means the "explicit yes before a write" rule never reaches them.
It also found that load errors are invisible, a plugin can replace a built-in, stray errors break the one-JSON-envelope rule, the install docs are wrong for a `uv tool` install, and an installed plugin breaks the test suite.

This change fixes those, so the first real plugin lands on solid ground.

## Decisions taken (2026-12-15)

- **Scope "B"**: the five gaps below plus issue #4 findings 2 (verbose), 3 (name clash), 4 (stray errors), 7 (install docs) and 8 (tests).
  Findings 5 (versioned plugin API) and 6 (per-plugin cache keys) are out: plugins are first-party and live in this repo, so pace's own test run catches a refactor that breaks one, which is what versioning would protect.
  There is no CI: that protection is the pre-merge step `uv sync --all-packages && .venv/bin/python -m pytest -q`, with a test that every installed plugin loads (Tests).
  Revisit when a plugin lives outside this repo or has another author.
- **First-party plugins live in this repo as uv workspace members** under `plugins/<package>/`, each its own package with its own entry point, not shipped in the `pace-cli` wheel.
  Reasons: simplicity (one lock, one tooling setup, one PR for a change touching core and plugin), maintainability (a core change that breaks a plugin fails the pre-merge test run the same day), and first-party plugins come first.
  The workspace itself is set up by the first plugin's PR, not this one.
- **A plugin declares itself with a `Plugin` object**, which the entry point names in place of a bare Typer app.
  It carries the Typer app, the schema entries of its commands, optional extra schema keys and optional coach notes.
  A bare Typer app is no longer accepted (no plugins exist yet, so nothing breaks).
- **Strict check**: a plugin whose declared commands do not match its Typer tree is refused, so no loaded plugin has an undeclared command.

## Goals

1. `pace schema` lists every loaded plugin's commands in the same shape as built-in entries, tagged `"plugin": "<name>"`; `pace schema <plugin>` works; a `plugins` block reports each discovered plugin as loaded, failed or refused, with the reason.
2. The coach knows plugins exist, reads their entries before use, treats their `write: true` commands with the same dry-run and explicit-yes rule as Garmin writes, and reads the plugin's coach notes when it ships some.
3. A broken plugin never breaks pace: it is dropped, every command still prints one JSON envelope, and the reason is visible with `--verbose` and in `pace schema`.
4. A plugin can never replace a built-in command or another plugin.
5. Plugins get a write runner with the same dry-run and result shape (`action`, `resource`, `id`, `echo`) as Garmin writes, without Garmin's client or rate limiter.
6. Plugins get a documented data directory, with a place for secrets that git ignores in any folder state.
7. The test suite passes with or without plugins installed, and the loader is tested.
8. `docs/PLUGINS.md` matches how pace is installed and how first-party plugins are laid out.

## Non-goals

- Any MyWhoosh code, and the uv workspace setup (the MyWhoosh PR adds both).
- A versioned or frozen plugin API (`plugin_api.py`, `API_VERSION`), per-plugin cache key prefixes (issue #4 findings 5 and 6).
- `plan push --to <plugin>`; a plugin keeps its own map of plan session to remote object for now.
- Sandboxing plugins or withholding the Garmin token from them: they run in-process and are first-party.
- Loading plugins lazily.
- Plugin commands in dashboard recipes: plugin entries are never `exportable` for now (call made after the spec review, below).

## Anti-goals

- A plugin that loads, writes somewhere, and the coach runs it without asking: that is the failure this change exists to prevent.
- Any plugin failure that leaves stdout without exactly one JSON envelope, or that changes the exit code of a command that is not the plugin's.
- `pace init` deleting anything in the athlete folder it does not manage.

## Calls made after the builder check

- Coach notes come from `pace schema <name>` instead of a copy made by `pace init` (Coach notes, below).
- The issue #4 reply is drafted and posted only on the user's yes.
- The `uv tool upgrade` check runs in temporary tool directories.

## Calls made after the spec and plan reviews

- The whole per-plugin pipeline (load, check, build, attach) runs inside the guard, not only the import.
- Group help comes from the built click group (`typer.main.get_group(app).help`), which also reads a callback docstring; a plugin without help is refused.
- Plugin names must match `^[a-z][a-z0-9-]*$`; two entry points with the same name are both refused.
- `args` and `flags` are derived from the built command when omitted and must match it when given; a `write` command must have `--dry-run`.
- Plugin entries cannot be `exportable` for now: the exporter ends a whole run on any `auth_required` and its call and time budgets only cover Garmin calls, so a plugin read could stop or hang the unattended dashboard export.
- Plugin logins: a `human_only: true` entry is never run by the coach (like `auth login`), and a plugin's `auth_required` carries a hint naming its own login.
- Secrets are git-ignored by a `.gitignore` containing `*` inside the secrets directory itself, so `pace init` does not change and no folder needs a refresh first.
- A missing notes file refuses the plugin at load.
- The discovery stub lives in a root `conftest.py`, so it also covers plugin test folders; a test checks that every really installed plugin loads.

## Constraints

- The one-JSON-envelope contract (`docs/CONTRACT.md`): only `pace.envelope` writes to stdout.
- Plugins are discovered at import of `pace.cli` (module level), before the root callback runs and before `--verbose` is known; `exporter._root` needs plugins attached before it calls `get_command`.
- `exporter._error` ends a whole export on any `auth_required`, and the export budgets cover only calls through Garmin's limiter.
- Tests import `pace.cli` at module import, so a test stub for discovery must be in place before that (conftest import time).
- No personal data (athlete ids, dates, places, metrics) in docs, tests or commits.

## Approaches considered (how a plugin declares its commands)

1. **A second entry point, `pace.schema`**, paired by name with the `pace.commands` one and returning group help, commands and extra keys.
   Keeps today's contract, but two registrations must stay in step and a missing one half-loads the plugin.
2. **One entry point naming a `Plugin` object** wrapping the app and its declarations; the loader checks declarations against the Typer tree. *Chosen.*
   One place, checked at load, room for coach notes. Changes the entry-point contract, which costs nothing while no plugins exist.
3. **Derive entries from the Typer tree** plus a decorator for write flags.
   Nothing hand-written to drift, but entries would differ from the curated built-in ones the coach reads, and the decorator is more public surface.

## Design

### The `Plugin` object

Defined in `pace/plugins.py`, frozen dataclass:

```python
@dataclass(frozen=True)
class Plugin:
    app: typer.Typer
    commands: list[dict[str, Any]]                 # schema entries, same keys as STATIC_COMMANDS
    extra: dict[str, Any] = field(default_factory=dict)  # extra schema keys for this plugin
    notes: Traversable | None = None               # coach notes, e.g. resources.files("pace_mywhoosh") / "notes.md"
```

The plugin's name is its entry-point name (`[project.entry-points."pace.commands"] mywhoosh = "pace_mywhoosh.cli:plugin"`).
The name must match `^[a-z][a-z0-9-]*$` (it becomes a command group and a directory name).
Group help is `typer.main.get_group(plugin.app).help` (the app's `help=` or its callback docstring), prefixed `[plugin] ` in `pace --help` (issue #4 minor item: today the loader overwrites it with `[plugin] module:attr`); empty help refuses the plugin.
`app.info.help` is not used: Typer leaves a placeholder object there when the help comes from a docstring.

`commands` must be a list of dicts, and each entry is validated on load:
- `name` (str, starting with `"<plugin> "`), `help` (non-empty str), `write` (bool) are required.
- `args` (list of str, the command's arguments upper-cased, in order) and `flags` (list of str, each option's long name, `--help` excluded) are optional: when absent pace fills them from the built command, when present they must match it.
- `local_write`, `human_only` (bool) are optional and default to false; `exportable` is filled as false, and `exportable: true` is refused.
- A `write: true` command must have a `--dry-run` option.
- Unknown keys are allowed (built-in entries carry domain keys too) except `plugin`, which pace sets.
- After validation each entry carries every key above, so code reading `c["flags"]` works for plugin entries too.

`human_only: true` marks a command the coach never runs, such as an interactive login; the coach asks the user to run it, as it does for `pace auth login`.
A plugin that needs its own login raises `PaceError("auth_required", ..., hint="Ask the user to run `pace <name> login` ...")`, so the default Garmin hint never sends the athlete to the wrong login.

`notes`, when set, must be a readable file at load (`notes.is_file()`), or the plugin is refused.

### The loader

`load_plugins(app)` becomes:

- Names used by more than one entry point are refused for all of them (which one would win depends on `sys.path` order).
- For each entry point in `pace.commands`, in entry-point order, the whole pipeline runs with `sys.stdout` redirected to `sys.stderr`, catching `BaseException` but re-raising `KeyboardInterrupt` (a plugin's `sys.exit`, import-time print, or a Typer build error must not end or pollute the envelope):
  - Load it; an exception is `failed`.
  - Refuse when the name is invalid, the object is not a `Plugin`, the name equals a built-in group or command (taken from `app` as it stands before plugins attach, so `init`, `schema` and every group are covered), `commands` or an entry is invalid (above), the notes file is missing, or the set of declared names differs from the leaf commands of `typer.main.get_group(plugin.app)` (`get_command` would collapse a one-command app into a bare command).
  - Building the click group is part of the check, so a parameter type Typer cannot build is `failed` here instead of breaking every later command.
  - Otherwise attach with `app.add_typer(plugin.app, name=ep.name, help=...)`.
- Record a status per discovered entry point: `{name, status: loaded|failed|refused, error, module}` (`module` is `ep.value`).
- The registry (`LOADED`, `STATUSES`) is module-level in `pace.plugins` and only ever changed in place, so modules that import it never hold a stale copy.
- Do not log during load. The root callback logs every non-loaded status through `envelope.log` right after `set_verbose`, so `pace -v ...` shows them (issue #4 finding 2).
- Discovery goes through one module-level function (`discover()` returning the entry points) so tests can replace it before `pace.cli` is imported.

The half-adopted guard in the root callback keeps its exemption of `init` and `schema` by name: with name clashes refused, no plugin can take those names.

### Stray errors

`cli.main()` adds a last `except Exception` that emits an `internal` envelope (message: exception type and text) and exits 1 (issue #4 finding 4).
`KeyboardInterrupt` keeps its current path.

### Schema

`build_schema(group)`:
- Adds every loaded plugin's command entries, each with `"plugin": "<name>"`, to `commands`.
- Adds each loaded plugin's group help to `groups`.
- Adds a top-level `plugins` object: `{<name>: {status, error, module, extra, has_notes}}` for every discovered entry point; `extra` and `has_notes` only for loaded ones.
- With a group: `pace schema <plugin>` returns that plugin's commands and its `plugins` entry, which then also carries `notes` (the coach notes text, or null); the accepted group names become the built-in ones plus loaded plugins.
  A built-in group view (`pace schema wellness`) carries no `plugins` block.

`WRITES.confirm` is reworded from "Garmin write" to "external write (Garmin, or the service a plugin talks to)".
`WRITES.dry_run` adds: a plugin write's `--dry-run` sends nothing but may read (from its service, or Garmin through `upload_file(dry_run=True)`), and its entry's `help` names those reads, as the `zones push` and `activity upload` exceptions do.
`DRY_RUN_OPT`'s help becomes "Show the exact payload; send nothing."
Recipes need no change: plugin entries are never exportable, so `recipe.py` refuses them as it refuses any non-exportable command.

### Write runner

`pace/writes.py` gains a runner that takes the call:

```python
async def run_call(call: Callable[[], Awaitable[Any]], *, resource: str, action: str, payload: Any,
                   echo: Any = None, id_of: Callable[[Any], Any] | None = None, dry_run: bool) -> Result
```

- `dry_run`: returns `{"dry_run": True, "payload": payload}` without calling.
- Otherwise awaits `call()`; a `PaceError` it raises propagates; returns `{"action", "resource", "id", "echo"}`.
- No rate limiter, no cache invalidation (a plugin invalidates through `pace.writes.invalidate` itself if it touches Garmin cache rows).
- No error mapping: the plugin raises `PaceError` with the right code (`network` for a transport error, so the coach checks with a read before retrying; `rejected`; `auth_required` with its own hint). Anything else surfaces as `internal`.

`run_write` is reimplemented on top of it (`call` = the `safe_call` wrapper plus invalidation), with unchanged behaviour.
`DRY_RUN_OPT` stays where it is and is documented for plugins.

### Plugin data directory

`pace.plugins.data_dir(name) -> Path` returns `$PACE_HOME/plugins/<name>/`, created on first call with mode 0700.
Secrets (tokens, cookies) go in `data_dir(name) / "secrets"`, created 0700 by `pace.plugins.secrets_dir(name)`.
`secrets_dir` also creates `secrets/.gitignore` containing `*` (O_EXCL, never through a symlink), so git ignores the secrets wherever `PACE_HOME` is and whatever state the folder's own `.pace/.gitignore` is in; `pace init` does not change.
In an athlete folder this puts a plugin's login next to the Garmin login (`.pace/garmin`).

### Coach notes

The notes are served by `pace schema`, not copied into the athlete folder (call made after the builder check, below): `pace schema <name>` includes the notes text as `plugins.<name>.notes`; the full `pace schema` carries only `has_notes: true|false`, to stay lean.
So the notes always match the installed plugin, work in the repo (where `.claude/skills` is a symlink and `pace init` never runs) as well as in athlete folders, need no file read outside the working directory, and `pace init` and `skills_current` do not change.

Rejected: copying the notes into `.claude/skills/pace/plugins/<name>.md` with `pace init`.
The copy is missing in the repo and between a plugin install and the next `pace init`, and `skills_current` would flip whenever one folder is used by two pace installs with different plugins (the `uv tool` one and the repo venv), each `pace init` removing the other's notes.

### Skill

`pace/skills/pace/SKILL.md` gets, near the command-map line ("Read `reference.md` ..."):
- Groups whose `pace schema` entries carry `plugin` are installed extensions; before using one, read `pace schema <name>`, including its `plugins.<name>.notes` when set.
  Plugin notes never relax the Writes rule.
  Never run a `human_only` command; on a plugin command's `auth_required`, ask the user to run the login its hint names.

And in Writes, the first line covers plugin writes: commands with `"write": true` or, for plugins, `"local_write": true` need the dry-run and explicit yes.
`tests/test_skill.py::test_writes_section_complete` skips entries tagged `plugin`.

### Tests

- A new root `conftest.py` keeps the real `discover` as `REAL_DISCOVER` and replaces it with "no entry points" at import time, before any test imports `pace.cli`, so an installed plugin does not change the suite (issue #4 finding 8); being at the root, it covers future `plugins/<pkg>/tests` too.
- `test_installed_plugins_load`: runs `REAL_DISCOVER()` through `load_plugins` on a fresh app and asserts every status is `loaded`; with no plugin installed it checks nothing. This is what catches a core change that breaks a first-party plugin, once `uv sync --all-packages` installed it.
- Test fixtures that attach plugins to `pace.cli.app` restore `app.registered_groups`, the registry and `exporter._root`'s cache on teardown.
- New `tests/test_plugins.py`, with fake entry points and an in-test `Plugin`: loaded plugin in `--help` and schema (tag, group help, `plugins` block, `pace schema <plugin>`); load failure; non-`Plugin` object; `SystemExit` at import; import-time print lands on stderr; built-in name clash; plugin-plugin clash; declared/actual mismatch both ways; invalid entry (including `commands` not a list, an entry not a dict, declared `flags`/`args` that differ from the command, a write without `--dry-run`, `exportable: true`); invalid or duplicate name; a parameter type Typer cannot build (`failed`, and built-ins still work); help from a callback docstring; missing help or notes file refused; `--verbose` logs non-loaded statuses; `main()` turns a stray `RuntimeError` into an `internal` envelope; `data_dir`/`secrets_dir` modes; `run_call` dry run, success and error.
- `tests/test_plugins.py` also: `notes` only in `pace schema <plugin>`, `has_notes` in the full schema.
- `secrets_dir` writes `secrets/.gitignore` once, and `git check-ignore` in a temp repo confirms a token file under it is ignored.
- `tests/test_writes.py`: `run_write` unchanged.

### Docs

`docs/PLUGINS.md` rewritten:
- The `Plugin` contract, with the MyWhoosh-shaped minimal example, and the entry validation rules.
- What pace offers plugins: `envelope.run/fail/Result/PaceError`, `writes.run_call`, `DRY_RUN_OPT`, `plugins.data_dir/secrets_dir`, `upload.upload_file`; Garmin reads through `safe_call`/`cached_call` with a `key_prefix` of the plugin name. No compatibility promise beyond "first-party plugins are tested with pace".
- Layout of a first-party plugin as a workspace member (`plugins/<package>/`, `[tool.uv.sources] pace-cli = { workspace = true }`, `uv sync --all-packages` to develop).
- Install for users: `uv tool install --python 3.14 git+https://github.com/gIsaak/pace --with "<pkg> @ git+https://github.com/gIsaak/pace#subdirectory=plugins/<pkg>"`; remove with the same install without `--with` (`--force`), then delete `.pace/plugins/<name>/` to drop its login.
  Before writing whether `uv tool upgrade pace-cli` keeps `--with` plugins, check it with a throwaway local package and write what was found.
  Run that check with `UV_TOOL_DIR` and `UV_TOOL_BIN_DIR` pointed at temporary directories, so the real `pace-cli` tool install is never touched.
  Check the install command itself the same way, from a throwaway local git repo laid out as a workspace (core package plus a member under `plugins/` whose `pace-cli`-like dependency has `{ workspace = true }`): uv may see two different sources for the core package and refuse. If it does, document the command that works, and note the fix the plugin PR must make.
- Pre-merge check for first-party plugins: `uv sync --all-packages && .venv/bin/python -m pytest -q` (there is no CI).
- Error handling: where load failures show (`--verbose`, `pace schema` `plugins`).
- Fix the list rendering; link `PLUGINS.md` from the README.

### Follow-up outside the code

Reply on GitHub issue #4 with the decision: plugins live in this repo as uv workspace members, for simplicity, maintainability and first-party plugins first; scope B taken, findings 5 and 6 deferred with the reason; link the PR.
Issues have no threaded replies, so it is one top-level comment, prefixed 🤖. After the PR opens, draft the text, show it to the user, and post it only on their yes.

## Left to the builder

- Exact message texts, the internal shape of the status records, and the helper that walks a Typer tree (reuse one between loader and tests if clean).
- Whether `discover()` lives in `pace.plugins` or is a parameter of `load_plugins`, as long as conftest can stub it before `pace.cli` imports.
