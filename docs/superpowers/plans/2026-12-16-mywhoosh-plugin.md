# MyWhoosh Plugin Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A first-party `mywhoosh` plugin that pushes plan sessions to MyWhoosh, syncs MyWhoosh rides to Garmin Connect, and keeps the MyWhoosh FTP and weight in line with pace, with the plan recording where every pushed session is.

**Architecture:** Core gains a generic `remote` record on plan sessions (approach C): `pace.plan` owns the state, the checks and three functions plugins call; `plan push` previews moves. The plugin is a uv workspace member (`plugins/pace-mywhoosh/`) that talks to MyWhoosh's unofficial API with `requests`, behind one transport function the tests replace.

**Tech Stack:** Python 3.14, typer/click, requests, fitdecode (already in core), pytest + pytest-asyncio, uv workspace.

**Spec:** `docs/superpowers/specs/2026-12-16-mywhoosh-plugin-design.md` (read it first, including "API reference" for every URL and body; this plan argues from it). Plugin contract: `docs/PLUGINS.md` and `docs/superpowers/specs/2026-12-15-plugin-plumbing-design.md`. Never open the design session's scratchpad (`/private/tmp/...`): it holds a live token and the athlete's data.

## Global Constraints

- Branch `mywhoosh-plugin` (based on `plugin-plumbing`); commit per task; never push.
- Every command prints exactly one JSON envelope (`pace.envelope.run`); every MyWhoosh or Garmin write has `--dry-run` and sends nothing with it.
- Plugin name `mywhoosh`; layout as `docs/PLUGINS.md`: `plugins/pace-mywhoosh/pyproject.toml` (with `version = "0.1.0"`), code in `plugins/pace-mywhoosh/src/pace_mywhoosh/` (hatchling `packages = ["src/pace_mywhoosh"]`), tests in `plugins/pace-mywhoosh/tests/`; entry point `mywhoosh = "pace_mywhoosh.cli:plugin"`; `uv.lock` committed.
- Always `uv sync --all-packages` (a plain `uv sync` / `uv run` drops the member from the venv).
- No `__init__.py` in `plugins/pace-mywhoosh/tests/`; plugin test files are named `test_mywhoosh_*.py`; helper module `mywhoosh_fakes.py`.
- Plugin test conftest (autouse): `pace.config.PACE_HOME = tmp_path / ".pace"`, `pace.config.CACHE_DB = tmp_path / ".pace" / "cache.db"`, `pace.config.FOLDER = None`, `pace.api.get_api` raises `AssertionError` (no real Garmin), `pace_mywhoosh.http.send` replaced by a `FakeHttp` that raises on unrouted calls, every module-level `_sleep` in the plugin patched to a no-op.
- No personal data (ids, dates, values from the athlete's account) in code, tests, docs or commits. Synthetic FIT files only.
- Never put a token, password, device id or presigned URL in an envelope, a log line or an error message; shape errors never echo response values.
- ASCII only in every text sent to MyWhoosh; Description never empty.
- Error mapping (`http.call`): transport error -> `network`; 401 -> `auth_required` with the login hint; 429 -> `rate_limited`; 5xx -> `network`; other 4xx -> `rejected` with MyWhoosh's `message`; 2xx with a non-JSON, non-empty body or a missing field -> `internal`. The login call maps its own 401 to `rejected`.
- Login hint: "Ask the user to run `cd <folder> && pace mywhoosh login` in their own terminal. Do not run it yourself." with `<folder>` = `shlex.quote(str(config.FOLDER))`; without a folder, plain `pace mywhoosh login`.
- Values pinned by the spec: `RENEW_SOON_DAYS = 3`; polling every 2 s up to 45 s; first sync window 30 days; calendar start 18:00 local; FTP off at >= 1 W; weight off at >= 0.1 kg on values rounded to 0.01; FTP guard 50..600 W; `--weight` 30..250 kg; free ride counted at 0.7 for metrics; login `Platform: "Android"`, `Action: 1001`; workout `AuthorName: "pace"`.
- MIT attribution: a file that ports code from derbauer97/mywhoosh-mcp carries its notice (`Copyright (c) 2026 derbauer97`, MIT) at the top; GPL/AGPL repositories are never copied.
- Pre-merge check: `uv sync --all-packages && .venv/bin/python -m pytest -q` and `.venv/bin/ruff check pace tests scripts conftest.py plugins`.

## Review Focus

1. **Token expires or is rejected in the middle of a batch** (push of 3 sessions, or sync of 4 rides): landed steps stay recorded in the plan / `synced.json`; the rest fail with `auth_required` and the login hint. Tests: Task 5 `test_push_401_mid_batch_keeps_landed_state`, Task 6 `test_sync_401_mid_batch_records_done_rides`.
2. **A MyWhoosh answer is lost after the write landed** (timeout on upload, lost async delete): no orphaned workout holding a slot. Tests: Task 5 `test_lost_upload_answer_retry_overwrites`, `test_unpush_waits_until_deleted`; Task 6 `test_cleanup_waits_until_deleted`.
3. **Dates across time zones**: a session date becomes 18:00 local; a ride's `startDatetime` is UTC. Cleanup and the sync window compare local dates. Tests: Task 5 `test_calendar_start_is_local_18h`, Task 6 `test_cleanup_uses_local_date_of_task`.
4. **MyWhoosh answers with something unexpected** (HTML page, `data` missing, `status: false`, non-FIT bytes, a presigned URL in an exception): a clear error naming the call, never a traceback, never a secret. Tests: Task 3 `test_send_non_json_and_missing_data`, `test_fetch_error_hides_url`; Task 6 `test_sync_non_fit_body_fails_that_ride`.
5. **FTP changes after sessions were pushed**: those sessions show in `repush` before the profile write and are re-pushed without `--force`, so the app keeps the planned watts. Tests: Task 7 `test_repush_uses_ftp_after_checkin`, Task 5 `test_ftp_change_repushes_without_force`.

---

### Task 1: Core: `remote` record, `pushed_to`, and the checks that cover it

**Files:**
- Modify: `pace/plan.py`, `pace/commands/plan.py`, `pace/matching.py`, `pace/commands/schema.py` (help texts only, if `plan remove` help is declared there)
- Test: `tests/test_plan.py`, `tests/test_matching.py` (extend)

**Interfaces:**
- Produces (in `pace.plan`):
  - `pushed_to(s: dict) -> str | None`: `"garmin"` when `s.get("garmin")` is set, else `(s.get("remote") or {}).get("plugin")`.
  - `unpush_hint(sessions: list[dict]) -> str`: `"unpush them first: "` + the commands, grouped: `pace plan unpush 1 2` for Garmin, `pace <plugin> unpush 3` per plugin; for a plugin not in `pace.plugins.LOADED` it adds `(or, if <plugin> is gone for good, pace plan unpush 3 --forget)`.
  - Session record: `remote` (null by default; `_new_session` sets `garmin=None, remote=None, pushed_as=None`); `remote = {"plugin": str, "active": bool, "ids": dict}`. `remote` is not in `SESSION_FIELDS`.

- [ ] **Step 1: Write failing tests** in `tests/test_plan.py` (use its existing helpers; a plugin session has `remote={"plugin": "mywhoosh", "active": True, "ids": {"workout_id": 1, "task_id": "t", "ftp": 250.0}}`, `pushed_as={"date": ..., "workout": ...}`, `status="pushed"`):
  - `test_new_session_has_null_remote`.
  - `test_legacy_session_without_remote_reads_as_unpushed`: no `remote` key: `pushed_to(s) is None`, `is_stale(s) is False`; `remote: None` also gives None.
  - `test_pushed_to`: `"garmin"`, `"mywhoosh"`, `None`.
  - `test_plugin_session_goes_stale_on_date_or_workout_change`.
  - `test_status_rule_covers_plugin_sessions`: setting `skipped` on a future plugin session raises `bad_args`, hint contains `pace mywhoosh unpush`.
  - `test_remove_refuses_plugin_session`: `bad_args`, nothing removed; mixed Garmin + plugin sessions: the hint names both commands.
  - `test_unpush_hint_offers_forget_when_plugin_not_loaded`: with `plugins.LOADED` empty, the hint contains `pace plan unpush <id> --forget`; with `mywhoosh` in `LOADED` (monkeypatch the dict) it does not.
  - `test_new_plan_refuses_future_plugin_session`: also when `date` is past but `pushed_as.date` is today.
  - `test_new_plan_refuses_active_past_plugin_session`: a session dated last week with `remote.active` true -> `bad_args`, hint `pace mywhoosh sync` (plus `--forget` when `mywhoosh` is not in `plugins.LOADED`); with `active` false -> allowed.
  - `test_remote_not_settable` (regression: passes already, through `SESSION_FIELDS`).
  - `tests/test_matching.py`: `test_match_rows_carry_pushed_to`.
  - `test_plan_show_sessions_carry_pushed_to` (CLI runner as in existing plan command tests).

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_plan.py tests/test_matching.py -q`; expected: the new tests FAIL.

- [ ] **Step 3: Implement.** `pushed_to`, `unpush_hint`; replace every `s["garmin"] is not None` in `_validate`, `remove_sessions`, `new_plan` with `pushed_to(s) is not None` and their hints with `unpush_hint`; `new_plan` also blocks any session with `(s.get("remote") or {}).get("active")`, hint `pace <plugin> sync` plus the same not-loaded `--forget` suffix `unpush_hint` adds; `is_stale` returns False when `pushed_to(s) is None`; `garmin_horizon` keeps its name and body (docstring: any destination). `plan show` maps sessions to `{**s, "pushed_to": plan.pushed_to(s)}`; `matching.match` adds `"pushed_to"` to each session row (`matching` already imports from `pace.plan`). `plan remove` help: "refused for any pushed session (unpush first)".

- [ ] **Step 4: Run** the full suite; expected all pass (existing Garmin tests unchanged).

- [ ] **Step 5: Commit** `feat(plan): remote push record and pushed_to; checks cover plugin pushes`.

### Task 2: Core: functions for plugins, move previews, `unpush --forget`

**Files:**
- Modify: `pace/plan.py`, `pace/planpush.py`, `pace/commands/plan.py`, `pace/commands/schema.py`
- Test: `tests/test_plan.py`, the test file holding the existing `planpush` tests (extend)

**Interfaces:**
- Consumes: `plan.pushed_to`, `plan.unpush_hint` (Task 1).
- Produces (in `pace.plan`):
  - `check_pushable(data: dict, sid: int, plugin: str, *, sports: tuple[str, ...], today: date, dry_run: bool) -> tuple[dict, str | None]`: returns `(session, moves_from)`. Raises `PaceError`: `not_found`; `bad_args` for skipped/done, sport not in `sports`, no workout, date before today; for a session on another destination (Garmin or another plugin) `bad_args` with `unpush_hint`, unless `dry_run`, which returns `moves_from` = that destination. A session already on `plugin` returns `moves_from=None`.
  - `mark_pushed(sid: int, plugin: str, ids: dict, *, active: bool, snapshot: dict | None = None, status: str | None = None) -> dict`: one `plan.transaction()`; refuses (`bad_args`) a session on Garmin or another plugin; sets `remote={"plugin", "active", "ids"}`; `pushed_as=snapshot` when given; `status` when given (`"pushed"` or `"planned"`), unchanged when None; recomputes `stale`; returns a deep copy; `not_found` if the session vanished.
  - `clear_pushed(sid: int, plugin: str) -> dict`: refuses a session not on `plugin`; sets `remote=None, pushed_as=None, status="planned"`.
  - `planpush.forget_sessions(ids: list[int], *, dry_run: bool, today: date, loaded: set[str]) -> dict`: same batch shape as `push_sessions`; per session, only when `pushed_to(s)` is a plugin not in `loaded`: clears the record; result `{"id", "ok": true, "action": "forgotten", "steps": [], "error": None, "plugin", "remote", "warning": "the workout and calendar entry on <plugin> were left in place"}` (every result has `steps` and `error`, so `planpush._finish` applies); otherwise `ok: false`, `bad_args` (not on a plugin; or loaded: hint `pace <plugin> unpush <id>`).

Batch rule (existing `planpush._finish`, kept): when every session fails and no step ran, the batch raises the first error. One-session refusal tests therefore use `pytest.raises(PaceError)` (check `code` and `hint`), or a two-session batch where the other session succeeds.

- [ ] **Step 1: Write failing tests:**
  - `test_check_pushable_refusals`: each refusal above, with its code; `sports=("cycling",)` refuses a running session.
  - `test_check_pushable_dry_run_reports_moves_from`: Garmin session + `dry_run=True` -> `moves_from == "garmin"`; `dry_run=False` raises `bad_args`, hint contains `pace plan unpush <id>`.
  - `test_mark_pushed_steps`: `active=True, snapshot=snap` keeps `planned`; `status="pushed"` gives `pushed`; `status="planned"` reverts; cleanup call (`ids` with `workout_id: None`, `active=False`, no status) keeps `pushed` and `pushed_as`.
  - `test_mark_pushed_refuses_garmin_session`, `test_clear_pushed_refuses_other_plugin`.
  - `test_plan_push_refuses_plugin_session`: one-session real push raises `bad_args`, hint `pace mywhoosh unpush <sid>`; no Garmin call recorded.
  - `test_plan_push_dry_run_previews_move`: unchanged (not stale) MyWhoosh session, dry run: `ok: true`, `moves_from: "mywhoosh"`, `action: "pushed"` (not `skipped`), steps `upload` and `schedule`, no `delete`.
  - `test_plan_unpush_refuses_plugin_session` (raises, hint).
  - `test_forget_clears_session_of_missing_plugin`: session ends `planned`, `remote` null, warning present; dry run changes nothing.
  - `test_forget_refuses_loaded_plugin_and_garmin` (two-session batch: one forgettable, one refused).
  - `test_plan_unpush_forget_cli`: `pace plan unpush ID --forget --dry-run` returns one envelope with `dry_run: true`; `pace schema plan unpush` lists `--forget`.

- [ ] **Step 2: Run** those tests; expected FAIL.

- [ ] **Step 3: Implement.** The three functions in `pace/plan.py` (transaction pattern of `planpush._persist`). In `planpush._push_one`, right after `_refusal` and **before** the "pushed, not stale, no force -> skipped" check: when `plan.pushed_to(s)` is a plugin, a dry run sets `res["moves_from"]` and continues without the Garmin delete step; a real run returns `ok: false`, `bad_args`, hint `plan.unpush_hint([s])`. `_result` gains `"moves_from": None`. `_unpush_one` refuses a plugin session the same way. `plan unpush --forget` (help: "Only for sessions on a plugin that is no longer installed or no longer loads: clear the record locally; its workout stays on that service.") calls `forget_sessions(..., loaded=set(plugins.LOADED))`, under `push_lock()` for real runs. `pace/commands/schema.py`: `plan unpush` flags include `--forget`; `plan remove` help as Task 1; `plan push` dry-run text mentions `moves_from`; `WRITES.result.batch` mentions `moves_from` and the `forgotten` action.

- [ ] **Step 4: Run** the full suite; expected all pass.

- [ ] **Step 5: Commit** `feat(plan): plugin push functions, move previews, unpush --forget`.

### Task 3: Workspace, plugin package, transport and login

**Files:**
- Modify: `pyproject.toml` (root): `[tool.uv.workspace] members = ["plugins/*"]`; `uv.lock`
- Create: `plugins/pace-mywhoosh/pyproject.toml`; `plugins/pace-mywhoosh/src/pace_mywhoosh/{__init__.py,http.py,auth.py,cli.py,notes.md}` (`notes.md` placeholder, filled in Task 8)
- Create: `plugins/pace-mywhoosh/tests/{conftest.py,mywhoosh_fakes.py,test_mywhoosh_auth.py,test_mywhoosh_http.py,test_mywhoosh_cli.py}`
- Modify: `tests/test_plugins.py` (`test_installed_plugins_load`)

**Interfaces:**
- Produces:
  - `pace_mywhoosh.NAME = "mywhoosh"`; `pace_mywhoosh.data_dir() -> Path`: `pace.plugins.data_dir(NAME)` plus a `.gitignore` of `*` in it (written once); `pace_mywhoosh.login_hint() -> str` (Global Constraints wording).
  - `http.send(method: str, url: str, **kw) -> requests.Response`: the only network access (`requests.request(..., timeout=30)`).
  - `http.call(method: str, url: str, *, token: str | None, json: Any = None, params: dict | None = None, what: str, login: bool = False) -> Any`: Global Constraints mapping; `what` names the call in every message ("MyWhoosh activity list failed: ..."); `login=True` maps 401 to `rejected`; returns the parsed JSON, `None` for an empty body.
  - `http.fetch(url: str, *, what: str) -> bytes`: no auth header; any exception or non-2xx raises with a fixed message `f"{what} failed: {type(exc).__name__}"` / `f"{what} failed: HTTP {status}"` (403 and 404 -> code `not_found`, so callers can re-request a link or retry a fresh zip; others `network`); never logs or echoes the URL.
  - `http._sleep = time.sleep` (patched in tests).
  - `auth.Session` (frozen dataclass): `token: str`, `expires_at: int`, `whoosh_id: str`.
  - `auth.device_id() -> str` (secrets `device-id`, uuid4 created once, 0600).
  - `auth.login(email: str, password: str) -> dict` -> `{"expires_at": ISO-8601 UTC, "days_left": float}`; writes `secrets/session.json` (0600: token, `exp`, `whoosh_id` = JWT `userId`).
  - `auth.session() -> Session`: `auth_required` with `login_hint()` when missing or `expires_at <= now + 60`.
  - `auth.status() -> dict`: `{"logged_in", "expires_at", "days_left", "renew_soon"}`; no network.
  - `auth.logout(*, dry_run: bool) -> dict`: deletes `session.json` only.
  - `cli.plugin: Plugin` with `mywhoosh login` (write false, human_only true), `mywhoosh status` (write false), `mywhoosh logout` (write false, local_write true, `--dry-run`). Later tasks add commands to the same app and `commands` list.
  - `mywhoosh_fakes.py`: `FakeHttp` (`route(method, url, response_or_callable)` matched on method + URL prefix, `calls` list of `(method, url, kwargs)`, raises `AssertionError` on unrouted calls), `resp(status, json=None, text=None) -> requests.Response`, `jwt(exp: int, user_id: str = "u1") -> str` (unsigned).

- [ ] **Step 1: Workspace.** Root `[tool.uv.workspace] members = ["plugins/*"]`. Plugin `pyproject.toml`: name `pace-mywhoosh`, `version = "0.1.0"`, `requires-python = ">=3.14"`, dependencies `["pace-cli", "requests>=2"]`, `[tool.uv.sources] pace-cli = { workspace = true }`, the entry point, hatchling `packages = ["src/pace_mywhoosh"]`. Run `uv sync --all-packages`; expected: `.venv/bin/python -c "import pace_mywhoosh"` succeeds.

- [ ] **Step 2: Write failing tests:**
  - `test_mywhoosh_auth.py`:
    - `test_device_id_created_once_and_kept` (same id twice; mode 0600; under `secrets/`).
    - `test_login_success_stores_token_not_password`: body has `Username`, `Platform == "Android"`, `Action == 1001`, `DeviceId == device_id()`, `Authorization == ""`; `session.json` holds token and `exp`; no file under `data_dir()` contains the password.
    - `test_login_device_trust_needs_email_approval`: `LoginType: 6` -> `auth_required`, hint mentions approving the MyWhoosh email for the new "Android device", then `pace mywhoosh login`.
    - `test_login_already_logged_in`: `LoginType: 4` -> `auth_required`, hint "close the MyWhoosh app, wait a few minutes".
    - `test_login_wrong_password_is_rejected`: `Success: false` other, and HTTP 401 on the login call -> `rejected`; the password is not in the message.
    - `test_session_missing_or_expired_is_auth_required`.
    - `test_login_hint_names_folder`: with `config.FOLDER` set, the hint starts `Ask the user to run \`cd <quoted folder> && pace mywhoosh login\``; without, plain.
    - `test_status_renew_soon` (2 days -> True; 10 -> False; no HTTP call).
    - `test_logout_keeps_device_id`; `test_data_dir_is_git_ignored`.
  - `test_mywhoosh_http.py`:
    - `test_send_non_json_and_missing_data`: 200 HTML -> `internal`; 500 -> `network`; 429 -> `rate_limited`; 400 with JSON `message` -> `rejected` containing it; `requests.ConnectionError` -> `network`; 401 -> `auth_required` with `login_hint()`; no message contains the token.
    - `test_fetch_error_hides_url`: a `requests.ConnectionError` whose text contains the URL and a 500: the raised message contains neither the URL nor `X-Amz-Signature`; 403 and 404 -> `not_found`.
  - `test_mywhoosh_cli.py`:
    - `test_schema_lists_mywhoosh_commands`: attach `plugin` onto the real app (context manager as `tests/plugin_fakes.attached`; import it the way `tests/test_plugins.py` does, or copy the few lines); `pace schema mywhoosh` lists every command in `plugin.commands` with `plugin: "mywhoosh"`, `exportable: false`, the declared `write` / `local_write` / `human_only`, and the notes text. (Written over `plugin.commands`, so it covers the commands later tasks add.)
    - `test_login_prompts_on_stderr`: monkeypatch `getpass.getpass` and the email prompt; run `mywhoosh login`: stdout is exactly one JSON envelope; prompts went to stderr; with `MYWHOOSH_EMAIL`/`MYWHOOSH_PASSWORD` set, no prompt.

- [ ] **Step 3: Run** `.venv/bin/python -m pytest plugins -q`; expected FAIL.

- [ ] **Step 4: Implement** `__init__.py`, `http.py`, `auth.py`, `cli.py` (login reads the env vars, else prompts on stderr; password via `getpass`), placeholder `notes.md`, the plugin `tests/conftest.py` (Global Constraints fixtures). URLs from the spec's API reference.

- [ ] **Step 5: Strengthen `test_installed_plugins_load`** (`tests/test_plugins.py`): every entry point named in `plugins/*/pyproject.toml` (read with `tomllib`) is among the real discovered entry points, and loads onto the real `pace.cli.app` with status `loaded`.

- [ ] **Step 6: Run** the pre-merge check; expected all pass.

- [ ] **Step 7: Commit** (including `uv.lock`) `feat(mywhoosh): workspace member, transport, login and token status`.

### Task 4: Workout conversion (pace DSL -> MyWhoosh custom workout)

**Files:**
- Create: `plugins/pace-mywhoosh/src/pace_mywhoosh/convert.py`
- Test: `plugins/pace-mywhoosh/tests/test_mywhoosh_convert.py`

**Interfaces:**
- Consumes: `pace.workout` (`parse_duration`, `parse_distance`, `parse_range`, `RIDE_KMH`, `build_workout` for validation).
- Produces:
  - `ascii_text(s: str) -> str`.
  - `to_mywhoosh(dsl: dict, *, ftp: float, workout_id: int, name: str, description: str) -> dict`: the custom-workout JSON exactly as the spec's API reference lists (keys, constants, step object).
  - `metrics(steps: list[dict], ftp: float) -> dict` (`TSS`, `IF`, `KJ`).
  - `bad_args` (with a hint) for: `ftp` None or outside 50..600; sport not cycling; an `open` step ("give the step a duration"); a power target above 4x FTP; zero total time.

- [ ] **Step 1: Write failing tests** (FTP 250):
  - `test_power_range_becomes_midpoint_fraction` (`"200-220"` -> `E_Normal`, `Power == 0.84`).
  - `test_warmup_and_cooldown_ranges_become_ramps` (warmup `"125-175"` -> Start 0.5 End 0.7; cooldown -> Start 0.7 End 0.5).
  - `test_no_target_is_free_ride`; `test_cadence_target_sets_rpm_on_free_ride` (`"85-95"` -> `Rpm == 90`).
  - `test_hr_target_becomes_free_ride_with_message`: `"140-150"` -> message contains `140-150`; `"z2"` -> message contains `zone 2`.
  - `test_pace_target_becomes_free_ride_with_message` (`"4:15-4:25"`).
  - `test_distance_step_converts_at_ride_speed` (`"10km"` -> `Time == round(10 / RIDE_KMH * 3600)`, message names `10km`).
  - `test_repeats_expand_with_shared_interval_ids` (3 x (interval, recovery) -> 6 steps sharing one `IntervalId > 0`; sequential `Id`; nested repeats get their own ids).
  - `test_note_becomes_message`.
  - `test_text_is_ascii_and_description_never_empty` (`"Sweet spot – 3×12"` -> `"Sweet spot - 3x12"`; empty description -> name).
  - `test_totals` (`Time`, `StepCount`, finite positive `TSS`/`IF`/`KJ`).
  - `test_json_has_every_reference_key`: the workout and each step have exactly the keys the spec's API reference lists.
  - `test_convert_refuses_open_step`, `test_convert_refuses_bad_ftp` (None, 0, 700), `test_convert_refuses_power_over_4x_ftp`, `test_convert_refuses_non_cycling`.
  - `test_round_trip_watts` (every `E_Normal`: `round(Power * ftp)` == planned midpoint).

- [ ] **Step 2: Run**; expected FAIL.

- [ ] **Step 3: Implement** `convert.py`: fractions rounded to 6 decimals; metrics from a per-second series (ramps linear, free ride 0.7), 30 s rolling mean, IF = (mean of rolling^4)^0.25, TSS = hours x IF^2 x 100, KJ = sum(series) x ftp / 1000; rounded (IF 3, TSS and KJ 1 decimal).

- [ ] **Step 4: Run**; expected PASS.

- [ ] **Step 5: Commit** `feat(mywhoosh): convert plan workouts to MyWhoosh custom workouts`.

### Task 5: Push and unpush

**Files:**
- Create: `plugins/pace-mywhoosh/src/pace_mywhoosh/client.py`, `.../push.py`
- Modify: `.../cli.py` (`mywhoosh push`, `mywhoosh unpush`)
- Test: `plugins/pace-mywhoosh/tests/test_mywhoosh_push.py`

**Interfaces:**
- Consumes: `http.call`, `http.fetch`, `auth.session`, `convert.to_mywhoosh`, `plan.check_pushable`, `plan.mark_pushed`, `plan.clear_pushed`, `plan.load`, `plan.is_stale`, `plan.garmin_horizon`, `planpush.push_lock`.
- Produces (`client`, all sync, each taking `sess: auth.Session` first):
  - `player_data(sess) -> dict`; `ftp(sess) -> float | None` (`PlayerDataStruct.PlayerPersonalStruct.FtpPlayer`).
  - `list_workouts(sess) -> list[dict]` (zip through `http.fetch`; 403/404 retried up to 6 times with `_sleep(2)`; 400 "No workouts found" -> `[]`).
  - `upload_workout(sess, w: dict) -> None` (`status: false` with "credit" -> `rejected`, slot hint).
  - `delete_workout(sess, wid: int) -> None`: any `not_found`/`rejected` answer is swallowed (the caller's absence poll decides).
  - `credits(sess) -> int`.
  - `create_task(sess, body: dict) -> str` (`data.TaskId`).
  - `delete_task(sess, task_id: str) -> bool` (False on 404 `TASK_NOT_FOUND_TASK_DELETION`).
  - `list_tasks(sess, start: int, end: int) -> list[dict]`.
  - `wait_workouts(sess, pred: Callable[[list[dict]], bool], *, attempts: int = 23, every_s: float = 2) -> bool`: bounded by attempts, not wall time (tests no-op `_sleep`).
- Produces (`push`):
  - `CAL_HOUR = 18`.
  - `async push_sessions(ids: list[int], *, dry_run: bool, force: bool, today: date) -> dict` and `async unpush_sessions(ids: list[int], *, dry_run: bool, today: date) -> dict`: `{"results", "done", "failed"}` + `"dry_run": true`; each result `{"id", "ok", "action", "steps", "error", "remote", "moves_from", "session"}`; a dry-run push adds `"preview": {"workout", "task", "ftp", "free_slots"}`; same batch rule as `planpush._finish`.

- [ ] **Step 1: Write failing tests** (plan file under the test `PACE_HOME`; routes for player data, credits, upload, list, delete, task create/delete):
  - `test_push_saves_id_then_uploads_then_schedules`: the plan holds `remote.ids.workout_id` (and `active: true`) **before** the upload call is made (assert inside the upload route callable by reading the plan file); after the run: `status: "pushed"`, `ids == {"workout_id", "task_id", "ftp": 250.0}`, `pushed_as` set.
  - `test_push_dry_run_sends_nothing`: no upload/delete/task-create call; preview holds workout, task, ftp, free_slots; plan file unchanged.
  - `test_dry_run_previews_move_from_garmin`: `moves_from == "garmin"`, preview present; a real one-session run raises `bad_args`, hint `pace plan unpush <id>`.
  - `test_push_refused_when_no_slot`: credits 0, one-session new push raises `bad_args`, message names the slot count; no upload call.
  - `test_repush_needs_no_slot`: stale session on MyWhoosh, credits 0: task deleted, then the plan shows `status: "planned"`, `task_id: null`; workout uploaded with the same `Id`; new task created; no workout delete.
  - `test_ftp_change_repushes_without_force`: `active` session pushed at `ftp` 250, MyWhoosh FTP now 260, not stale, no `--force`: re-pushed; new fractions = planned watts / 260.
  - `test_cleaned_session_not_repushed_for_ftp`: same but `active: false`, `workout_id: null` (ridden today): skipped.
  - `test_failed_repush_is_retried_without_force`: a re-push that saved the new `pushed_as`/`ftp` and then failed (status `planned`) is pushed again on the next call without `--force`.
  - `test_unchanged_pushed_session_skipped_unless_force`.
  - `test_cleaned_session_repush_needs_slot`: a stale `workout_id: null` session counts as a new push (slot required).
  - `test_lost_upload_answer_retry_overwrites`: the upload route raises `requests.Timeout` after recording the body: result `network`, plan keeps `workout_id`; a second push uploads with the same `Id`.
  - `test_upload_waits_for_new_content`: FTP-only re-push (same `Name` and `Time`, new `Power` values): the list first returns the old steps, then the new; the push polls until the listed `WorkoutStepsArray` power values equal the uploaded ones before creating the task.
  - `test_calendar_start_is_local_18h`: with `TZ` set through monkeypatch and `time.tzset()` (call `time.tzset()` again in teardown), `TaskStartedTimeEpoc` == local 18:00 of the session date, end = start + `Time`, `TaskTypeId == str(Id)`, `SportMode == "E_Cycling"`.
  - `test_failure_after_upload_keeps_workout_id`: task create fails: `workout_id` set, status `planned`; a second push overwrites (same `Id`) and schedules.
  - `test_push_401_mid_batch_keeps_landed_state`: two sessions, 401 on the second upload: first `pushed`, second `ok: false`, `auth_required`.
  - `test_unpush_deletes_task_then_workout_and_clears`: order task delete, workout delete; already-gone 404s count as done; session `planned`, `remote` null.
  - `test_unpush_waits_until_deleted`: the list still shows the workout once, then not: unpush polls before `clear_pushed`; if it never disappears within the timeout, the session keeps `remote` and the result is `ok: false` (`internal`, "delete not confirmed").
  - `test_unpush_refuses_past_session` (one-session batch raises; uses `garmin_horizon`).
  - `test_push_holds_push_lock` (patch `planpush.push_lock` with a recording context manager; real runs only).
- [ ] **Step 2: Run**; expected FAIL.
- [ ] **Step 3: Implement** `client.py` and `push.py` following the spec's "Push and unpush" steps 1-7 exactly (skip only when `status == "pushed"` and no re-push reason holds, as `planpush` does) (save the `Id` before upload; after a task delete save `task_id: null`, `status: "planned"`; poll for new content after upload and for absence after delete). New `Id`: `int(time.time())`, bumped until not in `list_workouts` ids nor issued in this run. Text per the spec. CLI `mywhoosh push ID... [--force] [--dry-run]`, `mywhoosh unpush ID... [--dry-run]`, both `write: true`, their `help` naming the reads a dry run makes (player data, credits, workout list).
- [ ] **Step 4: Run** plugin tests and the full suite; expected PASS.
- [ ] **Step 5: Commit** `feat(mywhoosh): push and unpush plan sessions`.

### Task 6: Activity sync and slot cleanup

**Files:**
- Create: `plugins/pace-mywhoosh/src/pace_mywhoosh/sync.py`
- Modify: `.../client.py` (`list_activities`, `download_link`), `.../cli.py` (`mywhoosh sync`)
- Test: `plugins/pace-mywhoosh/tests/test_mywhoosh_sync.py` (synthetic FIT bytes with `.FIT` at bytes 8..12; `pace.upload.upload_file` monkeypatched with an async fake)

**Interfaces:**
- Consumes: `client.*` (Task 5), `auth.session`, `async pace.upload.upload_file(path, *, name=None, type_key=None, dry_run=False) -> dict`, `plan.load`, `plan.mark_pushed`, `plan.garmin_horizon`, `planpush.push_lock`, `pace_mywhoosh.data_dir`.
- Produces:
  - `client.list_activities(sess, page: int) -> dict` (`data`); `client.download_link(sess, file_id: str) -> str`.
  - `sync.FIRST_WINDOW_DAYS = 30`; `sync.SYNCED = "synced.json"` in `data_dir()`.
  - `sync.window_start(record: dict, since: date | None, today: date) -> datetime` (aware UTC): `since`; else the oldest `failed` start; else just after the newest `uploaded`/`noop`/`unsyncable` start; else today - 30 days.
  - `async sync.sync(*, since: date | None, dry_run: bool, today: date) -> dict`: `{"rides": [{"file_id", "start", "title", "duration", "distance_km", "outcome": "uploaded"|"noop"|"failed"|"unsyncable"|"would_upload"|"would_skip", "garmin_id", "duplicate_of", "error"}], "cleanup": [{"session_id", "workout_id", "reason": "completed"|"past", "ok", "error"}]}` + `"dry_run": true`.
  - `sync.cleanup_candidates(sessions: list[dict], tasks: list[dict], today: date) -> list[dict]`: MyWhoosh sessions with a non-null `workout_id` whose task is `E_Completed` or whose `garmin_horizon` is before `today` (local).

- [ ] **Step 1: Write failing tests:**
  - `test_window_rules` (the four cases).
  - `test_paging_stops_at_total_pages_and_window` (page 3 never requested).
  - `test_dry_run_reports_duplicates_without_uploading` (`dry_run=True` passed to `upload_file`; `would_upload`/`would_skip`; `synced.json` not written; temp dir empty after).
  - `test_run_uploads_oldest_first_and_records` (start order; `name` = MyWhoosh `title`; Garmin ids recorded).
  - `test_failed_ride_is_retried_after_newer_ride_synced` (A `network` fails, B uploads; next sync lists A again).
  - `test_unsyncable_ride_does_not_pin_window` (A `bad_args`: recorded `unsyncable`; next sync's window starts after B and A is not retried).
  - `test_ride_failing_three_syncs_becomes_unsyncable` (A `internal` three times: `failed`, `failed`, then `unsyncable`; the attempt count is kept in `synced.json`).
  - `test_sync_non_fit_body_fails_that_ride` (`internal`; others continue); `test_gzip_body_is_unpacked`.
  - `test_expired_link_retried_once` (fetch 403 -> one more `download_link`).
  - `test_sync_401_mid_batch_records_done_rides`.
  - `test_cleanup_deletes_workout_keeps_task` (completed task: workout delete only; session keeps `pushed`, `workout_id` null, `active` false, `task_id` kept; dry run lists it, deletes nothing).
  - `test_cleanup_waits_until_deleted` (absence polled before `mark_pushed`).
  - `test_cleanup_uses_local_date_of_task` (yesterday local is cleaned even when its task epoch is today in UTC; today with `E_NotStarted` is not; a session moved into the past whose `pushed_as.date` is in the future is not).
  - `test_no_ride_data_left_on_disk`.
- [ ] **Step 2: Run**; expected FAIL.
- [ ] **Step 3: Implement**: download into `tempfile.TemporaryDirectory()`; gunzip when the body starts `1f 8b`; check `.FIT` at 8..12; classify errors per the spec; cleanup under `push_lock()` on real runs. CLI `mywhoosh sync [--since DATE] [--dry-run]`, `write: true`, help naming its dry-run reads (activity list, Garmin duplicate check, calendar).
- [ ] **Step 4: Run**; expected PASS.
- [ ] **Step 5: Commit** `feat(mywhoosh): sync rides to Garmin Connect and free used workout slots`.

### Task 7: Profile (FTP and weight)

**Files:**
- Modify: `pace/cyclingzones.py` (one public helper) and its test file
- Create: `plugins/pace-mywhoosh/src/pace_mywhoosh/profile.py`
- Modify: `.../client.py` (`put_player_data`), `.../cli.py` (group `mywhoosh profile` with `show` and `set`)
- Test: `plugins/pace-mywhoosh/tests/test_mywhoosh_profile.py`

**Interfaces:**
- Produces:
  - `cyclingzones.current_ftp_w(data: dict | None = None) -> int | None`: `R` of `zones._power(current(data)["lt2"], "lt2")` (None-safe; `data` defaults to `load()`).
  - `client.put_player_data(sess, record: dict) -> None` (`PUT`, `Action: 1051`, `PlayerData = json.dumps(record)`).
  - `profile.FTP_TOLERANCE_W = 1`, `profile.WEIGHT_TOLERANCE_KG = 0.1`, `profile.FTP_RANGE = (50, 600)`, `profile.WEIGHT_RANGE = (30, 250)`.
  - `async profile.latest_weight_kg(today: date) -> tuple[float, str] | None`: newest weigh-in in the last 90 days via `pace.api.safe_call("get_weigh_ins", start, end)` (grams -> kg, 1 decimal; compare `pace.charts.sources.weigh_ins` for the payload shape); a Garmin error raises `PaceError.from_api`.
  - `async profile.show(today: date) -> dict`: `{"mywhoosh": {"ftp", "weight_kg"}, "pace": {"ftp", "weight_kg", "weight_date"}, "in_sync": {"ftp": bool | None, "weight": bool | None}, "repush": [session ids]}`.
  - `async profile.set_profile(*, ftp: float | None, weight_kg: float | None, dry_run: bool, today: date) -> dict`: `{"changed": {path: [before, after]}, "repush": [ids]}` + `"dry_run"`; neither option -> sets whichever is out of sync from pace (`bad_args` if none, or pace has no value); after the PUT re-reads and diffs every leaf path; any other change, or a requested one not landed, raises `internal` naming the paths.
  - `repush` = future (date >= today), `active` MyWhoosh sessions with a non-null `workout_id` whose `remote.ids.ftp` differs from the target FTP: pace's FTP when `in_sync.ftp` is false, else MyWhoosh's FTP (in `set_profile`: the FTP just written).
  - CLI: `mywhoosh profile show` (read), `mywhoosh profile set [--ftp W] [--weight KG] [--dry-run]` (write).

- [ ] **Step 1: Write failing tests:**
  - `test_current_ftp_w` (core): LT2 power 251.6 -> 252; no current LT2 power -> None.
  - `test_show_flags`: FTP 250 vs 251 -> False; 250.4 vs 250 -> True; weight 70.0 vs 70.1 -> False; 70.0 vs 70.05 -> True (rounded compare).
  - `test_repush_uses_ftp_after_checkin`: MyWhoosh 250, pace 260, a future session pushed at 250 -> listed; after `set_profile` writes 260 the result lists it too; a session pushed at 260 is not listed.
  - `test_set_changes_only_ftp_and_weight` (PUT body's `PlayerData` = read record with only the two paths changed).
  - `test_set_detects_unexpected_change`; `test_set_dry_run_sends_nothing`.
  - `test_set_refuses_out_of_range` (FTP 40, 650; weight 20, 300).
  - `test_set_with_nothing_out_of_sync_is_bad_args`.
- [ ] **Step 2: Run**; expected FAIL.
- [ ] **Step 3: Implement.** Paths `PlayerDataStruct.PlayerPersonalStruct.FtpPlayer` and `PlayerDataStruct.PlayerProfileStruct.Weight` (floats).
- [ ] **Step 4: Run**; expected PASS.
- [ ] **Step 5: Commit** `feat(mywhoosh): profile show and set (FTP, weight)`.

### Task 8: Coach notes, SKILL line, docs

**Files:**
- Modify: `plugins/pace-mywhoosh/src/pace_mywhoosh/notes.md`, `pace/skills/pace/SKILL.md`, `docs/PLUGINS.md`
- Create: `plugins/pace-mywhoosh/README.md`
- Test: `tests/test_skill.py`, `plugins/pace-mywhoosh/tests/test_mywhoosh_cli.py` (extend)

- [ ] **Step 1: Write failing tests:**
  - `test_skill_mentions_push_destinations`: SKILL.md mentions `pushed_to` and `moves_from`; size test still <= 250 lines; no `pace mywhoosh` span (the span checker runs without plugins).
  - `test_notes_cover_checkin_and_moves` (plugin): `notes.md` mentions `pace mywhoosh status`, `sync --dry-run`, `profile show`, `profile set`, `push`, `unpush`, `repush`, `moves_from`, `renew_soon`, `--forget`, and the check-in order (profile set, sync, re-push); every `pace mywhoosh ...` span names a declared command with flags it takes.
- [ ] **Step 2: Run**; expected FAIL.
- [ ] **Step 3: Write.**
  - `notes.md`: the spec's "Coach (SKILL.md and plugin notes)" rules, as instructions to the coach.
  - SKILL.md Plan section (at most 2 net new lines; tighten nearby lines if needed): ask indoor or outdoor when a ride is planned; a loaded plugin that pushes sessions (its notes say how) takes indoor ones; `pushed_to` says where a session is; a move is unpush plus push, previewed together (`moves_from`), one yes; at a check-in, run each loaded plugin's check-in steps from its notes.
  - `docs/PLUGINS.md`: the `remote` record (`active`), `check_pushable` / `mark_pushed` / `clear_pushed`, `plan unpush --forget`, the plugin test conftest guards, and `mywhoosh` as the worked example.
  - Plugin `README.md`: setup (`pace mywhoosh login` from the athlete folder, the device approval email), commands, limits (unofficial API, 10 free slots, 15-day token), attribution.
  - If any code was ported from derbauer97/mywhoosh-mcp, check its notice is at the top of that file.
- [ ] **Step 4: Run** the pre-merge check; expected PASS.
- [ ] **Step 5: Commit** `docs(mywhoosh): coach notes, skill line, plugin docs`.

### Task 9: Live smoke test (controller, each write only on the athlete's explicit yes)

- [ ] **Step 1:** Copy the approved device id from the design session's scratchpad (`mywhoosh/live/state/device-id`) to `<athlete folder>/.pace/plugins/mywhoosh/secrets/device-id` (0600), so no new approval email is needed; if it is gone, expect one approval email.
- [ ] **Step 2:** The athlete runs `cd <folder> && pace mywhoosh login` in their terminal; then `pace mywhoosh status`.
- [ ] **Step 3:** Reads: `pace mywhoosh profile show`, `pace mywhoosh sync --dry-run` (expected: the existing rides are duplicates).
- [ ] **Step 4:** On yes: a throwaway cycling session for tomorrow (`pace plan add`), `pace mywhoosh push ID --dry-run`, push; the athlete checks it in the app; `pace mywhoosh unpush ID`; `pace plan remove ID`; credits back to 10.
- [ ] **Step 5:** Record the results in a "Live results" section at the end of this plan (no personal values); commit `docs(plan): MyWhoosh live smoke results`.

## Live results (2026-12-16, each write on the athlete's yes)

- Device id reused from the design-session check: `pace mywhoosh login` (run by the athlete from the athlete folder) succeeded with no new approval email; `status` showed a 15-day token, `renew_soon: false`, no hint.
- `profile show`: both FTP and weight out of sync with pace. `profile set`: dry run listed exactly the two paths; the real write changed only `FtpPlayer` (whole watts, written as a float) and `Weight`; re-read confirmed; `profile show` then reported both in sync.
- `sync --dry-run`: every MyWhoosh ride on the account reported `would_skip`, each matched to its Garmin activity; no cleanup.
- Push of a throwaway session (warmup ramp, 2 x (interval with note, cadence free ride), cooldown ramp): dry run showed the planned watts exactly at the MyWhoosh FTP and an 18:00 local calendar entry; the real push recorded `pushed_to: mywhoosh` with workout id, task id and FTP; `mywhoosh unpush` deleted the task, then the workout (confirmed absent); `plan remove` dropped the session; credits back to 10, no custom workouts left.
- Not exercised live: a real ride upload through `sync` (all rides were already on Garmin) and cleanup after a ridden session.
