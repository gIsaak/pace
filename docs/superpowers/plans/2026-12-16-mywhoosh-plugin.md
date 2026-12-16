# MyWhoosh Plugin Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A first-party `mywhoosh` plugin that pushes plan sessions to MyWhoosh, syncs MyWhoosh rides to Garmin Connect, and keeps the MyWhoosh FTP and weight in line with pace, with the plan recording where every pushed session is.

**Architecture:** Core gains a generic `remote` record on plan sessions (approach C): `pace.plan` owns the state, the checks and three functions plugins call; `plan push` previews moves. The plugin is a uv workspace member (`plugins/pace-mywhoosh/`) that talks to MyWhoosh's unofficial API with `requests`, behind one transport function the tests replace.

**Tech Stack:** Python 3.14, typer/click, requests, fitdecode (already in core), pytest + pytest-asyncio, uv workspace.

**Spec:** `docs/superpowers/specs/2026-12-16-mywhoosh-plugin-design.md` (read it first; this plan argues from it). Plugin contract: `docs/PLUGINS.md` and `docs/superpowers/specs/2026-12-15-plugin-plumbing-design.md`.

## Global Constraints

- Branch `mywhoosh-plugin` (based on `plugin-plumbing`); commit per task; never push.
- Every command prints exactly one JSON envelope (`pace.envelope.run`); every MyWhoosh or Garmin write has `--dry-run` and sends nothing with it.
- Plugin name `mywhoosh`; package `pace_mywhoosh` in `plugins/pace-mywhoosh/`; entry point `mywhoosh = "pace_mywhoosh.cli:plugin"`.
- No `__init__.py` in `plugins/pace-mywhoosh/tests/`; plugin test files are named `test_mywhoosh_*.py` (unique basenames across the repo).
- No live network in tests: every HTTP call goes through `pace_mywhoosh.http.send`, which the plugin's test conftest replaces with a fake that fails on any unrouted call.
- No personal data (ids, dates, values from the athlete's account) in code, tests, docs or commits. Synthetic FIT files only.
- Never put a token, password, device id or presigned URL in an envelope, a log line or an error message.
- ASCII only in every text sent to MyWhoosh; Description never empty.
- Error codes: transport failure `network`; HTTP 401 or missing/expired token `auth_required` with hint "Ask the user to run `pace mywhoosh login` in their own terminal. Do not run it yourself."; MyWhoosh refusal `rejected` with MyWhoosh's message; unexpected response shape `internal`. Plugin errors always carry their own hint (never the Garmin login hint).
- Values pinned by the spec: token renew warning under 3 days (`RENEW_SOON_DAYS = 3`); write polling every 2 s up to 45 s; first sync window 30 days; calendar start 18:00 local; FTP off at >= 1 W; weight off at >= 0.1 kg; FTP guard 50..600 W; free ride counted at 0.7 for metrics; login sends `Platform: "Android"`, `Action: 1001`.
- MIT attribution: any file ported from derbauer97/mywhoosh-mcp keeps its notice (`Copyright (c) 2026 derbauer97`, MIT); GPL/AGPL repositories are never copied.
- Pre-merge check: `uv sync --all-packages && .venv/bin/python -m pytest -q` and `.venv/bin/ruff check pace tests scripts conftest.py plugins`.

## Review Focus

1. **Token expires or is rejected in the middle of a batch** (push of 3 sessions, or sync of 4 rides): landed steps stay recorded in the plan / `synced.json`; the rest fail with `auth_required` and the login hint; nothing is left half-written without a record. Tests: Task 5 `test_push_401_mid_batch_keeps_landed_state`, Task 6 `test_sync_401_mid_batch_records_done_rides`.
2. **Dates across time zones**: a session date becomes 18:00 local; a ride's `startDatetime` is UTC, so a late-evening ride can fall on the next UTC day. Cleanup and the sync window compare local dates. Tests: Task 5 `test_calendar_start_is_local_18h`, Task 6 `test_cleanup_uses_local_date_of_task`.
3. **MyWhoosh answers with something unexpected** (HTML error page, `data` missing, `status: false`, non-FIT bytes): a clear `internal` / `rejected` error naming the call, never a traceback, never a token. Tests: Task 3 `test_send_non_json_and_missing_data`, Task 6 `test_sync_non_fit_body_fails_that_ride`.
4. **Bad FTP or power values**: MyWhoosh FTP 0 or missing, a target above 4x FTP, a zero-length step: push refused for that session with `bad_args`, no division by zero. Tests: Task 4 `test_convert_refuses_bad_ftp`, `test_convert_refuses_power_over_4x_ftp`.
5. **Slots full while re-pushing or moving**: a re-push overwrites in place and needs no free slot; a new push with 0 credits is refused before any write with the slot count. Tests: Task 5 `test_push_refused_when_no_slot`, `test_repush_needs_no_slot`.

---

### Task 1: Core: `remote` record, `pushed_to`, and the checks that cover it

**Files:**
- Modify: `pace/plan.py`, `pace/commands/plan.py`, `pace/matching.py`
- Test: `tests/test_plan.py` (extend), `tests/test_matching.py` (extend)

**Interfaces:**
- Produces (in `pace.plan`):
  - `pushed_to(s: dict) -> str | None`: `"garmin"` when `s["garmin"]` is set, else `s.get("remote", {}).get("plugin")` (None when `remote` missing or null).
  - `unpush_command(s: dict) -> str`: `"pace plan unpush {id}"` for Garmin, `"pace {plugin} unpush {id}"` for a plugin.
  - Sessions carry `remote` (null by default; `_new_session` sets `garmin=None, remote=None, pushed_as=None`). `remote` is not in `SESSION_FIELDS`.

- [ ] **Step 1: Write failing tests** in `tests/test_plan.py` (use the existing helpers there for building `data` and sessions; a plugin session is one with `remote={"plugin": "mywhoosh", "ids": {"workout_id": 1, "task_id": "t", "ftp": 250.0}}`, `pushed_as={"date": ..., "workout": ...}`, `status="pushed"`):
  - `test_new_session_has_null_remote`: `add_sessions` result has `"remote": None`.
  - `test_legacy_session_without_remote_reads_as_unpushed`: a session dict without the `remote` key: `pushed_to(s) is None`, `is_stale(s) is False`.
  - `test_pushed_to`: `"garmin"`, `"mywhoosh"`, `None` for the three cases.
  - `test_plugin_session_goes_stale_on_date_or_workout_change`: `set_session(... {"date": later})` gives `stale: True`.
  - `test_status_rule_covers_plugin_sessions`: `set_session(..., {"status": "skipped"})` on a future plugin session raises `bad_args` whose hint contains `pace mywhoosh unpush`.
  - `test_remove_refuses_plugin_session`: `remove_sessions` raises `bad_args`, message names the session, hint `unpush them first: pace mywhoosh unpush <id>`; nothing removed. Mixed Garmin and plugin sessions: the hint names both commands.
  - `test_new_plan_refuses_future_plugin_session`: `new_plan` raises `bad_args`; a plugin session whose `date` is past but `pushed_as.date` is today also blocks.
  - `test_remote_not_settable`: `set_session(..., {"remote": None})` raises `bad_args`.
  - In `tests/test_matching.py`: `test_match_rows_carry_pushed_to`: each session row in `match(...)` output has `pushed_to`.
  - `test_plan_show_sessions_carry_pushed_to`: invoke `pace plan show` through the CLI runner used in existing plan command tests; every session has `pushed_to`.

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_plan.py tests/test_matching.py -q`; expected: the new tests FAIL (`pushed_to` undefined / key missing).

- [ ] **Step 3: Implement.** Add `pushed_to` and `unpush_command`; replace every `s["garmin"] is not None` test in `_validate`, `remove_sessions`, `new_plan` with `pushed_to(s) is not None`, and their hints with the per-session `unpush_command` (group by command when several); `is_stale` returns False when `pushed_to(s) is None`; `_new_session` sets `remote=None`; `garmin_horizon` keeps its name and body (it already reads only `pushed_as`), docstring updated to "any destination". `plan show` maps sessions to `{**s, "pushed_to": plan.pushed_to(s)}`; `matching.match` adds `"pushed_to": plan.pushed_to(s)` to each session row (import from `pace.plan`; check for an import cycle and use a local helper in `matching` if one appears). `plan remove` help: "refused for any pushed session (unpush first)".

- [ ] **Step 4: Run** the full suite `.venv/bin/python -m pytest -q`; expected: all pass (existing Garmin tests unchanged).

- [ ] **Step 5: Commit** `feat(plan): remote push record and pushed_to; checks cover plugin pushes`.

### Task 2: Core: functions for plugins, move previews, `unpush --forget`

**Files:**
- Modify: `pace/plan.py`, `pace/planpush.py`, `pace/commands/plan.py`, `pace/commands/schema.py` (only if `plan unpush` flags are declared there by hand)
- Test: `tests/test_plan.py`, `tests/test_planpush.py` (extend; use the file that holds the existing push tests)

**Interfaces:**
- Consumes: `plan.pushed_to`, `plan.unpush_command` (Task 1).
- Produces (in `pace.plan`):
  - `check_pushable(data: dict, sid: int, plugin: str, *, sports: tuple[str, ...], today: date, dry_run: bool) -> tuple[dict, str | None]`: returns `(session, moves_from)`. Raises `PaceError`: `not_found` (no session); `bad_args` for skipped/done, sport not in `sports`, no workout, date before today; for a session on another destination (Garmin or another plugin) `bad_args` with hint `unpush_command(s)` unless `dry_run`, in which case it returns `moves_from` = that destination. A session already on `plugin` returns `moves_from=None`.
  - `mark_pushed(sid: int, plugin: str, ids: dict, *, snapshot: dict | None = None, scheduled: bool = False) -> dict`: in one `plan.transaction()`: refuses (`bad_args`) if the session is on Garmin or another plugin; sets `remote={"plugin": plugin, "ids": ids}`; sets `pushed_as=snapshot` when given; sets `status="pushed"` only when `scheduled`; recomputes `stale`; returns a deep copy. `not_found` if the session vanished.
  - `clear_pushed(sid: int, plugin: str) -> dict`: same transaction pattern; refuses if the session is not on `plugin`; sets `remote=None, pushed_as=None, status="planned"`.
  - `planpush.forget_sessions(ids: list[int], *, dry_run: bool, today: date, loaded: set[str]) -> dict`: per session, only when `pushed_to(s)` is a plugin not in `loaded`: clears the record (as `clear_pushed`); result per session `{"id", "ok", "action": "forgotten", "plugin", "remote", "warning": "the workout and calendar entry on <plugin> were left in place"}`; otherwise `ok: false` with `bad_args` (not on a plugin, or the plugin is loaded: hint its `unpush_command`).

- [ ] **Step 1: Write failing tests:**
  - `test_check_pushable_refusals`: each refusal above, with its code; `sports=("cycling",)` refuses a running session.
  - `test_check_pushable_dry_run_reports_moves_from`: Garmin session + `dry_run=True` returns `moves_from == "garmin"`; same call with `dry_run=False` raises `bad_args` with hint `pace plan unpush <id>`.
  - `test_mark_pushed_two_step`: `mark_pushed(..., snapshot=snap)` leaves status `planned`; then `scheduled=True` gives `pushed`; then `mark_pushed(sid, "mywhoosh", {"workout_id": None, ...})` (cleanup) keeps `pushed` and `pushed_as`.
  - `test_mark_pushed_refuses_garmin_session` and `test_clear_pushed_refuses_other_plugin`.
  - `test_plan_push_refuses_plugin_session`: `push_sessions([sid], dry_run=False, ...)` result `ok: false`, hint `pace mywhoosh unpush <sid>`; no Garmin write attempted (fake API records no call).
  - `test_plan_push_dry_run_previews_move`: same session with `dry_run=True`: `ok: true`, `moves_from: "mywhoosh"`, steps `upload` and `schedule` present, no `delete` step.
  - `test_plan_unpush_refuses_plugin_session`: hint `pace mywhoosh unpush <sid>`.
  - `test_forget_clears_session_of_missing_plugin`: `loaded=set()`: session ends `planned`, `remote` null, warning present; `dry_run=True` changes nothing.
  - `test_forget_refuses_loaded_plugin_and_garmin`.
  - `test_plan_unpush_forget_cli`: `pace plan unpush ID --forget --dry-run` returns the envelope with `dry_run: true`.

- [ ] **Step 2: Run** those tests; expected FAIL.

- [ ] **Step 3: Implement.** The three functions in `pace/plan.py` (mirror `planpush._persist` for the transaction). In `planpush._push_one`: after `_refusal`, if `plan.pushed_to(s)` is a plugin: dry run sets `res["moves_from"]` and skips the Garmin delete step; a real run returns `ok: false` with `bad_args`, hint `plan.unpush_command(s)`. `_result` includes `"moves_from": None`. In `_unpush_one`: a plugin session returns `ok: false` with that hint. `plan unpush` gains `--forget` (help: "Only for sessions on a plugin that is no longer installed: clear the record locally; the remote workout stays."); with it the command calls `forget_sessions(ids, dry_run=..., today=..., loaded=set(plugins.LOADED))` under `push_lock()` (not for dry runs, as `_batch`).

- [ ] **Step 4: Run** the full suite; expected all pass. `pace schema plan unpush` lists `--forget`.

- [ ] **Step 5: Commit** `feat(plan): plugin push functions, move previews, unpush --forget`.

### Task 3: Workspace, plugin package, transport and login

**Files:**
- Modify: `pyproject.toml` (root): add `[tool.uv.workspace] members = ["plugins/*"]`.
- Create: `plugins/pace-mywhoosh/pyproject.toml`, `plugins/pace-mywhoosh/pace_mywhoosh/__init__.py`, `.../http.py`, `.../auth.py`, `.../cli.py`, `.../notes.md` (placeholder text, filled in Task 8)
- Create: `plugins/pace-mywhoosh/tests/conftest.py`, `.../tests/mywhoosh_fakes.py`, `.../tests/test_mywhoosh_auth.py`, `.../tests/test_mywhoosh_cli.py`
- Modify: `tests/test_plugins.py` (`test_installed_plugins_load`)

**Interfaces:**
- Produces:
  - `pace_mywhoosh.NAME = "mywhoosh"`; `pace_mywhoosh.data_dir() -> Path`: `pace.plugins.data_dir(NAME)` plus a `.gitignore` of `*` in it (written once), so nothing the plugin keeps is ever committed.
  - `http.send(method: str, url: str, **kw) -> requests.Response`: the only place that touches the network (`requests.request(..., timeout=30)`).
  - `http.call(method: str, url: str, *, token: str | None, json: Any = None, params: dict | None = None, what: str) -> Any`: adds `Authorization: Bearer` when `token` is given; maps `requests.RequestException` -> `network`, 401 -> `auth_required` (login hint), other non-2xx -> `rejected` (message: `what` + MyWhoosh's `message` field when present, else the status), non-JSON body on 2xx -> returns `None` only for an empty body, else `internal`. `what` names the call in every error ("MyWhoosh activity list failed: ...").
  - `http.fetch(url: str, *, what: str) -> requests.Response`: no auth header; for presigned S3 URLs; never logs the URL.
  - `auth.Session` (frozen dataclass): `token: str`, `expires_at: int` (epoch s), `whoosh_id: str`.
  - `auth.device_id() -> str`: reads `secrets_dir(NAME)/device-id`, creating a uuid4 once (0600).
  - `auth.login(email: str, password: str) -> dict`: returns `{"expires_at": ISO-8601 UTC, "days_left": float}`; writes `secrets/session.json` (0600) with token, `exp` from the JWT, and `whoosh_id` = the JWT `userId` claim.
  - `auth.session() -> Session`: `auth_required` (login hint) when the file is missing or `expires_at <= now + 60`.
  - `auth.status() -> dict`: `{"logged_in": bool, "expires_at": str | None, "days_left": float | None, "renew_soon": bool}`; no network.
  - `auth.logout(*, dry_run: bool) -> dict`: deletes `session.json` only; keeps `device-id`.
  - `cli.plugin: pace.plugins.Plugin` with commands `mywhoosh login` (write false, human_only true), `mywhoosh status` (write false), `mywhoosh logout` (write false, local_write true, `--dry-run`).
  - Test fakes (`mywhoosh_fakes.py`): `FakeHttp` with `route(method, url_prefix, response_or_callable)`, `calls: list`, and `resp(status, json=None, text=None) -> requests.Response`; the conftest autouse fixture sets `pace.config.PACE_HOME` to `tmp_path / ".pace"`, installs a `FakeHttp` as `http.send` that raises `AssertionError` on unrouted calls, and yields it as fixture `fake_http`; helper `jwt(exp: int, user_id: str = "u1") -> str` builds an unsigned JWT.

- [ ] **Step 1: Workspace.** Root `pyproject.toml`: `[tool.uv.workspace] members = ["plugins/*"]`. Plugin `pyproject.toml`: name `pace-mywhoosh`, `requires-python = ">=3.14"`, dependencies `["pace-cli", "requests>=2"]`, `[tool.uv.sources] pace-cli = { workspace = true }`, the entry point, hatchling with `packages = ["pace_mywhoosh"]`. Run `uv sync --all-packages`; expected: `pace-mywhoosh` installed in `.venv` (`.venv/bin/python -c "import pace_mywhoosh"` succeeds).

- [ ] **Step 2: Write failing tests** (`test_mywhoosh_auth.py`):
  - `test_device_id_created_once_and_kept`: two calls return the same id; file mode 0600; lives under `secrets/`.
  - `test_login_success_stores_token_not_password`: routed login returns `Success: true` with `AccessToken=jwt(exp)`; the request body has `Platform == "Android"`, `Action == 1001`, `DeviceId == device_id()`; `session.json` contains the token and `exp`, and no file under the data dir contains the password string.
  - `test_login_device_trust_needs_email_approval`: `{"Success": false, "LoginType": 6, "Message": "Device trust verification required."}` -> `auth_required`, hint mentions approving the MyWhoosh email for the new "Android device" and running `pace mywhoosh login` again.
  - `test_login_already_logged_in`: `LoginType: 4` -> `auth_required`, hint "close the MyWhoosh app, wait a few minutes".
  - `test_login_wrong_password_is_rejected`: other `Success: false` -> `rejected` with MyWhoosh's message; the password is not in the error text.
  - `test_session_missing_or_expired_is_auth_required`.
  - `test_status_renew_soon`: `exp` 2 days ahead -> `renew_soon: True`; 10 days -> False; no HTTP call made.
  - `test_logout_keeps_device_id`.
  - `test_data_dir_is_git_ignored`: `data_dir()` holds a `.gitignore` containing `*`.
  - `test_send_non_json_and_missing_data` (in `test_mywhoosh_auth.py` or a `test_mywhoosh_http.py`): 200 with HTML body -> `internal`; 500 with JSON `message` -> `rejected` containing it; `requests.ConnectionError` -> `network`; 401 -> `auth_required` with the plugin login hint; no error text contains the token.
- `test_mywhoosh_cli.py`:
  - `test_schema_lists_mywhoosh_commands`: attach the real `plugin` with `tests`' `attached(FakeEP("mywhoosh", lambda: plugin))` pattern (import `plugin_fakes` the way `tests/test_plugins.py` does, or copy the minimal context manager); `pace schema mywhoosh` lists `login` (`human_only: true`), `status`, `logout` (`local_write: true`), each with `plugin: "mywhoosh"`, `exportable: false`, and the notes text.
  - `test_login_prompts_on_stderr`: run `mywhoosh login` with stdin `email\npassword\n` (or `MYWHOOSH_EMAIL`/`MYWHOOSH_PASSWORD` env): stdout is exactly one JSON envelope; prompts went to stderr.

- [ ] **Step 3: Run** `.venv/bin/python -m pytest plugins -q`; expected FAIL (modules missing).

- [ ] **Step 4: Implement** `http.py`, `auth.py`, `cli.py` (`login` reads `MYWHOOSH_EMAIL` / `MYWHOOSH_PASSWORD`, else prompts on stderr with `getpass` for the password), placeholder `notes.md`. The login URL is `https://services.mywhoosh.com/http-service/api/login`. JWT payload decoding is base64url of the middle part; no signature check.

- [ ] **Step 5: Strengthen `test_installed_plugins_load`** (`tests/test_plugins.py`): besides the current assertions, every `plugins/*/pyproject.toml` entry point name (read with `tomllib`) is among the discovered real entry points (so forgetting `uv sync --all-packages` fails the suite), and each loads onto the real `pace.cli.app` with status `loaded`.

- [ ] **Step 6: Run** the full suite and ruff (Global Constraints command); expected all pass.

- [ ] **Step 7: Commit** `feat(mywhoosh): workspace member, transport, login and token status`.

### Task 4: Workout conversion (pace DSL -> MyWhoosh custom workout)

**Files:**
- Create: `plugins/pace-mywhoosh/pace_mywhoosh/convert.py`
- Test: `plugins/pace-mywhoosh/tests/test_mywhoosh_convert.py`

**Interfaces:**
- Consumes: the pace workout DSL (`pace.workout`: `parse_duration`, `parse_distance`, `parse_range`, `RIDE_KMH`, `build_workout` for validation).
- Produces:
  - `ascii_text(s: str) -> str`.
  - `to_mywhoosh(dsl: dict, *, ftp: float, workout_id: int, name: str, description: str) -> dict`: the full custom-workout JSON (field set and constant values as the spec's "Workout conversion" section and the MIT client's `build_workout`; `AuthorName: "pace"`; `ERGMode: "E_ON"`; `WorkoutSteps` mirrors `WorkoutStepsArray` keyed by `str(Id)`).
  - `metrics(steps: list[dict], ftp: float) -> dict` with keys `TSS`, `IF`, `KJ`.
  - Raises `PaceError("bad_args", ...)` with a hint for: `ftp` missing, <= 0 or outside 50..600; sport not cycling; an `open` step ("give the step a duration"); a power target above 4x FTP; a zero total time.

- [ ] **Step 1: Write failing tests** (FTP 250 throughout; build DSLs inline):
  - `test_power_range_becomes_midpoint_fraction`: interval `power: "200-220"` -> `E_Normal`, `Power == 0.84` (210/250).
  - `test_warmup_and_cooldown_ranges_become_ramps`: warmup `"125-175"` -> `E_WarmUp`, Start 0.5, End 0.7; cooldown `"125-175"` -> `E_CoolDown`, Start 0.7, End 0.5.
  - `test_no_target_is_free_ride` and `test_cadence_target_sets_rpm_on_free_ride` (`"85-95"` -> `Rpm == 90`, `E_FreeRide`).
  - `test_hr_target_becomes_free_ride_with_message`: one `WorkoutMessage` at `Time == 0` mentioning `140-150`.
  - `test_distance_step_converts_at_ride_speed`: `"10km"` -> `Time == round(10 / RIDE_KMH * 3600)` and a message naming `10km`.
  - `test_repeats_expand_with_shared_interval_ids`: `repeat 3` of (interval, recovery) gives 6 steps with one `IntervalId` (> 0), sequential `Id` 1..n; a nested repeat expands fully, inner groups get their own `IntervalId`.
  - `test_note_becomes_message`.
  - `test_text_is_ascii_and_description_never_empty`: name `"Sweet spot – 3×12"` -> `"Sweet spot - 3x12"`; empty description falls back to the name.
  - `test_totals`: `Time` = sum of steps; `StepCount`; `TSS`, `IF`, `KJ` > 0 and finite.
  - `test_convert_refuses_open_step`, `test_convert_refuses_bad_ftp` (0, None, 700), `test_convert_refuses_power_over_4x_ftp`, `test_convert_refuses_non_cycling`.
  - `test_round_trip_watts`: for every `E_Normal` step, `round(Power * ftp)` equals the planned midpoint watts.

- [ ] **Step 2: Run**; expected FAIL.

- [ ] **Step 3: Implement** `convert.py`. Fractions rounded to 6 decimals. Metrics: per-second series (ramps linear, free ride 0.7), 30 s rolling mean, IF = 4th-power mean of the rolling series ^ 0.25, TSS = hours x IF^2 x 100, KJ = sum(series) x ftp / 1000; rounded (IF 3 decimals, TSS and KJ 1).

- [ ] **Step 4: Run**; expected PASS.

- [ ] **Step 5: Commit** `feat(mywhoosh): convert plan workouts to MyWhoosh custom workouts`.

### Task 5: Push and unpush

**Files:**
- Create: `plugins/pace-mywhoosh/pace_mywhoosh/client.py` (workouts, credits, tasks, player read), `.../push.py`
- Modify: `.../cli.py` (commands `mywhoosh push`, `mywhoosh unpush`)
- Test: `plugins/pace-mywhoosh/tests/test_mywhoosh_push.py`

**Interfaces:**
- Consumes: `http.call`, `http.fetch`, `auth.session`, `convert.to_mywhoosh`, `plan.check_pushable`, `plan.mark_pushed`, `plan.clear_pushed`, `plan.load`, `plan.garmin_horizon`, `planpush.push_lock`.
- Produces:
  - `client.ftp(sess) -> float` (player data `PlayerDataStruct.PlayerPersonalStruct.FtpPlayer`); `client.player_data(sess) -> dict`.
  - `client.list_workouts(sess) -> list[dict]` (zip via `http.fetch`, retry 403/404 up to 6 times 2 s apart; 400 "No workouts found" -> `[]`).
  - `client.upload_workout(sess, w: dict) -> None` (`status: false` with "credit" in the message -> `rejected` with the slots hint).
  - `client.delete_workout(sess, wid: int) -> bool` (False when already gone).
  - `client.credits(sess) -> int`.
  - `client.create_task(sess, body: dict) -> str` (the `TaskId` from the response `data`).
  - `client.delete_task(sess, task_id: str) -> bool` (404 `TASK_NOT_FOUND_TASK_DELETION` -> False).
  - `client.list_tasks(sess, start: int, end: int) -> list[dict]`.
  - `client.wait_until(pred: Callable[[list[dict]], bool], sess, *, timeout_s: float = 45, every_s: float = 2) -> bool` (polls `list_workouts`; tests set `every_s=0`).
  - `push.CAL_HOUR = 18`.
  - `push.push_sessions(ids: list[int], *, dry_run: bool, force: bool, today: date) -> dict` and `push.unpush_sessions(ids: list[int], *, dry_run: bool, today: date) -> dict`: result `{"results": [...], "done": int, "failed": int}` plus `"dry_run": true` on dry runs; each result `{"id", "ok", "action", "steps", "error", "remote", "moves_from", "session"}`; a dry-run push result adds `"preview": {"workout": <MyWhoosh JSON>, "task": <task body>, "ftp": float, "free_slots": int}`. All sessions failing with no step done raises the first error (as `planpush._finish`).

- [ ] **Step 1: Write failing tests** (plan file under the test `PACE_HOME`; `fake_http` routes for player data, credits, workout upload/list/delete, task create/delete):
  - `test_push_creates_workout_then_task_and_records_both`: after a run, the session has `status: "pushed"`, `remote.ids == {"workout_id": <id>, "task_id": "<TaskId>", "ftp": 250.0}`, `pushed_as` set; calls in order: player, credits, upload, list (poll), task create.
  - `test_push_dry_run_sends_nothing`: only GETs/reads routed; preview has workout, task, ftp, free_slots; plan file unchanged.
  - `test_dry_run_previews_move_from_garmin`: Garmin session, dry run: `moves_from == "garmin"`, preview present; a real run is refused with hint `pace plan unpush <id>`.
  - `test_push_refused_when_no_slot`: credits 0, new push -> `ok: false`, `bad_args`, message names the slot count; no upload call.
  - `test_repush_needs_no_slot`: stale session already on MyWhoosh, credits 0: old task deleted, workout uploaded with the **same** `Id`, new task created; no workout delete call.
  - `test_unchanged_pushed_session_skipped_unless_force`.
  - `test_calendar_start_is_local_18h`: task `TaskStartedTimeEpoc` == local 18:00 of the session date (compute with `datetime(...).timestamp()` under `TZ` set via monkeypatch + `time.tzset()`), `TaskEndEpochTime` = start + workout `Time`, `TaskTypeId == str(workout_id)`, `SportMode == "E_Cycling"`.
  - `test_failure_after_upload_keeps_workout_id`: task create fails (`rejected`): session has `remote.ids.workout_id` set, `status` not `pushed`; a second push overwrites that workout (same `Id`) and creates the task.
  - `test_push_401_mid_batch_keeps_landed_state`: two sessions; 401 on the second's upload: first `pushed`, second `ok: false` `auth_required`; no exception.
  - `test_unpush_deletes_task_then_workout_and_clears`: order task delete, workout delete; session `planned`, `remote` null; already-gone 404s count as done.
  - `test_unpush_refuses_past_session` (uses `garmin_horizon`).
  - `test_push_holds_push_lock`: a real run enters `planpush.push_lock()` (patch it with a recording context manager).
- [ ] **Step 2: Run**; expected FAIL.
- [ ] **Step 3: Implement** `client.py` (URLs as in the spec's Live findings) and `push.py` following the spec's "Push and unpush" sequence; save state with `mark_pushed` after the upload (`scheduled=False`) and after the task (`scheduled=True`). Workout `Id`: `int(time.time())`, bumped until not in `list_workouts` ids nor issued in this run. Name and description per the spec ("Text"). CLI commands `mywhoosh push ID... [--force] [--dry-run]` and `mywhoosh unpush ID... [--dry-run]`, both `write: true`.
- [ ] **Step 4: Run** plugin tests and the full suite; expected PASS.
- [ ] **Step 5: Commit** `feat(mywhoosh): push and unpush plan sessions`.

### Task 6: Activity sync and slot cleanup

**Files:**
- Create: `plugins/pace-mywhoosh/pace_mywhoosh/sync.py`
- Modify: `.../client.py` (activities, download link), `.../cli.py` (`mywhoosh sync`)
- Test: `plugins/pace-mywhoosh/tests/test_mywhoosh_sync.py` (build synthetic FIT bytes with a minimal header carrying `.FIT` at bytes 8..12; `upload_file` is monkeypatched)

**Interfaces:**
- Consumes: `client.*` (Task 5), `auth.session`, `pace.upload.upload_file(path, *, name=None, type_key=None, dry_run=False) -> dict` (async), `plan.load`, `plan.mark_pushed`, `planpush.push_lock`, `pace_mywhoosh.data_dir`.
- Produces:
  - `client.list_activities(sess, page: int) -> dict` (`data` with `results`, `totalPages`).
  - `client.download_link(sess, file_id: str) -> str`.
  - `sync.FIRST_WINDOW_DAYS = 30`; `sync.SYNCED = "synced.json"` in `pace_mywhoosh.data_dir()` (Task 3).
  - `sync.window_start(record: dict, since: date | None, today: date) -> datetime` (aware UTC): `since` wins; else the oldest `failed` ride's start; else just after the newest `uploaded`/`noop` start; else `today - 30 days`.
  - `sync.sync(*, since: date | None, dry_run: bool, today: date) -> dict`: `{"rides": [{"file_id", "start", "title", "duration", "distance_km", "outcome": "uploaded"|"noop"|"failed"|"would_upload"|"would_skip", "garmin_id", "duplicate_of", "error"}], "cleanup": [{"session_id", "workout_id", "reason": "completed"|"past", "ok", "error"}], "dry_run"?: true}`.
  - `sync.cleanup_candidates(sessions: list[dict], tasks: list[dict], today: date) -> list[dict]`: MyWhoosh sessions with a non-null `workout_id` whose task is `E_Completed` or whose date is before `today` (local dates).

- [ ] **Step 1: Write failing tests:**
  - `test_window_rules`: the four cases of `window_start`.
  - `test_paging_stops_at_total_pages_and_window`: 3 pages, window cuts inside page 2: page 3 never requested.
  - `test_dry_run_reports_duplicates_without_uploading`: `upload_file(..., dry_run=True)` used; outcomes `would_upload` / `would_skip`; `synced.json` not written; no FIT file left in the temp dir.
  - `test_run_uploads_oldest_first_and_records`: two new rides: uploaded in start order; `synced.json` records both with Garmin ids; the name passed to `upload_file` is the MyWhoosh `title`.
  - `test_failed_ride_is_retried_after_newer_ride_synced`: first sync: ride A fails, B uploads; second sync lists A again (window from A) and records it.
  - `test_sync_non_fit_body_fails_that_ride`: bytes without `.FIT` -> that ride `failed` with `internal`, others continue.
  - `test_gzip_body_is_unpacked`.
  - `test_expired_link_retried_once`: S3 403 then 200 -> one extra `download_link` call.
  - `test_sync_401_mid_batch_records_done_rides`.
  - `test_cleanup_deletes_workout_keeps_task`: completed task -> workout delete only; session keeps `pushed`, `remote.ids.workout_id` null, `task_id` kept; dry run lists it without deleting.
  - `test_cleanup_uses_local_date_of_task`: a session dated yesterday local is cleaned up even if its task epoch is today in UTC; a session today with a `E_NotStarted` task is not.
  - `test_no_ride_data_left_on_disk`: after a run, no `.fit` file under `PACE_HOME` or the temp dir.
- [ ] **Step 2: Run**; expected FAIL.
- [ ] **Step 3: Implement** `sync.py` and the client calls; download into `tempfile.TemporaryDirectory()`; check `.FIT` at bytes 8..12 after gunzip (`1f 8b`); per-ride errors caught into the ride's `error`; cleanup under `push_lock()` (real runs only). CLI `mywhoosh sync [--since DATE] [--dry-run]`, `write: true`.
- [ ] **Step 4: Run**; expected PASS.
- [ ] **Step 5: Commit** `feat(mywhoosh): sync rides to Garmin Connect and free used workout slots`.

### Task 7: Profile (FTP and weight)

**Files:**
- Modify: `pace/cyclingzones.py` (one public helper), `tests/test_cyclingzones.py` (or the file holding `power_floors` tests)
- Create: `plugins/pace-mywhoosh/pace_mywhoosh/profile.py`
- Modify: `.../client.py` (`put_player_data`), `.../cli.py` (group `mywhoosh profile` with `show` and `set`)
- Test: `plugins/pace-mywhoosh/tests/test_mywhoosh_profile.py`

**Interfaces:**
- Produces:
  - `cyclingzones.current_ftp_w(data: dict | None = None) -> int | None`: `R(zones._power(current(data)["lt2"], "lt2"))`, the value `zones push --sport cycling` sends as Garmin's FTP; None without a current LT2 power.
  - `client.put_player_data(sess, record: dict) -> None` (PUT, `Action: 1051`, `PlayerData=json.dumps(record)`).
  - `profile.FTP_TOLERANCE_W = 1`, `profile.WEIGHT_TOLERANCE_KG = 0.1`, `profile.FTP_RANGE = (50, 600)`.
  - `profile.latest_weight_kg(today: date) -> tuple[float, str] | None`: newest weigh-in over the last 90 days through `pace.api.safe_call("get_weigh_ins", start, end)` (kg, date); Garmin errors propagate as `PaceError.from_api`.
  - `profile.show(today: date) -> dict`: `{"mywhoosh": {"ftp", "weight_kg"}, "pace": {"ftp", "weight_kg", "weight_date"}, "in_sync": {"ftp": bool | None, "weight": bool | None}, "repush": [session ids]}` (`repush`: future MyWhoosh sessions whose `remote.ids.ftp` differs from MyWhoosh's FTP; None in `in_sync` when pace has no value).
  - `profile.set_profile(*, ftp: float | None, weight_kg: float | None, dry_run: bool, today: date) -> dict`: with neither given, sets whichever is out of sync from pace (`bad_args` when nothing is out of sync or pace has no value); result `{"changed": {path: [before, after]}, "dry_run"?}`; after the PUT, re-reads and diffs every leaf path; any change other than the requested ones, or a requested one not landed, raises `internal` listing the paths.
  - CLI: `mywhoosh profile show` (read), `mywhoosh profile set [--ftp W] [--weight KG] [--dry-run]` (write).

- [ ] **Step 1: Write failing tests:**
  - `test_current_ftp_w` (core): a current LT2 record with power 251.6 -> 252; none -> None.
  - `test_show_flags`: MyWhoosh FTP 250 vs pace 251 -> `in_sync.ftp` False; 250.4 vs 250 -> True; weight 70.0 vs 70.1 -> False, 70.0 vs 70.05 -> True.
  - `test_show_lists_repush_sessions`.
  - `test_set_changes_only_ftp_and_weight`: the PUT body's `PlayerData` parses to the read record with only the two paths changed; re-read matches -> `changed` lists them.
  - `test_set_detects_unexpected_change`: re-read differs in another path -> `internal` naming it.
  - `test_set_dry_run_sends_nothing`.
  - `test_set_refuses_ftp_out_of_range` (40, 650).
  - `test_set_with_nothing_out_of_sync_is_bad_args`.
- [ ] **Step 2: Run**; expected FAIL.
- [ ] **Step 3: Implement.** Paths: `PlayerDataStruct.PlayerPersonalStruct.FtpPlayer` (float) and `PlayerDataStruct.PlayerProfileStruct.Weight` (float kg). The weigh-in API returns grams in `dailyWeightSummaries[].latestWeight.weight` (check the shape against `pace log weight list` output in an existing test fixture; convert to kg, 1 decimal).
- [ ] **Step 4: Run**; expected PASS.
- [ ] **Step 5: Commit** `feat(mywhoosh): profile show and set (FTP, weight)`.

### Task 8: Coach notes, SKILL line, docs

**Files:**
- Modify: `plugins/pace-mywhoosh/pace_mywhoosh/notes.md`, `pace/skills/pace/SKILL.md`, `docs/PLUGINS.md`
- Create: `plugins/pace-mywhoosh/README.md`, `plugins/pace-mywhoosh/LICENSE-THIRD-PARTY` (only if code was ported in Tasks 3-7)
- Test: `tests/test_skill.py` (extend), `plugins/pace-mywhoosh/tests/test_mywhoosh_cli.py` (extend)

- [ ] **Step 1: Write failing tests:**
  - `test_skill_mentions_push_destinations` (`tests/test_skill.py`): SKILL.md mentions `pushed_to` and `moves_from` and stays <= 250 lines (existing size test); it names no `pace mywhoosh` span (the span checker would fail: plugins are not loaded in tests).
  - `test_notes_cover_checkin_and_moves` (plugin): `notes.md` mentions `pace mywhoosh status`, `sync --dry-run`, `profile show`, `profile set`, `push`, `unpush`, `moves_from`, `renew_soon`, and the check-in order (profile, sync, re-pushes); every `pace mywhoosh ...` span in it names a declared command with flags it takes.
- [ ] **Step 2: Run**; expected FAIL.
- [ ] **Step 3: Write.**
  - `notes.md`: the spec's "Coach (SKILL.md and plugin notes)" rules, as instructions to the coach.
  - SKILL.md (Plan section, at most 2 net new lines; tighten nearby lines if needed): when a ride is planned, ask indoor or outdoor; a loaded plugin that pushes sessions (its notes say how) takes indoor ones; `pushed_to` says where a session is; a move is unpush plus push, previewed together (`moves_from`), one yes; at a check-in, run each loaded plugin's check-in steps from its notes.
  - `docs/PLUGINS.md`: the `remote` record, `check_pushable` / `mark_pushed` / `clear_pushed`, `plan unpush --forget`, and `mywhoosh` as the worked example (layout, tests, conftest pattern).
  - Plugin `README.md`: setup (`pace mywhoosh login`, the device approval email), commands, limits (unofficial API, 10 free slots, 15-day token), attribution.
- [ ] **Step 4: Run** the full suite and ruff; expected PASS.
- [ ] **Step 5: Commit** `docs(mywhoosh): coach notes, skill line, plugin docs`.

### Task 9: Live smoke test (controller, each write only on the athlete's explicit yes)

- [ ] **Step 1:** Copy the approved device id from the session scratchpad (`.../scratchpad/mywhoosh/live/state/device-id`) to `<athlete folder>/.pace/plugins/mywhoosh/secrets/device-id` (0600) so no new approval email is needed; if it is gone, expect one approval email.
- [ ] **Step 2:** The athlete runs `pace mywhoosh login` in their terminal from the athlete folder; then `pace mywhoosh status`.
- [ ] **Step 3:** Reads: `pace mywhoosh profile show`, `pace mywhoosh sync --dry-run` (expected: the four existing rides are duplicates).
- [ ] **Step 4:** On yes: add a throwaway cycling session for tomorrow (`pace plan add`), `pace mywhoosh push ID --dry-run`, then push; the athlete checks it in the app; `pace mywhoosh unpush ID`; `pace plan remove ID`. Credits back to 10.
- [ ] **Step 5:** Record the results in a "Live results" section at the end of this plan (no personal values) and commit `docs(plan): MyWhoosh live smoke results`.
