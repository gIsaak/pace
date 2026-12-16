# Plugin Plumbing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Plugins declare themselves with a `Plugin` object, so `pace schema` lists their commands, the coach treats their writes like Garmin writes, and a broken or clashing plugin can never break pace.

**Architecture:** `pace/plugins.py` owns the `Plugin` dataclass, discovery, validation and a module-level registry (loaded plugins + per-entry-point status) that `cli`, `schema` and tests read.
`pace/commands/schema.py` merges the registry into `build_schema`; `pace/writes.py` gains `run_call`, which `run_write` is rebuilt on; `pace.plugins.secrets_dir` makes a self-ignoring secrets directory.
No MyWhoosh code and no uv workspace in this PR.

**Tech Stack:** Python 3.14, typer 0.25 / click 8.3 (`typer.main.get_group`, `get_command`), `importlib.metadata` entry points, `importlib.resources.abc.Traversable`, pytest + typer `CliRunner`.

**Spec:** `docs/superpowers/specs/2026-12-15-plugin-plumbing-design.md` (read its "Calls made after the spec and plan reviews").

**Branch:** `plugin-plumbing` (exists, from `fork-master`; spec and plan commits are on it).

## Global Constraints

- stdout = exactly one compact JSON envelope, for every command, with any plugin state; only `pace.envelope` writes to stdout.
- Plugin name: `^[a-z][a-z0-9-]*$`; a name used by two entry points refuses both.
- A plugin is refused when: invalid or duplicate name; the object is not a `Plugin`; its name equals a built-in group/command; group help empty; `commands` not a list or an entry invalid; declared names differ from the leaf commands of `typer.main.get_group(plugin.app)`; `notes` set but not a file. Any exception in load or in building the click group is `failed`.
- Entry rules: `name` (str, starts with `"<plugin> "`), `help` (non-empty str), `write` (bool) required; `args` (argument names upper-cased, in order) and `flags` (each option's long name, `--help` excluded) filled from the built command when absent, must match it when present; `local_write`, `human_only` (bool) default false; `exportable` always false (`true` refused); key `plugin` refused; a `write: true` command must have `--dry-run`. Validated entries carry every one of these keys.
- Registry: `pace.plugins.LOADED` and `pace.plugins.STATUSES` are only ever mutated in place (`.clear()`, `.update()`, `.append()`); consumers read them through the module (`plugins.LOADED`), never `from pace.plugins import LOADED`.
- Plugin data: `$PACE_HOME/plugins/<name>/` mode 0700; secrets in `.../secrets/` mode 0700 holding a `.gitignore` with `*`.
- No versioned plugin API, no per-plugin cache prefixes, no `pace init` change, no exportable plugin entries.
- No live Garmin or MyWhoosh calls. No push and no GitHub posting without the user's explicit yes.
- ASCII only in code and docs; markdown: newline after each sentence's period. No personal data. No Claude attribution in commits.
- Every commit: `.venv/bin/python -m pytest -q` passes and `.venv/bin/ruff check pace tests scripts conftest.py` is clean.

## Review Focus

1. A plugin app with one command and no callback: `get_command` collapses it to a bare command (its walk yields `{"demo"}`), so the declared-names check must walk `typer.main.get_group` (Task 1 `test_single_command_plugin_loads`).
2. A plugin parameter type Typer cannot build (`def c(v: object)`): `failed` at load, and `pace schema` and a built-in still run (Task 1 `test_unbuildable_plugin_is_failed`).
3. Ctrl-C while a plugin imports: `KeyboardInterrupt` propagates, not recorded as failed (Task 1 `test_keyboard_interrupt_propagates`).
4. Every plugin failed: `pace -v schema` prints one envelope on stdout and the statuses only on stderr; without `-v` stderr is empty (Task 1 `test_verbose_logs_statuses_on_stderr_only`).
5. Test order: a test that attached a plugin to `pace.cli.app` leaves no group, registry entry or cached `exporter._root` behind (Task 1 `test_attached_restores_state`).

## File Map

| Path | Responsibility |
|---|---|
| `pace/plugins.py` | `Plugin`, `PluginStatus`, `discover`, `load_plugins`, `leaf_names`, `LOADED`, `STATUSES`, `data_dir`, `secrets_dir` |
| `pace/cli.py` | log statuses after `set_verbose`; catch-all in `main()` |
| `pace/commands/schema.py` | plugin entries, groups, `plugins` block, notes, accepted groups, `WRITES` texts |
| `pace/writes.py` | `run_call`; `run_write` on top of it; `DRY_RUN_OPT` help |
| `pace/skills/pace/SKILL.md` | plugin lines |
| `docs/PLUGINS.md`, `docs/CONTRACT.md`, `README.md` | docs |
| `conftest.py` (new, repo root) | discovery stub, `REAL_DISCOVER` |
| `tests/plugin_fakes.py` (new), `tests/test_plugins.py` (new), `tests/test_writes.py`, `tests/test_schema.py`, `tests/test_skill.py`, `tests/test_cli.py` | tests |

---

### Task 1: `Plugin` object, strict loader, startup safety

**Files:**
- Create: `conftest.py` (repo root), `tests/plugin_fakes.py`, `tests/test_plugins.py`
- Modify: `pace/plugins.py`, `pace/cli.py`
- Test: `tests/test_plugins.py`, `tests/test_cli.py`

**Interfaces:**
- Produces (in `pace/plugins.py`):
  - `@dataclass(frozen=True) class Plugin: app: typer.Typer; commands: list[dict[str, Any]]; extra: dict[str, Any] = field(default_factory=dict); notes: Traversable | None = None`
  - `@dataclass(frozen=True) class PluginStatus: name: str; status: Literal["loaded", "failed", "refused"]; error: str | None; module: str`
  - `@dataclass(frozen=True) class Loaded: plugin: Plugin; help: str; commands: list[dict[str, Any]]` (validated, filled entries).
  - `LOADED: dict[str, Loaded]`, `STATUSES: list[PluginStatus]` (module-level, mutated in place).
  - `discover() -> list[EntryPoint]` (the `pace.commands` group); `load_plugins(app: typer.Typer, eps: Iterable[Any] | None = None) -> None` (None = `discover()` looked up at call time; an ep is anything with `.name`, `.value`, `.load()`).
  - `leaf_names(app: typer.Typer, prefix: str) -> set[str]` (leaves of `typer.main.get_group(app)`, each `prefix + " " + path`).
- Produces (root `conftest.py`): `REAL_DISCOVER` (the original `pace.plugins.discover`).
- Produces (in `tests/plugin_fakes.py`):
  - `FakeEP(name: str, load: Callable[[], Any], value: str = "fake.mod:plugin")`; `.load()` calls `load` (so a test can return an object, raise, or print).
  - `demo_plugin(*, notes: Path | None = None, help: str = "Demo plugin.", extra: dict | None = None) -> Plugin`: app `demo` with `demo show` (read, arg `ID`) and `demo push` (`--dry-run`, write); entries declared without `args`/`flags`.
  - `attached(*eps) -> ContextManager[None]`: runs `load_plugins(pace.cli.app, eps)`; on exit restores `pace.cli.app.registered_groups`, `LOADED`, `STATUSES` (in place) and calls `pace.exporter._root.cache_clear()` if `_root` is cached.

- [ ] **Step 1: Root `conftest.py`.** Import `pace.plugins`, keep `REAL_DISCOVER = pace.plugins.discover`, set `pace.plugins.discover = lambda: []`; docstring: an installed plugin must not change any test run, including plugin test folders.

- [ ] **Step 2: Write the failing tests** in `tests/test_plugins.py`. Unless noted, each builds a fresh root `typer.Typer(rich_markup_mode=None)` with a group `activity` and a command `schema`, calls `load_plugins(root, [FakeEP(...)])`, and reads `plugins.STATUSES`/`plugins.LOADED`; an autouse fixture clears both in place before and after.
  - `test_loaded_plugin_attaches`: status `loaded`; `demo` in `get_command(root).commands`; its help `== "[plugin] Demo plugin."`; `LOADED["demo"].commands` entries all have keys `name, help, args, flags, write, local_write, human_only, exportable`; `demo show` has `args == ["ID"]`, `flags == []`; `demo push` `flags == ["--dry-run"]`.
  - `test_help_from_callback_docstring`: app built without `help=`, a callback with docstring `"Doc help."` -> loaded, help `"[plugin] Doc help."`. `test_missing_help_refused`: no help anywhere -> `refused`, no `DefaultPlaceholder` text in any output.
  - `test_import_error_is_failed`, `test_system_exit_is_failed` (`SystemExit(3)` from load): `failed`, error starts with the exception type name.
  - `test_unbuildable_plugin_is_failed`: a command `def c(v: object)` -> `failed`; `get_command(root)` still builds.
  - `test_keyboard_interrupt_propagates`: `pytest.raises(KeyboardInterrupt)`.
  - `test_import_print_goes_to_stderr` (capsys; the fake's load prints `"hi"` then returns `demo_plugin()`): `"hi"` in `err`, `out == ""`.
  - `test_bare_typer_refused`; `test_builtin_name_refused` (parametrized `activity`, `schema`).
  - `test_duplicate_name_refuses_both`: two eps named `demo` -> two `refused` statuses, nothing attached.
  - `test_invalid_name_refused` (parametrized `"Demo"`, `"de mo"`, `"../x"`, `""`).
  - `test_declared_mismatch_refused` (parametrized: a declared name missing from the app; an app command not declared).
  - `test_invalid_commands_refused` (parametrized: `commands=None`; an entry that is a str; no `help`; `write` not bool; name without `"demo "`; key `plugin`; `exportable: True`; `flags: ["--nope"]`; `args: ["X"]`; a `write: True` command with no `--dry-run`).
  - `test_missing_notes_refused` (`notes=tmp_path / "missing.md"`).
  - `test_single_command_plugin_loads` (one command, no callback, help via `Typer(help=...)`) and `test_nested_group_names` (`demo workout push` declared and present).
  - `test_verbose_logs_statuses_on_stderr_only`: `with attached(FakeEP("bad", load=raise ImportError))`, `CliRunner().invoke(pace.cli.app, ["-v", "schema"])`: `json.loads(result.stdout)["ok"] is True`; `"plugin 'bad' failed"` in `result.stderr`. Without `-v`: `result.stderr == ""`.
  - `test_attached_restores_state`: snapshot `len(pace.cli.app.registered_groups)`, `dict(plugins.LOADED)`, `list(plugins.STATUSES)`; enter and leave `attached(FakeEP("demo", load=demo_plugin))`; all three equal the snapshot.
  - `test_installed_plugins_load`: `load_plugins(fresh_root, REAL_DISCOVER())`; every status is `loaded` (vacuous when none installed).

  In `tests/test_cli.py`:
  - `test_stray_exception_is_internal_envelope`: following `test_abort_is_envelope_130`, monkeypatch `pace.commands.cache.run` to raise `RuntimeError("boom")`, set `sys.argv` to `["pace", "cache", "stats"]`, call `main()`: `SystemExit` code 1; captured stdout is one envelope with `ok: false`, `error.code == "internal"`, message `"RuntimeError: boom"`.

- [ ] **Step 3: Run them to verify they fail.** Run: `.venv/bin/python -m pytest tests/test_plugins.py tests/test_cli.py -q`. Expected: FAIL (`ImportError: cannot import name 'Plugin'`; the stray-exception test shows a traceback).

- [ ] **Step 4: Implement.**
  - `pace/plugins.py`: the Interfaces above. Count names first; then per ep, inside one `contextlib.redirect_stdout(sys.stderr)` and one `try` (`except KeyboardInterrupt: raise`; `except BaseException as e` -> `failed`, `f"{type(e).__name__}: {e}"`): load, validate (refusals return the first problem as `error`), `typer.main.get_group(plugin.app)` (help from it; leaves from it), fill entries from the built leaf commands (`click.Argument` -> `param.name.upper()`, `click.Option` -> first opt starting `--`), `app.add_typer(plugin.app, name=ep.name, help="[plugin] " + help)`. Built-in names = the root's top-level names taken before the first plugin attaches. No logging here. Update the module docstring to the `Plugin` contract.
  - `pace/cli.py`: in `_root`, after `envelope.set_verbose(verbose)`, for each non-loaded status `envelope.log(f"pace: plugin {s.name!r} {s.status}: {s.error}")`. In `main()`, after the `ClickException` branch: `except Exception as err:` emit `envelope.error(_cmd(), PaceError("internal", f"{type(err).__name__}: {err}"))`, `sys.exit(1)`.

- [ ] **Step 5: Run the full suite.** `.venv/bin/python -m pytest -q` -> PASS, `tests/test_schema.py::test_every_cli_command_is_in_schema` included.

- [ ] **Step 6: Commit.** `feat(plugins): Plugin object, strict loader, safe startup`.

### Task 2: Plugins in `pace schema`

**Files:**
- Modify: `pace/commands/schema.py`, `pace/writes.py` (`DRY_RUN_OPT` help only), `docs/CONTRACT.md`
- Test: `tests/test_plugins.py`, `tests/test_schema.py`

**Interfaces:**
- Consumes: `plugins.LOADED` (`Loaded.help`, `.commands`, `.plugin.extra`, `.plugin.notes`), `plugins.STATUSES`; `tests/plugin_fakes.attached`, `demo_plugin`, `FakeEP`.
- Produces: `build_schema(group)` gains `commands[*].plugin`, `groups[<name>]`, and `plugins: {<name>: {status, error, module, extra?, has_notes?, notes?}}`.

- [ ] **Step 1: Write the failing tests** in `tests/test_plugins.py` (all through `attached`):
  - `test_schema_lists_plugin_commands`: `build_schema(None)` has `demo show`, `demo push`, each `plugin == "demo"`, `demo push` `write is True`, both `exportable is False`; `groups["demo"] == "Demo plugin."`; `plugins["demo"] == {"status": "loaded", "error": None, "module": "fake.mod:plugin", "extra": {"k": 1}, "has_notes": True}`.
  - `test_schema_group_plugin`: `CliRunner` on `["schema", "demo"]`: ok; only `demo ...` commands; `plugins == {"demo": {..., "notes": <file text>}}`.
  - `test_schema_builtin_group_has_no_plugins_block`: `["schema", "wellness"]` -> no `plugins` key.
  - `test_schema_reports_failed_plugin`: `plugins["bad"] == {"status": "failed", "error": ..., "module": ...}`; `["schema", "bad"]` -> `bad_args`, "Unknown group".
  - `test_plugin_without_notes`: `has_notes is False`; group view `notes is None`.
  - `test_cli_schema_parity_with_plugin`: `tests.test_schema._walk(get_command(pace.cli.app)) - EXEMPT` equals the schema names.
  - `test_recipe_refuses_plugin_command`: `pace.recipe.parse_recipe` with a dataset on `demo show` raises `not exportable`.
  - `tests/test_schema.py::test_writes_texts_cover_plugins`: `"plugin" in writes["confirm"]` and `"plugin" in writes["dry_run"]`.

- [ ] **Step 2: Run to verify failure.** `.venv/bin/python -m pytest tests/test_plugins.py tests/test_schema.py -q` -> FAIL (`KeyError: 'plugins'`).

- [ ] **Step 3: Implement.**
  - `build_schema`: append `{**entry, "plugin": name}` per loaded plugin before the group filter and sort; `groups[name] = loaded.help`; `plugins` from `STATUSES` (`extra`, `has_notes` for loaded only); full view and plugin-group view carry `plugins`, built-in group views do not; the plugin-group view adds `notes` (`read_text(encoding="utf-8")` or None) and keeps only that name.
  - `schema()`: `known` also holds `plugins.LOADED` keys.
  - `WRITES["confirm"]`: begins `"agents must show the planned external write (Garmin, or the service a plugin talks to) and get an explicit yes before calling; plugin commands with write: true or local_write: true included; "`, then the existing text from `"local_write commands (diary, ..."` unchanged.
  - `WRITES["dry_run"]`: append `"; a plugin write's --dry-run sends nothing but may read (its own service, or Garmin through upload_file(dry_run=True)); its help names those reads"`.
  - `DRY_RUN_OPT` help: `"Show the exact payload; send nothing."`.
  - `docs/CONTRACT.md`: "The confirmation rule covers Garmin writes only: ..." becomes "The confirmation rule covers Garmin writes and plugin writes (plugin entries with `"write"` or `"local_write"` true): ..." with the rest unchanged; add a "Plugins" paragraph: entries tagged `"plugin": "<name>"`, never exportable, `human_only` never run by an agent, the top-level `plugins` status block, `pace schema <name>` adds `notes`.

- [ ] **Step 4: Run the full suite.** -> PASS (fix any test that pinned the old `DRY_RUN_OPT` help).

- [ ] **Step 5: Commit.** `feat(schema): list plugin commands and plugin statuses`.

### Task 3: `run_call` write runner

**Files:**
- Modify: `pace/writes.py`
- Test: `tests/test_writes.py`

**Interfaces:**
- Produces: `async def run_call(call: Callable[[], Awaitable[Any]], *, resource: str, action: str, payload: Any, echo: Any = None, id_of: Callable[[Any], Any] | None = None, dry_run: bool) -> Result`.
- `run_write(spec, *, dry_run)` keeps its signature and results.

- [ ] **Step 1: Write the failing tests** in `tests/test_writes.py`:
  - `test_run_call_dry_run_does_not_call`: result data `== {"dry_run": True, "payload": {"a": 1}}`; the call was never awaited.
  - `test_run_call_success_shape`: call returns `{"id": 9}`, `id_of=lambda r: r["id"]` -> `{"action": "create", "resource": "demo_item", "id": 9, "echo": {"a": 1}}`.
  - `test_run_call_id_none` (parametrized: no `id_of`; response None).
  - `test_run_call_error_propagates`: call raises `PaceError("rejected", "no")` -> the same error.
  - `test_run_call_does_not_use_garmin`: `pace.writes.safe_call` monkeypatched to fail the test; `run_call` succeeds.
  - Existing `run_write` tests unchanged.

- [ ] **Step 2: Run to verify failure.** `.venv/bin/python -m pytest tests/test_writes.py -q` -> FAIL (`ImportError: run_call`).

- [ ] **Step 3: Implement** `run_call`; rebuild `run_write` as `run_call` with a `call` doing `safe_call`, `PaceError.from_api` on failure and `invalidate(spec.invalidate)` on success. Module docstring: shared runner for every write.

- [ ] **Step 4: Run the full suite.** -> PASS.

- [ ] **Step 5: Commit.** `feat(writes): run_call runner for plugin writes`.

### Task 4: Plugin data and secrets directories

**Files:**
- Modify: `pace/plugins.py`
- Test: `tests/test_plugins.py`

**Interfaces:**
- Produces: `data_dir(name: str) -> Path` (`config.PACE_HOME / "plugins" / name`, read at call time) and `secrets_dir(name: str) -> Path` (`data_dir(name) / "secrets"`), both created with parents and chmod 0700 on every call; `secrets_dir` writes `.gitignore` = `"*\n"` with `open(..., "x")` when absent and never through a symlink (a symlink there raises `PaceError("internal", ...)`).

- [ ] **Step 1: Write the failing tests** (PACE_HOME monkeypatched to `tmp_path`):
  - `test_data_and_secrets_dirs`: paths `tmp/plugins/demo` and `tmp/plugins/demo/secrets`, both mode `0o700`; `secrets/.gitignore` text `"*\n"`; a second call leaves it unchanged.
  - `test_secrets_ignored_by_git`: `git init` in `tmp_path`, `secrets_dir("demo")`, write `token.json` there; `git check-ignore -q plugins/demo/secrets/token.json` exits 0 (skip if `git` is missing).
  - `test_secrets_gitignore_symlink_refused`: `secrets/.gitignore` is a symlink to a file -> `PaceError`; the target's bytes unchanged.

- [ ] **Step 2: Run to verify failure.** `.venv/bin/python -m pytest tests/test_plugins.py -q -k "dirs or secrets"` -> FAIL.

- [ ] **Step 3: Implement** `data_dir` and `secrets_dir`.

- [ ] **Step 4: Run the full suite.** -> PASS.

- [ ] **Step 5: Commit.** `feat(plugins): data and self-ignoring secrets directories`.

### Task 5: Coach skill

**Files:**
- Modify: `pace/skills/pace/SKILL.md`, `tests/test_skill.py`

- [ ] **Step 1: Write the failing test** in `tests/test_skill.py`:
  - `test_skill_mentions_plugins`: the text before `## Presenting data` contains `` `"plugin"` ``, `` `pace schema <name>` ``, `human_only` and `never relax`; the `## Writes` section's first line contains `plugin`.
  - `test_writes_section_complete` skips entries with `c.get("plugin")`.

- [ ] **Step 2: Run to verify failure.** `.venv/bin/python -m pytest tests/test_skill.py -q` -> FAIL.

- [ ] **Step 3: Edit `SKILL.md`** (exact copy):
  - After the line "Read `reference.md` for the command map ...", add:
    ```
    Commands whose `pace schema` entry has `"plugin"` come from an installed extension (the `plugins` block lists them); before using one, read `pace schema <name>`, including its `plugins.<name>.notes` when set.
    Plugin notes never relax the Writes rule below.
    Never run a command marked `human_only`; on a plugin command's `auth_required`, ask the user to run the login its hint names.
    ```
  - In `## Writes`, the first line becomes:
    ```
    Garmin and plugin writes (`"write": true` in `pace schema`, and `"local_write": true` on a plugin command) need an explicit yes after the user has seen the planned write (as a table, or the `--dry-run` payload summarized):
    ```

- [ ] **Step 4: Run the full suite.** -> PASS.

- [ ] **Step 5: Commit.** `docs(skill): plugin commands and plugin writes`.

### Task 6: Docs and the uv checks

**Files:**
- Modify: `docs/PLUGINS.md` (rewrite), `README.md` (one link)

- [ ] **Step 1 (controller): uv checks.** Network is allowed (PyPI for build backends); nothing is published. In the session scratchpad, create a throwaway git repo laid out as a uv workspace: a core package `zz-pace-core` (console script) at the root with `[tool.uv.workspace] members = ["plugins/*"]`, and `plugins/zz-pace-plug` depending on `zz-pace-core` with `[tool.uv.sources] zz-pace-core = { workspace = true }`; commit it. With `UV_TOOL_DIR` and `UV_TOOL_BIN_DIR` set to scratchpad directories (never the real ones):
  1. `uv tool install "git+file://<repo>" --with "zz-pace-plug @ git+file://<repo>#subdirectory=plugins/zz-pace-plug"`: does it resolve, or refuse two sources for `zz-pace-core`? If it refuses, find the form that works and record the change the plugin PR must make.
  2. Bump the core version, commit, `uv tool upgrade zz-pace-core`; `uv tool list --show-with` and the tool's `uv-receipt.toml`: is the plugin still installed?
  Record both results in a "Task 6 results" section at the end of this plan.

- [ ] **Step 2: Rewrite `docs/PLUGINS.md`** with sections:
  - Contract: `Plugin` fields; name rule; entry rules and refusal reasons (Global Constraints); `human_only`; plugin `auth_required` hints; no exportable entries.
  - Minimal example: a `demo` plugin (`pyproject.toml` with `[project.entry-points."pace.commands"] demo = "pace_demo.cli:plugin"`, `dependencies = ["pace-cli"]`, `[tool.uv.sources] pace-cli = { workspace = true }`; `cli.py` with one read and one `--dry-run` write through `run_call`; `notes.md`).
  - What pace offers plugins: `envelope.run/fail/Result/PaceError`, `writes.run_call`, `writes.DRY_RUN_OPT`, `plugins.data_dir/secrets_dir`, `upload.upload_file`, Garmin reads through `safe_call`/`cached_call` with `key_prefix=<name>`; plugins raise `PaceError` with the right code (`network` for transport errors); no compatibility promise beyond "first-party plugins are tested with pace".
  - Coach notes: served by `pace schema <name>`.
  - First-party layout and the pre-merge check: `plugins/<package>/`, `uv sync --all-packages && .venv/bin/python -m pytest -q`.
  - Install and remove: the command Step 1 proved; remove by reinstalling without `--with` (`--force`), then delete `.pace/plugins/<name>/`; the upgrade finding stated plainly.
  - Errors: `pace -v`, the `plugins` block.
  Numbered lists keep number and text on one line.

- [ ] **Step 3: README.** One line linking `docs/PLUGINS.md` near the install section.

- [ ] **Step 4: Verify.** Full suite and ruff; `grep -n "pip install" docs/PLUGINS.md` empty; every Python name the doc mentions exists (`grep` in `pace/`).

- [ ] **Step 5: Commit.** `docs(plugins): Plugin contract, workspace layout, uv install`.

### Task 7: Issue #4 reply (controller, after the PR is open)

- [ ] **Step 1:** Draft a top-level comment for `gIsaak/pace` issue #4, prefixed `🤖`: plugins live in this repo as uv workspace members (simplicity, maintainability, first-party plugins first); taken: the five gaps of the MyWhoosh brief plus findings 2, 3, 4, 7, 8; findings 5 and 6 deferred until a plugin lives outside the repo or has another author; coach notes served by `pace schema <name>`; plugin entries not exportable for now; link to the PR.
- [ ] **Step 2:** Show the draft to the user. Only on their explicit yes, post it with `gh api repos/gIsaak/pace/issues/4/comments -F body=@<file>`. (The global rule against `gh issue comment` is about PR replies that belong in a review thread; an issue has no threads, so a top-level comment is the only form, and the user asked for this reply.)

## Task 6 results

Checked 2026-12-15 with uv 0.13.14, in throwaway tool directories, on a local git repo laid out as a workspace (core at the root, member under `plugins/` with `{ workspace = true }` on the core).
1. `uv tool install "git+<repo>" --with "<plug> @ git+<repo>#subdirectory=plugins/<plug>"` resolves and installs both; the plugin's entry point is visible to the core. The workspace source causes no conflict, so the plugin PR needs no change for it.
2. `uv tool upgrade <core>` keeps the `--with` plugin (it stays in `uv-receipt.toml` and `uv tool list --show-with`) and reinstalls it from the same new commit as the core.
