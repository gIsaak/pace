# Activity Upload Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `pace activity upload FILE` puts one FIT or GPX file on Garmin Connect, skips it when Garmin already has the activity, and fixes the type and elevation source Garmin gets wrong, so the coach sees MyWhoosh rides and phone recordings like any other activity.

**Architecture:** A new module `pace/upload.py` holds the whole flow (`upload_file`), which the new `activity upload` command wraps and a later plugin may call.
Local file reading (FIT via `fitdecode`, GPX via `xml.etree`) and the duplicate rule are pure functions.
Garmin calls go through `safe_call`, which learns to take a callable, so the raw upload (keeping the 409 body) and the elevation toggle (empty body) run under the same rate limiter and error mapping as every other call.

**Tech Stack:** Python 3.14, typer, garminconnect 0.2.38 (`upload_activity`'s request, `get_activities_by_date`, `get_activity`, `get_activity_types`, `connectapi`, `garth.post`), fitdecode, pytest + typer `CliRunner`.

**Spec:** `docs/superpowers/specs/2026-12-14-activity-upload-design.md` (decisions of 2026-12-14 at its end).

**Branch:** create `activity-upload` from `fork-master` (local `master` tracks upstream; do not branch from it).

## Global Constraints

- stdout = exactly one compact JSON envelope; error codes unchanged (`bad_args` exit 2).
- `--dry-run` reads (activity types when cold, one live activity list) and writes nothing; it is the third listed dry-run exception, documented in CONTRACT and `WRITES.dry_run`.
- New result values: `resource` adds `activity`; `action` adds `noop` (a duplicate).
- Once Garmin has returned the activity id, nothing fails the command: later failures are `warnings` on an `ok` envelope.
- No activity field is written except the name, type and elevation source of the activity this call uploaded; never send the whole `summaryDTO` back.
- Reads inside the upload flow are live (never the cache) and store nothing.
- No new dependencies. ASCII only; markdown newline after each period. No Claude attribution in commits. Tests `.venv/bin/python -m pytest -q`; `.venv/bin/ruff check pace tests scripts` clean at every commit.
- Live writes only in Task 0 and Task 6, each after the user's explicit go-ahead.

## Review Focus

1. A missing path, a directory, a wrong extension (`.tcx` included), an unreadable or truncated file, or one shorter than 60 s is `bad_args` before any Garmin call (the library's `FileNotFoundError` would otherwise surface as `auth_required`) (Task 2).
2. Times: FIT timestamps, and GPX times with `Z`, with an offset and with no zone, all end up as aware UTC; Garmin's `startTimeGMT` (naive GMT string) is parsed as UTC, never local (Tasks 2, 3).
3. The duplicate rule at its edges: overlap exactly half the shorter, touching spans (zero overlap), a Garmin row without `elapsedDuration`, either side `other` (Task 3).
4. A 409 never becomes an error; a 2xx without an activity id never loses the upload (lookup, then `id: null` with a warning) (Task 4).
5. The elevation toggle is sent only while `elevationCorrected` is true, so a re-run cannot switch the correction back on; its empty response is not parsed as JSON (Task 4).
6. A `PUT` or toggle failure after the upload leaves `ok: true` with the id (Task 4).

## File Map

| Path | Responsibility |
|---|---|
| `pace/api.py` | `safe_call` accepts a callable `fn(api)` besides a method name |
| `pace/upload.py` | `FileInfo`, `read_file`, `GPX_TYPES`, `is_duplicate`, `upload_file` |
| `pace/commands/activity.py` | `activity upload` command |
| `pace/commands/schema.py` | command entry; `WRITES` texts |
| `docs/CONTRACT.md`, `README.md`, `docs/PLUGINS.md` | contract and docs |
| `pace/skills/pace/SKILL.md`, `pace/skills/pace/reference.md` | coach |
| `tests/fitenc.py` | `encode_fit` and `fit_ts`, moved out of `tests/test_fit.py` for reuse |
| `tests/test_api_errors.py`, `tests/test_upload.py`, `tests/test_activity.py`, `tests/test_schema.py`, `tests/test_skill.py` | tests |

---

### Task 0: Live checks (controller only, with the user)

The spec's Task 0, on the athlete's account, each write after the user's yes.
Run from the athlete folder with the repo venv; a scratch script in the session scratchpad calls the library directly (no pace code exists yet).
Record the answers in a "Task 0 results" section of this plan before Task 2 starts; Tasks 2 to 4 below name what they depend on.

- [ ] **Step 1: Upload a MyWhoosh FIT** downloaded from mywhoosh.com with `api.garth.post("connectapi", "/upload-service/upload", files=..., api=True)`.
  Record: HTTP status, body (is `detailedImportResult.successes[].internalId` there at once, or only `uploadId`?), the Garmin type the ride gets, whether `pace activity details` has HR, power and cadence, `metadataDTO.elevationCorrected`, the file's `session` `sport`/`sub_sport`, and whether its checksum is valid (`fitdecode` with `CrcCheck.RAISE`; pace reads with `WARN` either way).
- [ ] **Step 2: Upload it again**: the 409 body; does `failures[].internalId` carry the existing id?
- [ ] **Step 3: One GPX through the library**: a new phone recording exported from Strava (Export Original), or a backfill GPX whose import the user deletes by hand first.
  Record: type (`other`?), name, `elevationCorrected` on the first read after upload, and how long until `get_activity` stops returning 404.
- [ ] **Step 4: `PUT /activity-service/activity/{id}`** with `activityId`, `activityName`, `activityTypeDTO` right after step 3's upload: accepted at once or 404 first.
- [ ] **Step 5: Elevation toggle** on step 3's activity: status and body of `POST /activity-service/activity/toggleElevationCorrection/{id}` with form `elevationCorrected=true`; does a body of `false` change anything (does it read the body or just flip)?
  Leave the activity on the device elevation.
- [ ] **Step 6: `get_activity_types()`**: top-level shape; each entry's `typeId`, `typeKey`, `parentTypeId`.
- [ ] **Step 7: `trk/type` values** in the backfill's GPX files (local, no call): the distinct values and what each was on Strava.
- [ ] **Step 8: Echo**: with the Strava "Activities" permission on in Garmin Connect, step 1's ride does not show up on Strava a second time within a day.
  If it does, stop here: the user picks a fix before Task 1 (spec, Decisions, 3).

### Task 0 results (controller, 2026-12-14)

Read-only parts, from the backfill files (`~/Downloads/strava_to_garmin`) and the account:

- Step 1 (local and read side): the 3 MyWhoosh FITs (Strava "Export Original") have `file_id.manufacturer` `mywhoosh`, `session` `sport` `cycling`, `sub_sport` `virtual_activity`, and a valid checksum under `CrcCheck.RAISE`.
  Imported through the web page they landed as `virtual_ride`, `metadataDTO.elevationCorrected` false, `manufacturer` `MYWHOOSH`, with `directPower`, `directBikeCadence`, `directHeartRate` in the details.
  So FIT uploads need neither the type `PUT` nor the elevation step (Task 4, steps 6 and 7: the FIT branches stay off), pending the library upload below.
- Step 6: `get_activity_types()` returns a list (156 entries), each with `typeId`, `typeKey`, `parentTypeId` (also `isHidden`, `restricted`, `trimmable`, `usesConnectedGps`).
  `running` 1/17, `cycling` 2/17, `hiking` 3/17, `other` 4/17, `trail_running` 6/1, `walking` 9/17, `indoor_cycling` 25/2, `virtual_ride` 152/2.
- Step 7: Strava's GPX `trk/type` values are Garmin type keys already: `running` (17 files), `trail_running` (63), `cycling` (1); all times end in `Z`.
  `GPX_TYPES` = `{"running": "running", "trail_running": "trail_running", "cycling": "cycling", "walking": "walking", "hiking": "hiking"}`.
- Step 2 (library, user's yes): re-uploading the 2026-12-13 MyWhoosh FIT (on Garmin as 25391613203) gives HTTP 409 with body `{"detailedImportResult": {"uploadId": "", ..., "successes": [], "failures": [{"internalId": 25391613203, "externalId": "1166115820", "messages": [{"code": 202, "content": "Duplicate Activity."}]}]}}`; nothing was created.
- Steps 1 (a new upload through the library), 3 to 5 and 8: not run (the user chose the 409 probe only).
  Task 4 builds the success path, the `PUT` retries and the toggle as designed (id from `successes[].internalId`, else the list lookup; 404 retries; toggle only while the flag is true, checked by a second read), and Task 6 verifies them live.

### Task 1: `safe_call` takes a callable

**Files:**
- Modify: `pace/api.py`
- Test: `tests/test_api_errors.py`

**Interfaces:**
- Produces: `safe_call(method: str | Callable[[Garmin], Any], *args, **kwargs)`; a callable is called as `fn(get_api(), *args, **kwargs)` in the worker thread, under the limiter and budget, with the same exception mapping as a method name.
  The log line names a callable by `fn.__name__`.

- [ ] **Step 1: Failing tests** in `tests/test_api_errors.py`, with `get_api` patched to a sentinel object:
  `test_safe_call_callable_gets_client` (`fn(api, 1, k=2)` receives the sentinel, `1`, `k=2`; `safe_call` returns `(True, result, None)`);
  `test_safe_call_callable_409_is_rejected` (a `GarthHTTPError` with status 409 raised in `fn` -> `err.code == "rejected"`, `err.http == 409`);
  `test_safe_call_callable_500_classified` (status 500 -> `classify_http(500, ...)`'s code);
  `test_safe_call_callable_takes_slot` (`limiter.acquire` awaited once).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_api_errors.py -q -k callable`; expected: 4 failed.
- [ ] **Step 3: Implement** in `_call`: `method = fn if callable(fn) else getattr(api, fn)`, the api passed first when callable; the `connectapi` special case stays keyed on the string name.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` and `.venv/bin/ruff check pace tests scripts`; expected: all pass, ruff clean.
- [ ] **Step 5: Commit** `feat(api): let safe_call run a callable on the client`.

### Task 2: Reading the file `pace/upload.py`

**Files:**
- Create: `pace/upload.py`, `tests/fitenc.py`, `tests/test_upload.py`
- Modify: `tests/test_fit.py` (import `encode_fit`, `fit_ts` from `tests/fitenc.py`)

**Interfaces:**
- Produces:
  - `FileInfo` (frozen dataclass): `path: Path`, `fmt: "fit" | "gpx"`, `start: datetime` (aware UTC), `elapsed_s: float`, `sport: str` (a `pace.sports` family), `name: str | None` (GPX `trk/name`), `type_key: str | None` (GPX: `trk/type` through `GPX_TYPES`; FIT: `sport`/`sub_sport` through `FIT_SPORTS`; None when unmapped).
  - `read_file(path: str | Path) -> FileInfo`; `PaceError("bad_args")` naming the file and the reason for: missing, not a file, extension not `.fit|.gpx` (case-insensitive), unreadable or no times, `elapsed_s < 60`.
  - `GPX_TYPES: dict[str, str]`: `trk/type` value (lowercased) -> Garmin type key, filled from Task 0 step 7.
  - `FIT_SPORTS: dict[tuple[str, str | None], str]`: fitdecode's `(sport, sub_sport)` -> Garmin type key, looked up with `sub_sport` first and then `(sport, None)`; at least `("cycling", "virtual_activity")` -> `virtual_ride`, `("cycling", "indoor_cycling")` -> `indoor_cycling`, `("cycling", None)` -> `cycling`, `("running", None)` -> `running`, `("walking", None)` -> `walking`, `("hiking", None)` -> `hiking`; `sport` = `pace.sports.family(type_key)`.

- [ ] **Step 1: Move the FIT encoder**: `encode_fit` and `fit_ts` from `tests/test_fit.py` to `tests/fitenc.py`; `test_fit.py` imports them.
  Run `.venv/bin/python -m pytest tests/test_fit.py -q`; expected: pass.
- [ ] **Step 2: Failing tests** in `tests/test_upload.py`, files written to `tmp_path`:
  `test_read_fit_virtual_ride` (`session` with `start_time` 2026-12-13T17:03:40Z, `total_elapsed_time` 3600, `sport` cycling, `sub_sport` virtual_activity -> `start == datetime(2026, 12, 13, 17, 3, 40, tzinfo=UTC)`, `elapsed_s == 3600`, `type_key == "virtual_ride"`, `sport == "cycling"`);
  `test_read_fit_bad_crc_still_reads` (last two bytes flipped -> same `FileInfo`);
  `test_read_gpx_times` parametrized over `2026-12-01T07:00:00Z`, `2026-12-01T08:00:00+01:00` and `2026-12-01T07:00:00` -> all `start == datetime(2026, 12, 1, 7, 0, tzinfo=UTC)`;
  `test_read_gpx_name_and_type` (`trk/name` "Morning Run", a `trk/type` in `GPX_TYPES` -> `name`, `type_key`, `sport == "running"`);
  `test_read_gpx_unmapped_type` (`trk/type` "zzz" -> `type_key is None`, `sport == "other"`);
  `test_read_upper_case_extension` (`RIDE.FIT` reads);
  `test_read_file_bad_args` parametrized: missing path, a directory, `x.tcx`, `x.txt`, a truncated FIT, a GPX with one point, a GPX of 59 s -> `PaceError` with `code == "bad_args"` and the file name in the message.
- [ ] **Step 3: Run** `.venv/bin/python -m pytest tests/test_upload.py -q`; expected: fail (no module `pace.upload`).
- [ ] **Step 4: Implement** `read_file`. FIT: `fitdecode.FitReader(..., check_crc=CrcCheck.WARN)`, first `session` frame. GPX: `xml.etree.ElementTree` with namespace-agnostic tags (`{*}trkpt`), elapsed = last time - first time. Any decode error -> `bad_args` with the file name and a short reason.
- [ ] **Step 5: Run** `.venv/bin/python -m pytest -q` and `.venv/bin/ruff check pace tests scripts`; expected: all pass, ruff clean.
- [ ] **Step 6: Commit** `feat(upload): read start, length and sport from FIT and GPX`.

Depends on Task 0 steps 1 (the MyWhoosh FIT's `sport`/`sub_sport`) and 7 (`GPX_TYPES`).

### Task 3: Duplicate rule

**Files:**
- Modify: `pace/upload.py`
- Test: `tests/test_upload.py`

**Interfaces:**
- Produces:
  - `garmin_span(row: dict) -> tuple[datetime, float, str] | None`: start from `startTimeGMT` (`YYYY-MM-DD HH:MM:SS`, parsed as UTC), length `elapsedDuration` else `duration`, family `pace.sports.family(row["activityType"])`; None when start or length is missing.
  - `is_duplicate(info: FileInfo, rows: list[dict]) -> dict | None`: the first row whose overlap with the file is at least half of the shorter of the two, and whose family equals the file's or either side is `other`; None otherwise.
  - `list_window(info: FileInfo) -> tuple[str, str]`: `YYYY-MM-DD` from the day before the file's start to the day after its end (UTC dates).

- [ ] **Step 1: Failing tests** in `tests/test_upload.py`, a 3600 s `running` file starting 2026-12-01 07:00Z against rows built with `startTimeGMT`, `elapsedDuration`, `activityType`:
  `test_dup_exact` (same span, `running` -> the row);
  `test_dup_watch_started_late` (row 07:05, 3300 s -> the row);
  `test_dup_half_exactly` (row 07:30, 3600 s: overlap 1800 = half of 3600 -> the row);
  `test_dup_under_half` (row 07:30:01 -> None);
  `test_dup_touching` (row 08:00 -> None);
  `test_dup_other_family` (same span, `road_biking` -> None);
  `test_dup_garmin_other_matches` (same span, typeKey `other` -> the row);
  `test_dup_file_other_matches` (file `sport == "other"`, row `cycling` -> the row);
  `test_dup_duration_fallback` (row without `elapsedDuration`, `duration` 3600 -> the row);
  `test_dup_row_without_length_skipped` (-> None);
  `test_garmin_span_is_utc` (`"2026-12-01 07:00:00"` -> `datetime(2026, 12, 1, 7, 0, tzinfo=UTC)`);
  `test_list_window_crosses_midnight` (file 23:30Z for 3600 s -> `("2026-11-30", "2026-12-03")`).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_upload.py -q -k "dup or span or window"`; expected: fail.
- [ ] **Step 3: Implement** `garmin_span`, `is_duplicate`, `list_window`.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` and `.venv/bin/ruff check pace tests scripts`; expected: all pass, ruff clean.
- [ ] **Step 5: Commit** `feat(upload): duplicate rule by time overlap and sport family`.

### Task 4: The upload flow `upload_file`

**Files:**
- Modify: `pace/upload.py`
- Test: `tests/test_upload.py`

**Interfaces:**
- Consumes: `read_file`, `is_duplicate`, `list_window`, `garmin_span`; `safe_call` with callables (Task 1); `pace.writes.invalidate`; `cached_call` for `get_activity_types` (TTL 30 days).
- Produces: `async upload_file(path, *, name: str | None = None, type_key: str | None = None, dry_run: bool = False) -> dict` returning the spec's result (or dry-run payload) as a dict; raises `PaceError` only before the upload lands.

Flow (spec, Design, Steps 1 to 6):

1. `info = read_file(path)`.
2. Type: `type_key` from the argument, else `info.type_key`; a GPX with neither is `bad_args` asking for `--type`.
   When a type is set, look it up in the activity types (one read when the cache is cold); an unknown key is `bad_args` listing a few close keys (`difflib.get_close_matches`).
3. One live `get_activities_by_date(*list_window(info))`; `is_duplicate` -> result `action: "noop"`, `duplicate_by: "overlap"`.
4. Dry run stops here with `{"dry_run": true, "payload": {"file", "start", "elapsed_s", "sport", "would", "duplicate_of", "steps"}}` (steps with `{id}` placeholders; the elevation step marked `"conditional": true`).
5. Upload through a callable `_post_upload(api, path)` that calls `api.garth.post("connectapi", "/upload-service/upload", files=..., api=True)`, catches `GarthHTTPError` with status 409 and returns `(409, body)`, else `(status, body)`.
   409 -> `noop`, `duplicate_by: "garmin"`, `duplicate_of` from `failures[].internalId` or null.
   Id from `successes[].internalId`; else up to 3 live list reads 2, 4, 8 s apart for an overlapping row whose id was not in step 3's list; not found -> `id: null`, warning, skip 6 and 7.
   Invalidate `get_activities_by_date:`, `activities:`, `get_last_activity`.
6. Name and type: when there is a name (`name` or GPX `info.name`) or a type (`type_key`, or for GPX `info.type_key`; for FIT `info.type_key` only if Task 0 step 1 shows a MyWhoosh FIT landing as anything but `virtual_ride`), `connectapi(f"/activity-service/activity/{id}", method="PUT", json={...})` with `activityTypeDTO` `{typeId, typeKey, parentTypeId}`; a 404 retried 2, 4, 8 s later; failure -> warning.
7. GPX only: live `get_activity(id)` (404 retried 2, 4, 8 s); when `metadataDTO.elevationCorrected` is true, a callable `_toggle_elevation(api, id)` posts form `elevationCorrected=true` with `api.garth.post(..., api=True)` and does not parse the body; a second live read checks the flag is false; else a warning.
   FIT files skip this step unless Task 0 step 1 shows the correction on a FIT upload.
8. After 6 or 7: invalidate `get_activity:{id}` and `zones:get_activity:{id}`.

The sleeps go through one module-level `_sleep = asyncio.sleep` so tests patch it out.

- [ ] **Step 1: Failing tests** in `tests/test_upload.py`, with a fake `safe_call` (as `fake_api` in `tests/test_activity.py`) that records each call (method name or callable `__name__`) and answers from a script, and `pace.upload._sleep` patched to a no-op:
  `test_upload_duplicate_overlap` (calls == `["get_activities_by_date"]`; `action == "noop"`, `duplicate_by == "overlap"`, `duplicate_of` the row id);
  `test_upload_dry_run` (no `_post_upload`; `payload["would"] == "upload"`, step paths contain `{id}`, the elevation step has `conditional: True` for GPX only);
  `test_upload_fit_id_at_once` (calls end with `_post_upload`; no `connectapi`, no `get_activity`; `action == "create"`, `id` from `successes[0].internalId`);
  `test_upload_gpx_type_name_elevation` (`connectapi` PUT json has `activityName == "Morning Run"` and `activityTypeDTO.typeKey == "running"`; `get_activity` -> `elevationCorrected: True`; `_toggle_elevation` called once; second read `False`; `warnings == []`);
  `test_upload_gpx_already_device_elevation` (first read `False` -> no `_toggle_elevation`);
  `test_upload_409_with_id` and `test_upload_409_without_id` (`action == "noop"`, `duplicate_by == "garmin"`, `duplicate_of` the id / None);
  `test_upload_id_by_lookup` (response with only `uploadId`; the second lookup list holds a new overlapping row -> its id; two `_sleep` calls);
  `test_upload_id_not_found` (three empty lookups -> `id is None`, one warning, no PUT, no `get_activity`);
  `test_upload_put_404_then_ok` (PUT 404 then 200 -> no warning);
  `test_upload_put_rejected_is_warning` (PUT `rejected` -> `action == "create"`, `id` set, one warning);
  `test_upload_toggle_fails_is_warning` (same shape);
  `test_upload_gpx_without_type` (`bad_args`, no calls);
  `test_upload_unknown_type` (`bad_args`, calls == `["get_activity_types"]`);
  `test_upload_invalidates` (after an upload, `pace.writes.invalidate` called with `get_activities_by_date:`, `activities:`, `get_last_activity`, then `get_activity:{id}`, `zones:get_activity:{id}`; after a duplicate, not called).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_upload.py -q -k upload_`; expected: fail.
- [ ] **Step 3: Implement** `upload_file`, `_post_upload`, `_toggle_elevation` and the module-level `_sleep = asyncio.sleep`.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` and `.venv/bin/ruff check pace tests scripts`; expected: all pass, ruff clean.
- [ ] **Step 5: Commit** `feat(upload): upload one file, set its type and device elevation`.

Depends on Task 0 steps 1 to 6 (response shapes, 404 window, toggle semantics, types shape); adjust the parsing to what they show and note any change in the spec.

### Task 5: Command, contract, docs and coach

**Files:**
- Modify: `pace/commands/activity.py`, `pace/commands/schema.py`, `docs/CONTRACT.md`, `README.md`, `docs/PLUGINS.md`, `pace/skills/pace/SKILL.md`, `pace/skills/pace/reference.md`
- Test: `tests/test_activity.py`, `tests/test_schema.py`, `tests/test_skill.py`

- [ ] **Step 1: Failing tests**:
  `tests/test_activity.py::test_upload_cli_dry_run` (`upload_file` patched; `pace activity upload ride.fit --name X --type virtual_ride --dry-run` -> one envelope, `ok`, and the patch got `name="X"`, `type_key="virtual_ride"`, `dry_run=True`);
  `tests/test_activity.py::test_upload_cli_missing_file` (exit 2, `error.code == "bad_args"`);
  `tests/test_schema.py::test_activity_upload_entry` (`write is True`, `args == ["FILE"]`, flags `["--name", "--type", "--dry-run"]`; `WRITES["result"]` names `activity` and `noop`).
  `tests/test_skill.py::test_writes_section_complete` then fails until SKILL.md names the command.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_activity.py tests/test_schema.py tests/test_skill.py -q`; expected: the new tests fail.
- [ ] **Step 3: Command** `activity upload` in `pace/commands/activity.py`: `run("activity upload", {...}, work)` with `work` calling `upload_file`; the group help names upload.
- [ ] **Step 4: Schema** (`pace/commands/schema.py`): the command entry; `WRITES.dry_run` names the exception; `WRITES.result` adds resource `activity`, action `noop` and the upload fields (`start`, `elapsed_s`, `sport`, `duplicate_of`, `duplicate_by`, `warnings`); `WRITES.idempotency` says a re-run of `activity upload` is safe.
- [ ] **Step 5: CONTRACT** (`docs/CONTRACT.md`): sixteen write commands; the third dry-run exception; the result section for `activity upload`; the activity-edits sentence allows name, type and elevation source of an activity pace just uploaded.
- [ ] **Step 6: Coach**: SKILL.md Writes list gains `pace activity upload` (dry-run first, the athlete's yes; several files = one call each, one yes for the list shown); a short paragraph on missed or unconfirmed planned rides done on MyWhoosh or the phone: ask for the file (mywhoosh.com, Profile, Activities; Strava, Export Original).
  `reference.md` command map gains the command.
- [ ] **Step 7: README** command list; `docs/PLUGINS.md` names `pace.upload.upload_file` as callable by plugins.
- [ ] **Step 8: Run** `.venv/bin/python -m pytest -q` and `.venv/bin/ruff check pace tests scripts`; expected: all pass, ruff clean.
- [ ] **Step 9: Commit** `feat(activity): pace activity upload`.

### Task 6: Live run (controller, with the user)

- [ ] **Step 1:** `pace activity upload <MyWhoosh FIT> --dry-run` on a ride not yet on Garmin (or Task 0 step 1's ride, which must come back `would: skip`); then the real upload on the user's yes; then the same command again -> `noop`.
- [ ] **Step 2:** One GPX with `--type running`: type, name and elevation right on Garmin; `pace activity show` and `pace plan status` see it.
- [ ] **Step 3:** Record results here and tick the spec's Task 0 items; open a PR to `gIsaak/pace` `master` when the user asks.

### Task 6 results (controller, 2026-12-14)

- Step 1, with the user's yes, on a FIT not yet on Garmin (`2026-04-19_Ride_18175777781.fit`, a Forerunner 55 ride held back from the backfill): the dry run said `would: upload`; the upload returned `action: "create"`, `id: 25397345801`, no warnings, and dropped the cached activity lists; Garmin shows "Vittorio Veneto Cycling", `cycling`, 72.5 km, 1236 m.
  Running it again returned `action: "noop"`, `duplicate_by: "overlap"`, `duplicate_of: 25397345801`.
  Dry runs on the 2026-12-13 MyWhoosh FIT and a backfill GPX both said `would: skip` with the right Garmin ids.
- Step 2 (GPX name, type and elevation) not run: no GPX that is not on Garmin yet; the GPX steps are covered by tests only.
- Echo (spec Task 0, step 8), on the user's request: the 2026-12-13 MyWhoosh ride was deleted from Garmin Connect (25391613203), its FIT (downloaded from mywhoosh.com) uploaded with `pace activity upload` (25397405655, `virtual_ride`, MyWhoosh, elevation correction off, no warnings), and RPE 6 / feel normal set again with `pace activity effort`.
  The user saw no second copy on Strava.
  The athlete folder's references to the old id (diary entry 4, the cycling zones record's ride list) were moved to the new id.

