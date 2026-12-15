# Plugin Plumbing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Plugins declare themselves with a `Plugin` object, so `pace schema` lists their commands, the coach treats their writes like Garmin writes, and a broken or clashing plugin can never break pace.

**Architecture:** `pace/plugins.py` owns the `Plugin` dataclass, discovery, validation and a module-level registry (loaded plugins + per-entry-point status) that `cli`, `schema` and tests read.
`pace/commands/schema.py` merges the registry into `build_schema`; `pace/writes.py` gains `run_call`, which `run_write` is rebuilt on; `pace/initfolder.py` git-ignores plugin secrets.
No MyWhoosh code and no uv workspace in this PR.

**Tech Stack:** Python 3.14, typer/click (`typer.main.get_group`, `get_command`), `importlib.metadata` entry points, `importlib.resources.abc.Traversable`, pytest + typer `CliRunner`.

**Spec:** `docs/superpowers/specs/2026-12-15-plugin-plumbing-design.md`.

**Branch:** `plugin-plumbing` (exists, from `fork-master`; the spec commit is on it).

## Global Constraints

- stdout = exactly one compact JSON envelope, for every command, with any plugin state; only `pace.envelope` writes to stdout.
- A plugin is refused when: the object is not a `Plugin`; its name equals a built-in group/command or an already loaded plugin; a command entry is invalid; an entry is `exportable` and `write` or `local_write`; declared names differ from the app's leaf commands.
- Entry rules: `name` (str, starts with `"<plugin> "`), `help` (non-empty str), `write` (bool) required; `args`, `flags` (list of str), `local_write`, `exportable` (bool) optional, `exportable` default false; key `plugin` is refused (pace sets it).
- Plugin data: `$PACE_HOME/plugins/<name>/` mode 0700; secrets in `$PACE_HOME/plugins/<name>/secrets/` mode 0700; `.pace/.gitignore` gets `plugins/*/secrets/`.
- No versioned plugin API, no per-plugin cache prefixes, no `pace init` copy of coach notes (spec Non-goals and Coach notes).
- No live Garmin or MyWhoosh calls. No push and no GitHub posting without the user's explicit yes.
- ASCII only in code and docs; markdown: newline after each sentence's period. No personal data. No Claude attribution in commits.
- Every commit: `.venv/bin/python -m pytest -q` passes and `.venv/bin/ruff check pace tests scripts` is clean.

## Review Focus

1. A plugin app with a single command and no callback: Typer collapses it to a bare `Command`, so walking it with `get_command` finds no leaves; the walk must use `typer.main.get_group` (Task 1 test `test_single_command_plugin_loads`).
2. A nested plugin group (`demo workout push`): three-level names must match the declaration (Task 1 test `test_nested_group_names`).
3. Ctrl-C while a plugin imports: `KeyboardInterrupt` must propagate, not be recorded as a failed plugin (Task 1 test `test_keyboard_interrupt_propagates`).
4. Every plugin failed: `pace --help`, `pace schema` and `pace -v schema` still print one envelope; statuses only on stderr, only with `-v` (Task 1 test `test_verbose_logs_statuses_on_stderr_only`).
5. An existing folder whose `.pace/.gitignore` is a symlink, or already holds the secrets line: never written through, never duplicated (Task 4 tests).

## File Map

| Path | Responsibility |
|---|---|
| `pace/plugins.py` | `Plugin`, `PluginStatus`, `discover`, `load_plugins`, `LOADED`, `STATUSES`, `data_dir`, `secrets_dir` |
| `pace/cli.py` | log statuses after `set_verbose`; catch-all in `main()`; plugin help prefix |
| `pace/commands/schema.py` | plugin entries, groups, `plugins` block, notes, accepted groups, `WRITES` texts |
| `pace/writes.py` | `run_call`; `run_write` on top of it |
| `pace/initfolder.py` | gitignore line for plugin secrets |
| `pace/skills/pace/SKILL.md` | plugin lines |
| `docs/PLUGINS.md`, `README.md`, `docs/CONTRACT.md` | docs |
| `tests/conftest.py`, `tests/plugin_fakes.py` (new), `tests/test_plugins.py` (new), `tests/test_writes.py`, `tests/test_init.py`, `tests/test_schema.py`, `tests/test_skill.py`, `tests/test_cli.py` | tests |

---

### Task 1: `Plugin` object, strict loader, startup safety

**Files:**
- Modify: `pace/plugins.py`, `pace/cli.py`, `tests/conftest.py`
- Create: `tests/plugin_fakes.py`, `tests/test_plugins.py`
- Test: `tests/test_plugins.py`, `tests/test_cli.py`

**Interfaces:**
- Produces (in `pace/plugins.py`):
  - `@dataclass(frozen=True) class Plugin: app: typer.Typer; commands: list[dict[str, Any]]; extra: dict[str, Any] = field(default_factory=dict); notes: Traversable | None = None`
  - `@dataclass(frozen=True) class PluginStatus: name: str; status: Literal["loaded", "failed", "refused"]; error: str | None; module: str`
  - `LOADED: dict[str, Plugin]` and `STATUSES: list[PluginStatus]` (module-level, filled by `load_plugins`).
  - `discover() -> list[EntryPoint]` (the `pace.commands` group); `load_plugins(app: typer.Typer, eps: Iterable[Any] | None = None) -> None` (None = `discover()`; an ep is anything with `.name`, `.value`, `.load()`).
  - `leaf_names(app: typer.Typer, prefix: str) -> set[str]` (walks `typer.main.get_group(app)`; reused by schema tests).
- Produces (in `tests/plugin_fakes.py`): `FakeEP(name, value, obj_or_exc)` whose `.load()` returns the object or raises it; `demo_plugin(**over) -> Plugin` (a Typer app `demo` with `demo show` (read, exportable) and `demo push` (`--dry-run`, write), notes from a tmp file when asked); fixture `attached(app, eps)` context manager that runs `load_plugins` on `pace.cli.app` and restores `app.registered_groups`, `LOADED` and `STATUSES` afterwards.

- [ ] **Step 1: Stub discovery suite-wide.** In `tests/conftest.py`, at module top (before anything imports `pace.cli`): `import pace.plugins` and set `pace.plugins.discover = lambda: []`, with a comment that an installed plugin must not change the suite.

- [ ] **Step 2: Write the failing tests** in `tests/test_plugins.py` (each builds a fresh root `typer.Typer` with one built-in group `activity` and command `schema`, then calls `load_plugins(root, [FakeEP(...)])`, and reads `STATUSES`/`LOADED`; an autouse fixture clears both):
  - `test_loaded_plugin_attaches`: status `loaded`, `demo` in `get_command(root).commands`, group help `"[plugin] "` + the app's own help.
  - `test_import_error_is_failed`, `test_system_exit_is_failed` (`SystemExit(3)` at load): status `failed`, error names the exception; no raise.
  - `test_keyboard_interrupt_propagates`: `pytest.raises(KeyboardInterrupt)`.
  - `test_import_print_goes_to_stderr` (capsys; the ep's `load` prints `"hi"`): `"hi"` in `err`, `out == ""`.
  - `test_bare_typer_refused`, `test_builtin_name_refused` (names `activity` and `schema`), `test_duplicate_plugin_refused` (second ep same name): status `refused`, not attached, first one kept.
  - `test_declared_mismatch_refused` (parametrized: a declared name missing from the app; an app command not declared).
  - `test_invalid_entry_refused` (parametrized: no `help`; `write` not bool; name without `"demo "` prefix; key `plugin` present; `flags` not a list of str).
  - `test_exportable_write_refused`.
  - `test_single_command_plugin_loads` (app with one command, no callback) and `test_nested_group_names` (`demo workout push` declared and present).
  - `test_verbose_logs_statuses_on_stderr_only`: with a failed fake attached to `pace.cli.app` through `attached`, `CliRunner()` on `["-v", "schema"]` (click 8.3 keeps `result.stdout` and `result.stderr` apart): stdout parses as one JSON envelope with `ok: true`; stderr contains `"plugin 'bad'"` and `"failed"`. Without `-v`, stderr is empty.

  In `tests/test_cli.py`:
  - `test_stray_exception_is_internal_envelope`: monkeypatch a command's callback to raise `RuntimeError("boom")`, run `main()` with patched `sys.argv`; `SystemExit` code 1; captured stdout is one envelope with `ok: false`, `error.code == "internal"`, `"RuntimeError: boom"` in the message.

- [ ] **Step 3: Run them to verify they fail.** Run: `.venv/bin/python -m pytest tests/test_plugins.py tests/test_cli.py -q`. Expected: FAIL (`ImportError: cannot import name 'Plugin'`, and the internal-envelope test fails with a traceback).

- [ ] **Step 4: Implement.**
  - `pace/plugins.py`: the Interfaces above. Load each ep under `contextlib.redirect_stdout(sys.stderr)`; `except KeyboardInterrupt: raise`; `except BaseException as e` -> `failed` with `f"{type(e).__name__}: {e}"`. Built-in names = the root's top-level command names taken before the first plugin attaches. Validation returns the first problem as the refusal `error`. Do not log here.
  - `pace/cli.py`: in `_root`, right after `envelope.set_verbose(verbose)`, log each non-loaded status as `pace: plugin {name!r} {status}: {error}`. In `main()`, after the `ClickException` branch, `except Exception as err:` emit `envelope.error(_cmd(), PaceError("internal", f"{type(err).__name__}: {err}"))` and `sys.exit(1)`.
  - Update the `pace/plugins.py` module docstring to the `Plugin` contract.

- [ ] **Step 5: Run the tests.** Run: `.venv/bin/python -m pytest -q`. Expected: all pass, including `tests/test_schema.py::test_every_cli_command_is_in_schema`.

- [ ] **Step 6: Commit.** `git commit -m "feat(plugins): Plugin object, strict loader, safe startup"` with the files above.

### Task 2: Plugins in `pace schema`

**Files:**
- Modify: `pace/commands/schema.py`, `docs/CONTRACT.md`
- Test: `tests/test_plugins.py`, `tests/test_schema.py`

**Interfaces:**
- Consumes: `pace.plugins.LOADED`, `STATUSES`, `leaf_names`; `tests/plugin_fakes.attached`, `demo_plugin`.
- Produces: `build_schema(group)` output gains `commands[*].plugin` for plugin entries, `groups[<name>]`, and top-level `plugins: {<name>: {status, error, module, extra?, has_notes?, notes?}}`.

- [ ] **Step 1: Write the failing tests** in `tests/test_plugins.py`, each with `demo_plugin(notes=...)` attached via `attached`:
  - `test_schema_lists_plugin_commands`: `build_schema(None)` has `demo show` and `demo push`, each `plugin == "demo"`, `demo push` `write is True`, `demo show` `exportable is True`; `groups["demo"]` is the app help; `plugins["demo"] == {"status": "loaded", "error": None, "module": ..., "extra": {...}, "has_notes": True}` (no `notes` key).
  - `test_schema_group_plugin`: `CliRunner` on `["schema", "demo"]`: ok, only `demo ...` commands, `plugins["demo"]["notes"]` equals the notes file text.
  - `test_schema_reports_failed_plugin`: a failed ep: `plugins["bad"] == {"status": "failed", "error": ..., "module": ...}`; `["schema", "bad"]` is `bad_args` "Unknown group".
  - `test_plugin_without_notes`: `has_notes is False`; group view `notes is None`.
  - `test_cli_schema_parity_with_plugin`: with `demo` attached, `leaf_names`-style walk of `pace.cli.app` (reuse `tests/test_schema._walk`) minus `EXEMPT` equals the schema command names.
  - `test_recipe_accepts_exportable_plugin_read`: `pace.recipe.parse_recipe` with a dataset on `demo show` and the schema commands map does not raise; on `demo push` raises `not exportable`.
  - In `tests/test_schema.py`, `test_writes_confirm_covers_plugins`: `"plugin" in build_schema(None)["writes"]["confirm"]`.

- [ ] **Step 2: Run to verify failure.** `.venv/bin/python -m pytest tests/test_plugins.py tests/test_schema.py -q` -> FAIL (`KeyError: 'plugins'`).

- [ ] **Step 3: Implement in `pace/commands/schema.py`.**
  - `build_schema`: append `{**entry, "plugin": name}` for each loaded plugin's entries before the group filter and sort; add `groups[name]` = the plugin app's help; add `plugins` built from `STATUSES`; with `group` set to a loaded plugin, add `notes` (`plugin.notes.read_text(encoding="utf-8")` or None) to that one entry and keep `plugins` to that name.
  - `schema()`: `known` also holds `LOADED` keys.
  - `WRITES["confirm"]`: start with `"agents must show the planned external write (Garmin, or the service a plugin talks to) and get an explicit yes before calling; plugin commands with write: true included; "` then the existing remainder unchanged.
  - `WRITES["dry_run"]`: append `"; plugin writes offer --dry-run through pace.writes.run_call (data.payload = what the plugin would send)"`.
  - `docs/CONTRACT.md`: the sentence "The confirmation rule covers Garmin writes only: ..." becomes "The confirmation rule covers Garmin writes and plugin writes (`"write": true`, plugin entries included): ..." with the rest unchanged; add a short "Plugins" paragraph: plugin entries carry `"plugin": "<name>"`, the top-level `plugins` block reports each discovered plugin's status, `pace schema <name>` adds its `notes`.

- [ ] **Step 4: Run the full suite.** `.venv/bin/python -m pytest -q` -> PASS.

- [ ] **Step 5: Commit.** `feat(schema): list plugin commands and plugin statuses`.

### Task 3: `run_call` write runner

**Files:**
- Modify: `pace/writes.py`
- Test: `tests/test_writes.py`

**Interfaces:**
- Produces: `async def run_call(call: Callable[[], Awaitable[Any]], *, resource: str, action: str, payload: Any, echo: Any = None, id_of: Callable[[Any], Any] | None = None, dry_run: bool) -> Result`.
- `run_write(spec, *, dry_run)` keeps its signature and results.

- [ ] **Step 1: Write the failing tests** in `tests/test_writes.py`:
  - `test_run_call_dry_run_does_not_call`: a call that records invocations; result data `== {"dry_run": True, "payload": {...}}`; zero calls.
  - `test_run_call_success_shape`: call returns `{"id": 9}`, `id_of=lambda r: r["id"]` -> `{"action": "create", "resource": "mywhoosh_workout", "id": 9, "echo": {...}}`.
  - `test_run_call_id_none_without_id_of` and when the response is None.
  - `test_run_call_error_propagates`: call raises `PaceError("rejected", "no")` -> same error raised.
  - `test_run_call_does_not_use_garmin`: monkeypatch `pace.writes.safe_call` to fail the test if called; a successful `run_call` passes.
  - Existing `run_write` tests stay unchanged and must still pass.

- [ ] **Step 2: Run to verify failure.** `.venv/bin/python -m pytest tests/test_writes.py -q` -> FAIL (`ImportError: run_call`).

- [ ] **Step 3: Implement** `run_call`, then rebuild `run_write` as `run_call` with a `call` that does the `safe_call`, raises `PaceError.from_api` on failure and runs `invalidate(spec.invalidate)` on success. Update the module docstring ("Shared runner for every write ...").

- [ ] **Step 4: Run the full suite.** -> PASS.

- [ ] **Step 5: Commit.** `feat(writes): run_call runner for plugin writes`.

### Task 4: Plugin data and secrets directories

**Files:**
- Modify: `pace/plugins.py`, `pace/initfolder.py`
- Test: `tests/test_plugins.py`, `tests/test_init.py`

**Interfaces:**
- Produces: `pace.plugins.data_dir(name: str) -> Path` and `secrets_dir(name: str) -> Path`, both created (parents too) and chmod 0700 on every call, under `config.PACE_HOME` read at call time.
- `initfolder.PLUGIN_SECRETS = "plugins/*/secrets/"`; `GITIGNORE` ends with it.

- [ ] **Step 1: Write the failing tests.**
  - `tests/test_plugins.py::test_data_and_secrets_dirs` (PACE_HOME monkeypatched to tmp): paths are `tmp/plugins/demo` and `tmp/plugins/demo/secrets`, both mode `0o700`, `$PACE_HOME/plugins` exists.
  - `tests/test_init.py::test_new_folder_layout`: expected gitignore list gains `"plugins/*/secrets/"`.
  - `test_existing_gitignore_gets_secrets_line_once`: folder with `.pace/.gitignore` holding the old four lines; `_init` twice -> the file ends with exactly one `plugins/*/secrets/` line and the old lines unchanged.
  - `test_dangling_claude_md_link_is_kept` (existing): still asserts the gitignore symlink is untouched and its target not created.

- [ ] **Step 2: Run to verify failure.** `.venv/bin/python -m pytest tests/test_plugins.py tests/test_init.py -q` -> FAIL.

- [ ] **Step 3: Implement.** In `init_folder`, after `_write_new(data_dir / ".gitignore", ...)`, call `_ensure_line(data_dir / ".gitignore", PLUGIN_SECRETS)`: skip when the path is a symlink or not a regular file; else append `"\n"` (if the file does not end in one) plus the line, unless a line equal to it is present; open with `os.O_APPEND | os.O_NOFOLLOW`.

- [ ] **Step 4: Run the full suite.** -> PASS.

- [ ] **Step 5: Commit.** `feat(plugins): data and secrets directories, git-ignored`.

### Task 5: Coach skill

**Files:**
- Modify: `pace/skills/pace/SKILL.md`, `tests/test_skill.py`

- [ ] **Step 1: Write the failing test** in `tests/test_skill.py`:
  - `test_skill_mentions_plugins`: the text before `## Presenting data` contains `` `"plugin"` `` and `` `pace schema <name>` ``; the `## Writes` section's first line contains `plugin`.
  - Change `test_writes_section_complete` to skip entries with `c.get("plugin")`.

- [ ] **Step 2: Run to verify failure.** `.venv/bin/python -m pytest tests/test_skill.py -q` -> FAIL.

- [ ] **Step 3: Edit `SKILL.md`** (exact copy):
  - After the line "Read `reference.md` for the command map ...", add:
    `Commands whose \`pace schema\` entry has \`"plugin"\` come from an installed extension (the \`plugins\` block lists them); before using one, read \`pace schema <name>\`, including its \`plugins.<name>.notes\` when set.`
  - In `## Writes`, the first line becomes:
    `Garmin and plugin writes (\`"write": true\` in \`pace schema\`, plugin commands included) need an explicit yes after the user has seen the planned write (as a table, or the \`--dry-run\` payload summarized):`

- [ ] **Step 4: Run the full suite.** -> PASS (the ASCII and drift tests in `test_skill.py` included).

- [ ] **Step 5: Commit.** `docs(skill): plugin commands and plugin writes`.

### Task 6: Docs and the `uv tool upgrade` check

**Files:**
- Modify: `docs/PLUGINS.md` (rewrite), `README.md` (one link)

- [ ] **Step 1 (controller): check `uv tool upgrade`.** In the session scratchpad make two throwaway packages, `t-core` (console script) and `t-plug` (depends on `t-core`), local paths only. With `UV_TOOL_DIR` and `UV_TOOL_BIN_DIR` set to scratchpad directories: `uv tool install ./t-core --with ./t-plug`, bump `t-core`'s version, `uv tool upgrade t-core`, then `uv tool list --show-with` and the tool's `uv-receipt.toml`. Record whether `t-plug` is still there. Never run `uv tool` against the real tool directory.

- [ ] **Step 2: Rewrite `docs/PLUGINS.md`** with sections: Contract (`Plugin` fields; entry rules and refusal reasons from Global Constraints; name = entry-point name); Minimal example (a `demo` plugin: `pyproject.toml` with `[project.entry-points."pace.commands"] demo = "pace_demo.cli:plugin"`, `dependencies = ["pace-cli"]` and `[tool.uv.sources] pace-cli = { workspace = true }`; `cli.py` with one read and one `--dry-run` write through `run_call`; `notes.md`); What pace offers plugins (`envelope.run/fail/Result/PaceError`, `writes.run_call`, `writes.DRY_RUN_OPT`, `plugins.data_dir/secrets_dir`, `upload.upload_file`, Garmin reads via `safe_call`/`cached_call` with `key_prefix=<name>`; no compatibility promise beyond "first-party plugins are tested with pace"); Coach notes (`pace schema <name>`); First-party layout (`plugins/<package>/`, `uv sync --all-packages`); Install and remove (the `uv tool install ... --with "<pkg> @ git+https://github.com/gIsaak/pace#subdirectory=plugins/<pkg>"` command, removal by reinstalling without `--with` using `--force`, then deleting `.pace/plugins/<name>/`; the Step 1 finding stated plainly); Errors (`pace -v`, the `plugins` block). Use numbered lists that render (number and text on one line).

- [ ] **Step 3: README.** Add one line linking `docs/PLUGINS.md` near the install section.

- [ ] **Step 4: Verify.** `.venv/bin/python -m pytest -q`, ruff clean; `grep -n "pip install" docs/PLUGINS.md` returns nothing; every Python name the doc mentions exists (`grep` each in `pace/`).

- [ ] **Step 5: Commit.** `docs(plugins): Plugin contract, workspace layout, uv install`.

### Task 7: Issue #4 reply (controller, after the PR is open)

- [ ] **Step 1:** Draft a top-level comment for `gIsaak/pace` issue #4, prefixed `🤖`: plugins live in this repo as uv workspace members (simplicity, maintainability, first-party plugins first); scope taken = gaps 1 to 5 of the MyWhoosh brief plus findings 2, 3, 4, 7, 8; findings 5 and 6 deferred until a plugin lives outside the repo or has another author; coach notes served by `pace schema <name>`; link to the PR.
- [ ] **Step 2:** Show the draft to the user; post with `gh issue comment 4 --repo gIsaak/pace --body-file <file>` only on their explicit yes (issues have no threaded replies).
