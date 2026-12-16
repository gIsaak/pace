# MyWhoosh plugin: design

Date: 2026-12-16.
Builds on the plugin plumbing (`docs/superpowers/specs/2026-12-15-plugin-plumbing-design.md`, PR #7). This branch (`mywhoosh-plugin`) starts from `plugin-plumbing` and is rebased onto `master` once PR #7 merges.

## Intent

Athletes who ride indoors on MyWhoosh should get the same coaching loop as outdoor riders: the coach plans the ride, puts it where it will be ridden, and sees the result afterwards.

The athlete tells the coach whether a ride can be done outside.
An outdoor ride is pushed to Garmin, as today, and reaches the bike computer.
An indoor ride is pushed to MyWhoosh.
Either way the finished ride is recorded in Garmin Connect: the outdoor one by the bike computer's own sync, the indoor one by this plugin's activity sync.

The athlete usually decides indoor or outdoor when the plan is made, but plans change at short notice: an outdoor ride already on the bike computer can become an indoor ride because it rains.
So a pushed session must be movable from one destination to the other, and the plan must always say where a session is.

The plugin also keeps the MyWhoosh profile's FTP and weight in line with pace, because MyWhoosh sets workout power as a fraction of the profile's FTP.

MyWhoosh is a plugin, not core: it rests on an unofficial API that can change without notice, needs its own login, and is useless to athletes who do not ride on MyWhoosh.

## Decisions taken (2026-12-16)

- **One session, one destination.** A session is on Garmin, on MyWhoosh, or on neither; never on both.
- **The plan records MyWhoosh pushes (approach C below).** Core keeps a generic record of which plugin a session was pushed to, and its checks treat "on a plugin" like "on Garmin". The plugin does the MyWhoosh calls itself, with its own `push` and `unpush` commands. The Garmin push path and the session's `garmin` field are unchanged.
- **The plugin syncs every MyWhoosh ride to Garmin Connect.** No other route (Strava, manual upload) is assumed. Rides already on Garmin are left alone: the duplicate check reports them as `noop`; nothing on Garmin is replaced or deleted.
- **Sync asks each time, one yes per check-in.** No standing permission: sync follows the same "yes before every write" rule as everything else.
- **The check-in keeps the MyWhoosh profile in line with pace**: FTP against pace's cycling FTP, weight against the latest Garmin weigh-in; any update goes into the same check-in dry run and the same yes. Weight is off at 0.1 kg. Nothing changes the MyWhoosh weight except the coach (on a yes) or the athlete.
- **Login is token only, like Garmin.** The athlete runs `pace mywhoosh login`; only the token and the plugin's device id are stored; the password never touches disk. The token lasts 15 days; then the athlete logs in again.
- **Moving a ride between destinations previews as one step (option A).** A pushed, not yet ridden session can move from Garmin to MyWhoosh (rain) or back (the sun comes out); its date and workout stay, only `pushed_to` changes. The move is two writes (unpush where it is, push to the other destination), but the push's dry run does not refuse a session that sits on the other destination: it shows the full preview and marks the move with `moves_from`, so the coach shows one preview and asks one yes. Rejected: a `--move` option on `mywhoosh push` doing both steps in one command, because under approach C core cannot call the plugin, so it would only work in one direction.
- **Workouts are cleaned up after the ride**, so free-account slots never run out: the plugin deletes a session's MyWhoosh workout once it has been ridden or its day has passed, inside the check-in yes. Unpush and moves delete it too.

## Goals

1. `pace mywhoosh push` puts a plan session's cycling workout on MyWhoosh (custom workout plus calendar entry) at exactly the planned watts; `unpush` takes it off; the plan records both.
2. `pace plan show` and `plan status` say where each pushed session is (`pushed_to`), flag stale ones, and core refuses anything that would leave a MyWhoosh workout orphaned or put a session on both destinations.
3. `pace mywhoosh sync` uploads every new MyWhoosh ride to Garmin Connect, skips rides Garmin already has, and frees the workout slots of ridden sessions.
4. `pace mywhoosh profile show` shows MyWhoosh's FTP and weight next to pace's; `profile set` updates them safely.
5. `pace mywhoosh login` / `status` / `logout` handle the token and device trust, with clear hints when the athlete must act.
6. The coach runs one combined dry run at each check-in (new rides, profile drift, slot cleanup, re-pushes) and asks one yes.
7. Every MyWhoosh write goes through `--dry-run` and an explicit yes; every command prints one JSON envelope.

## Non-goals

- Sports other than cycling on MyWhoosh (the custom-workout API is cycling only).
- Rewriting the FIT device id so Garmin computes Training Effect or Load: it misreports the device.
- Using the refresh token: no refresh endpoint is known, and guessing endpoints on MyWhoosh's servers is out.
- Reading ride files from the MyWhoosh app's local folder: rides on another device (Apple TV, iPad) would be missed; the cloud download covers all.
- Background or unattended sync.
- The move to core push destinations (approach B); it is triggered by a second pushing plugin, not built now.
- MyWhoosh's built-in workout library, events and training plans.

## Anti-goals

- Anything reaching MyWhoosh or Garmin without a dry run and a yes.
- A session on Garmin and MyWhoosh at once, or a MyWhoosh workout the plan no longer knows about.
- Writing any profile field other than FTP and weight.
- Storing the MyWhoosh password, or printing a token, device id, presigned URL or the password in an envelope, log or error.
- Personal data (ids, dates, values from the athlete's account) in code, tests, docs or commits.

## Constraints

- Unofficial API: hosts, fields and behaviour can change; every response is checked for the fields the plugin relies on, and a mismatch is a clear error, not a crash.
- MyWhoosh writes are asynchronous and overlapping writes can be lost: the plugin serialises its writes and confirms each by reading back.
- Names and texts must be ASCII (the backend drops other characters); a workout's Description must be non-empty.
- Free account: 10 custom-workout slots.
- MIT code from derbauer97/mywhoosh-mcp (`Copyright (c) 2026 derbauer97`) may be ported with its licence notice kept in the ported file; the community API docs are MIT (`Copyright (c) 2025 MyWhoosh Community`). GPL/AGPL repositories (marcelorodrigo/mywhoosh-to-garmin, Cyclenerd/mywhoosh-export, jelleschreurs-fdev/mywhoosh-sync, JayQueue/myWhoosh2Garmin) are endpoint references only; no code is copied.
- From the plugin plumbing: the plugin declares itself with a `Plugin` object; `login` is `human_only` with prompts on stderr; the token lives in `secrets_dir("mywhoosh")`; the plugin gives its own hints for `auth_required`, `rejected` and `not_found`; transport errors map to `network`; schema entries are never exportable; writes use `pace.writes.run_call` and declare `--dry-run`.
- Every endpoint the plugin uses has been verified live (Live findings). Any further live write during the build needs the athlete's explicit OK each time.

## Why the plan must record it

Only finished rides are safe without it: once ridden, the activity reaches Garmin Connect either way and `plan status` matches it to the session by date and sport family (`virtual_ride` is cycling).
The gap is between push and ride, which is when plans change.
If only the plugin knew about a MyWhoosh push, the session would read `planned` in `plan show`, and the coach would:

- offer to push it again, and a yes would put it on Garmin too, so it would be on the bike computer and on MyWhoosh;
- not notice when the session moves or changes, so MyWhoosh would keep the old workout on the old day;
- let `plan remove` delete the session and leave the workout and calendar entry on MyWhoosh, holding one of the free account's slots;
- have nothing to move in the rain case.

## Approaches considered (where a MyWhoosh push is recorded)

**A. The plugin keeps its own map** of session to MyWhoosh workout. No core change.
Rejected: it leaves every gap listed above.

**B. Core push destinations: `pace plan push ID --to mywhoosh`.**
A plugin registers a push destination (upload, schedule, delete) through `Plugin(...)`; the session's `garmin` field becomes a general `pushed: {to, ids}`.
The coach uses the same verbs with one flag, and the rain case is one write.
Cost: rebuild the live-tested Garmin push path (`pace/planpush.py`) around that interface, rename the field everywhere it is used (`pace/plan.py`, `pace/matching.py`), migrate existing `plan.json` files, and grow the plugin contract with an interface designed from a single example.

**C. Core records the push, the plugin pushes (chosen).**
A session gets one generic field naming the plugin and its remote ids; core's checks cover it; the plugin owns its push and unpush commands.
The rain case is two writes (`pace plan unpush ID`, then `pace mywhoosh push ID`), shown together as dry runs and confirmed with one yes.
Cost: about a dozen lines of checks plus three small functions and their tests in core; no migration; the Garmin push is untouched.

C was chosen because it is the smaller and safer core change, while the plan state still gets one general shape.

### When a second push destination arrives

Under C a second pushing plugin needs no core change: the record names the plugin, core's checks only ask "on Garmin or on any plugin?", and their hints name `pace <plugin> unpush ID`.
What C repeats per plugin is the push sequence (take the lock, refuse past sessions and sessions on another destination, dry run, delete the old workout on a re-push, upload, schedule, save state after each step, handle several ids), and the coach learns one push and unpush command per destination.

So the second pushing plugin is the trigger to move to B:

1. Pull the shared steps out of `pace/planpush.py` into a destination interface; Garmin becomes its first implementation.
2. Make each plugin's push code a thin implementation of it, registered through `Plugin(...)`, and add `plan push ID --to <dest>`.
3. Merge `garmin` and `remote` into one `pushed: {to, ids}` field, with a one-time `plan.json` migration (the only data change).
4. Retire the plugins' own `push` and `unpush` commands.

Step 1 is real design work, best done then, with two working destinations to design from instead of one.

## Design

### Core: session record

- New session field `remote`: `null`, or `{"plugin": "<name>", "active": bool, "ids": {...}}`. `active` is true while the plugin holds anything on the remote side for this session (a workout using a slot); the plugin sets it false once cleanup has freed everything. The ids are whatever the plugin needs to find and delete its objects. For MyWhoosh: `workout_id` (int or null once cleaned up), `task_id` (string or null), `ftp` (the MyWhoosh FTP the watts were converted with).
- `remote` and `garmin` are never both set.
- A remote push reuses `pushed_as` (the date and workout as pushed) and `status: "pushed"`, exactly as a Garmin push does.
- Sessions written before this change have no `remote` key and read as `null`. New sessions get `remote: null`. No migration.
- `plan show` and `plan status` add `pushed_to` per session: `"garmin"`, the plugin name, or `null`.
- `remote` is not settable through `plan add` / `plan set` (like `garmin`).

### Core: checks that now cover plugin pushes

Each refusal names the command that fixes it: `pace plan unpush ID` for Garmin, `pace <plugin> unpush ID` for a plugin.

- `plan.is_stale`: a session on a plugin is stale when its date or workout differs from `pushed_as`, as for Garmin.
- Status changes (`plan set --status`): same rule as for a Garmin push; only skipped or done, and only once the date is past; a plugin session with `remote.active` false is not held by it.
- `plan remove`: refuses a session on a plugin, unless its `remote.active` is false.
- `plan new`: refuses while a session is on a plugin with a date (or `pushed_as.date`) today or later (`garmin_horizon` covers both destinations), and also while any plugin session, of any date, has `remote.active` true, with the hint `pace <plugin> sync` (its cleanup frees past sessions), plus the `--forget` alternative when the plugin is not loaded; archiving such a session would orphan its remote workout.
- `plan push`: refuses a session on a plugin; its dry run instead reports `moves_from: "<plugin>"` and the full preview (moves, below).
- `plan unpush`: refuses a session on a plugin, except with `--forget` (below).
- When the session's plugin is not loaded and not installed-but-failed, every refusal hint adds "or, only if the athlete decides <plugin> is gone for good: pace plan unpush ID --forget; its workouts and slots stay on that service".
- `plan remove` and the status rule accept a plugin session whose `remote.active` is false (cleanup already freed its remote objects, so past sessions can be removed); `active` true keeps them refused. `plan unpush` on a plugin session gives the plugin hint before the past-session rule.
- `pace.matching` only adds `pushed_to` to its rows: a MyWhoosh ride carries no Garmin workout id, so it matches by date and sport family.

**Plugin no longer installed.** `pace plan unpush ID --forget` clears `remote` and `pushed_as` locally and resets the status to `planned`, only for a session whose plugin is not loaded; it is a `write` command (as the schema marks `plan unpush`) with `--dry-run`, and its result warns that the remote objects were left in place. It is refused (`bad_args`, hint: fix the plugin, see `pace -v`, or uninstall it first) for a plugin that is installed but failed to load. The hint that offers it and the `--forget` help carry the rule; the coach runs it only on the athlete's explicit decision. (My call: without it, uninstalling the plugin would freeze those sessions.)

### Moves between destinations

A move is: unpush where the session is, then push to the other destination.

- Garmin to MyWhoosh: `pace plan unpush ID`, then `pace mywhoosh push ID`.
- MyWhoosh to Garmin: `pace mywhoosh unpush ID`, then `pace plan push ID`.

Preview: the coach runs the unpush dry run and the push dry run. The push dry run does not refuse a session on the other destination; its per-session result carries `moves_from` and everything a normal dry run shows (for MyWhoosh: converted workout, calendar entry, FTP, slots, and that the token is valid; for Garmin: the workout payload). So every check except the network itself has run before the yes.
Run: on the yes, unpush, then push. A real push still refuses a session on the other destination, so the order is enforced.
If the push fails after the unpush (in practice only a network or server error), the session is left `planned` with nothing pushed, the plan says so, and the coach tells the athlete and offers to retry.

### Core: functions for plugins (`pace.plan`)

- `check_pushable(data, sid, plugin, *, sports, today, dry_run)`: the shared refusals before any remote call: session missing, past, skipped or done, sport not pushable by this plugin, no workout, or on another destination (Garmin or another plugin). A session already on this plugin is allowed (re-push). On a dry run, a session on another destination is not refused: the function returns it with `moves_from` set to that destination. Returns the session (and `moves_from`) or raises `PaceError`.
- `mark_pushed(sid, plugin, ids, *, active, snapshot=None, status=None)`: records `remote` (`plugin`, `active`, `ids`); sets `pushed_as` when `snapshot` is given; sets `status` when given (`"pushed"` only once workout and calendar entry both exist, as the Garmin push does; `"planned"` when a re-push has removed the calendar entry); `None` leaves it unchanged (cleanup).
- `clear_pushed(sid, plugin)`: clears `remote` and `pushed_as` and resets the status to `planned`.

Each loads and saves `plan.json` the way `planpush._persist` does.
A plugin holds core's push lock (`planpush.push_lock()`) for its whole push, unpush or cleanup, so a core push and a plugin push never interleave.
It saves state after each remote step, so a failure halfway leaves the plan accurate.

### Plugin package and layout

- uv workspace member `plugins/pace-mywhoosh/` (package `pace_mywhoosh`), with its own `pyproject.toml` and the `pace.commands` entry point naming a `Plugin` object; this PR sets up the workspace in the root `pyproject.toml` (carried over from the plugin plumbing).
- Layout as `docs/PLUGINS.md` documents: `plugins/pace-mywhoosh/src/pace_mywhoosh/` (with `notes.md`), tests in `plugins/pace-mywhoosh/tests/`; the plugin `pyproject.toml` has a `version`; `uv.lock` is committed. A plain `uv sync` or `uv run` removes workspace members from the venv; always `uv sync --all-packages`.
- HTTP with `requests` (already a pace dependency); presigned S3 URLs are fetched with a separate session that sends no `Authorization` header, and are never logged.
- Files (all under `data_dir("mywhoosh")` = `.pace/plugins/mywhoosh/` in the athlete folder):
  - `secrets/session.json` (0600): access token, its expiry, WhooshId.
  - `secrets/device-id`: the plugin's random device id, created on first login and kept.
  - `synced.json`: the handled-rides record (below).
  - The plugin writes a `.gitignore` of `*` in its data directory, so nothing in it is ever committed.
- An athlete folder synced to several computers shares the device id and token, so they need no new approval. A new folder means one approval email.

### Login and status

- `pace mywhoosh login` (`human_only`): reads `MYWHOOSH_EMAIL` / `MYWHOOSH_PASSWORD` or prompts on stderr (password with `getpass`); sends `Platform: "Android"`, `Action: 1001`, a fresh `CorrelationId`, and the stored device id (created if missing).
  - `Success: true` → store the token, its `exp` and the WhooshId; result shows when the token expires.
  - `LoginType: 6` ("Device trust verification required") → `auth_required` with the hint: approve the MyWhoosh email for the new "Android device", then run `pace mywhoosh login` again.
  - "already logged in" (`LoginType: 4`) → `auth_required` with the hint: close the MyWhoosh app, wait a few minutes, log in again.
  - Other failures → `rejected` with MyWhoosh's message (never the password).
- Every login hint names the athlete folder when there is one: "Ask the user to run `cd <folder> && pace mywhoosh login` in their own terminal" (as core does for Garmin), so the token and device id land in the folder's `.pace`.
- `pace mywhoosh status` (read): logged in or not, token expiry, days left, and `renew_soon: true` when under 3 days remain. No network call by default.
- `pace mywhoosh logout` (`local_write`, `--dry-run`): deletes the stored token; keeps the device id (deleting it would mean a new approval). There is no server-side logout.
- Any call with a missing, expired or rejected (HTTP 401) token → `auth_required` with the hint to run `pace mywhoosh login`. No automatic re-login. A 401 on the login call itself is `rejected` (wrong credentials), never the "run login" hint.
- Other HTTP errors: 429 → `rate_limited`; 5xx → `network` (retryable); other 4xx → `rejected` with MyWhoosh's message.
- Errors never contain a token, a password, a device id or a presigned URL: the presigned download maps every failure to a fixed message naming the call and the exception type only, and shape errors never echo response values.
- The `userId` claim in the token is the WhooshId used in request bodies.

### Push and unpush

`pace mywhoosh push ID... [--dry-run] [--force]` and `pace mywhoosh unpush ID... [--dry-run]`: writes, same result shape as `plan push` / `plan unpush` (per-session results with `action` and ids, one envelope).

Push, per session, under the push lock:

1. `check_pushable`. A session already on MyWhoosh is skipped only when its status is `pushed` and none of these holds: it is stale; it is `active` and its stored `ftp` differs from MyWhoosh's current FTP (read in step 2); `--force` is given. (A cleaned-up session, `active: false`, is never re-pushed for an FTP change: it was ridden or its day has passed.) A **re-push** is a push of a session whose `remote.ids.workout_id` is not null; one whose workout was cleaned up needs a free slot like a new push.
2. Read MyWhoosh's FTP (player data). Convert the workout (below). A conversion refusal is a `bad_args` for that session.
3. Check slots (`my-credits`): if none is free and this is not a re-push, refuse with how many slots are in use and the hint to unpush or free sessions.
4. On a re-push with a calendar task: delete the task, then save `task_id: null`, `status: "planned"`, so a failure later never leaves a session that looks pushed without a calendar entry.
5. Choose the workout `Id`: the existing one on a re-push, else a new unique one (unix seconds, bumped until unused). **Save it before uploading** (`mark_pushed(ids={"workout_id": Id, "task_id": null, "ftp": ...}, active=True, snapshot=...)`), because MyWhoosh takes the client's `Id`: if the upload's answer is lost, a retry overwrites the same workout and an unpush deletes it, so nothing is orphaned.
6. Upload (an in-place overwrite on a re-push, verified free of credit cost); poll the workout list every 2 s, at most 23 times (about 45 s), until the workout is listed with exactly the uploaded steps (`WorkoutStepsArray` power values, `Name`, `Time`): an FTP-only re-push keeps name and time, so only the steps tell the new version from the old.
7. Create the calendar task on the session's date; its `TaskId` comes back in the response; `mark_pushed(..., status="pushed")`.

Unpush, per session: past sessions are refused (as `plan unpush`); delete the calendar task, then the workout, then poll the list until the workout is absent (deletes are asynchronous and can be lost); any refusal or not-found answer to the delete just leads to the poll, and absence is success (a workout whose upload never landed is simply absent); `clear_pushed`.

The dry run shows, per session, the converted MyWhoosh workout, the calendar entry, the FTP used, and the slot count.

#### Workout conversion (pace DSL → MyWhoosh custom workout)

Only `sport: "cycling"` sessions are pushable. Calls marked (call) are mine, open to correction.

- **Power**: a step's watts divided by MyWhoosh's FTP at push time gives the step's fraction (`Power`), so the app holds exactly the planned watts. A watt range becomes its midpoint (ERG holds one target).
- **Step types**: `interval`, `recovery`, `rest` with a power target → `E_Normal`. `warmup` with a power range → `E_WarmUp` ramp from low to high; `cooldown` with a power range → `E_CoolDown` ramp from high to low (call). A step with no target → `E_FreeRide`.
- **Cadence target**: `Rpm` = the range midpoint, on an `E_FreeRide` step (call).
- **HR target** (bpm range or zone `z1`..`z5`): MyWhoosh cannot target heart rate; the step becomes `E_FreeRide` with an on-screen message naming the HR target ("HR 140-150", "HR zone 2") (call).
- **Pace target** (the DSL allows one on any step): becomes `E_FreeRide` with a message naming the pace (call).
- **Duration**: seconds. A **distance** step converts to time at pace's nominal ride speed (`workout.RIDE_KMH`, as `estimate_duration_s` does), with a message giving the distance (call). An **open** step (lap button) cannot be represented: the push is refused for that session with a hint to give the step a duration.
- **Repeats**: expanded in order, nested repeats included; the steps of each repetition group share one `IntervalId`; step `Id`s are sequential from 1.
- **Notes**: a step's `note` becomes a `WorkoutMessage` at offset 0.
- **Text**: name from the session title, description from the workout description, else the session purpose, else the title; all transliterated to ASCII (accents stripped, dashes and quotes simplified); never empty.
- **Totals**: `Time` = sum of steps; `TSS`, `IF`, `KJ` computed from the step fractions (free ride counted at 0.7), so MyWhoosh shows sensible numbers.
- Workout JSON fields: as listed in API reference below (live-verified).

#### Calendar entry

`TaskType: "E_Simple_Workout"`, `TaskTypeId` = the workout id as a string, `SportMode: "E_Cycling"`, name and description as above, `TSS` from the conversion.
Start: the session date at 18:00 in the computer's local time zone, end = start + workout time (call: only the day matters; the session has no time).

### Activity sync and cleanup

`pace mywhoosh sync [--since DATE] [--dry-run]`: a write.

- **Which rides:** list activities newest first (`page` from 1, stop at `totalPages`, or once a page reaches rides older than the window). The window starts at the oldest ride recorded as `failed` in `synced.json`, else just after the newest ride recorded as `uploaded`, `noop` or `unsyncable`; with no record it is the last 30 days; `--since DATE` overrides it. Rides recorded as `uploaded`, `noop` or `unsyncable` are skipped; `failed` ones are tried again. `--since` is also a reset: rides recorded `unsyncable` whose start is inside its window are tried again with a fresh failure count, so the athlete can recover them.
- **Dry run:** per new ride: start, title, duration, distance, and whether Garmin already has it (duplicate check without uploading). Plus the cleanup list below.
- **Run:** for each ride, oldest first: request the download link, fetch it straight away (it expires in about a minute; on a 403 request a new link once), check `.FIT` at bytes 8 to 12 (gunzip first if it starts with `1f 8b`), write it to a temporary directory, `pace.upload.upload_file(path)`, delete the file. Per ride the result is `uploaded` (Garmin activity id), `noop` (what it duplicates), `failed` (a transient error: `network`, `auth_required`, `rate_limited`, `internal`, or an error that is not about the file) or `unsyncable` (a permanent one: `bad_args` or `rejected` raised by Garmin's upload step, e.g. a ride Garmin refuses or a FIT `read_file` will not take; also a ride that has failed on 3 syncs with an error about the ride itself: `internal`, `not_found`, `endpoint_unavailable` (Garmin returns it for a passing 403) or a `rejected` from the MyWhoosh link or fetch steps, such as a body that is not a FIT; and a `failed` ride the listing no longer shows once the pass has reached its start, so nothing pins the window forever). Errors that are not about the ride never count: `auth_required` stops the batch (the rides not reached stay untouched) and `network`/`rate_limited` stay `failed`. The result also carries a `warnings` list (Garmin upload warnings, a skipped cleanup, unusable list items). One failure does not stop the others. Every ride is recorded in `synced.json` (`activityFileId` → outcome, Garmin id, start, and the reason); a `failed` ride keeps the window open at its start, so the next sync tries it again even after newer rides have synced; an `unsyncable` one is reported once and skipped after.
- Upload as is: no FIT repair (verified live: the session already has power, heart rate and cadence and is marked a virtual ride).
- **Cleanup:** for each session on MyWhoosh whose workout still exists, delete the workout (not the calendar task) when its calendar task is `E_Completed` or its push horizon (`garmin_horizon`: the later of its date and its pushed date) is before today, local dates; poll until the workout is absent; then `mark_pushed` with `workout_id: null`, `active: false`, status unchanged. This frees the slot; the calendar keeps the record.

### Profile

- `pace mywhoosh profile show` (read; a subcommand because the plugin contract refuses group callbacks that run on their own): MyWhoosh FTP and weight, pace's cycling FTP (CP of the current LT2 record, as `zones push --sport cycling` sends to Garmin) and the latest Garmin weigh-in, each with `in_sync`. Also lists `repush`: future, `active` sessions on MyWhoosh (a ride already done today was cleaned up, so it is left out) whose stored `ftp` differs from the FTP MyWhoosh will have after this check-in (pace's FTP when `in_sync.ftp` is false, else MyWhoosh's current FTP). Their watts do not change; only the stored fractions must be recomputed.
- `pace mywhoosh profile set [--ftp W] [--weight KG] [--dry-run]` (write): with no option it sets whichever of the two is out of sync, from pace. It reads the whole player record (`Action: 1052`), changes only `PlayerDataStruct.PlayerPersonalStruct.FtpPlayer` and `PlayerDataStruct.PlayerProfileStruct.Weight`, writes it back whole as one JSON string (`PUT`, `Action: 1051`), reads it again and checks that exactly those fields changed to the requested values; anything else is reported as an error with the differing paths. The read and the PUT are adjacent (no other call between), and after the check it waits 2 s and reads once more: if FTP or weight no longer hold the written values, it fails with `internal` (MyWhoosh changed them back, likely the app is open). The coach runs it only with the MyWhoosh app closed.
- Out of sync: FTP differs by 1 W or more (call); weight by 0.1 kg or more (the athlete's call), compared on values rounded to 0.01 so float noise never decides. `--weight` must be within 30..250 kg.
- FTP guard: 50 to 600 W, as the MIT client.
- Only `profile set` writes the profile; sync, push and every other command never do.
- After an FTP change, the future MyWhoosh sessions in `repush` would ride at other watts than planned; `profile set` returns that list too, and the coach re-pushes them in the same yes. `mywhoosh push` re-pushes them without `--force` (step 1).

### Coach (SKILL.md and plugin notes)

The plugin ships coach notes (`Plugin(notes=...)`), read through `pace schema mywhoosh`; SKILL.md keeps only the generic plugin rules plus one line pointing to them, to stay within its line budget.

- When planning a ride, ask indoor or outdoor; push outdoor with `pace plan push`, indoor with `pace mywhoosh push`. `pushed_to` shows where a session is.
- A stale session is re-pushed to where it already is.
- Moving a ride (rain, or the sun comes out): run the unpush and push dry runs, show them as one move (`moves_from`), ask one yes, then unpush and push. If the push fails, say the session is now on neither and offer to retry.
- **Check-in**, when the plugin is loaded: `pace mywhoosh status` (warn when `renew_soon`), `pace mywhoosh sync --dry-run`, `pace mywhoosh profile show`; show new rides, cleanup, profile drift and the `repush` sessions together (their watts stay as planned; only MyWhoosh's stored fractions change); one yes; then run `profile set` first, then `sync`, then `pace mywhoosh push` on the `repush` ids (no `--force` needed).
- `auth_required` from MyWhoosh drops only MyWhoosh for the session and passes the hint to the athlete (the generic plugin rule).
- After a push or unpush, record it in the diary as for Garmin pushes.
- `pace plan unpush ID --forget` only on the athlete's explicit decision, after saying the MyWhoosh workout and calendar entry stay behind.

### Tests

- Core: `remote` field defaults, `pushed_to`, `is_stale`, every check above with a plugin session, the three functions, `unpush --forget`; existing Garmin push tests untouched and passing.
- Plugin: HTTP mocked at the `requests` level (no live calls in the suite); login outcomes (success, `LoginType` 6 and 4, wrong password, 401); conversion (each step type, ranges, repeats nested, HR and distance steps, open step refusal, ASCII, empty description); push and unpush sequences with partial failures and state after each step; slots full; sync window, paging, duplicates, download link expiry, non-FIT body, cleanup rules; profile read-modify-write with the diff check; dry runs send nothing.
- `pace schema mywhoosh` lists every command with the right `write` / `local_write` / `human_only` flags and the notes.
- The plumbing's `test_installed_plugins_load` is strengthened to load this plugin onto the real app.
- Synthetic FIT files only; no data from the athlete's account.

### Docs

- `docs/PLUGINS.md`: the `remote` record, the three core functions, and the plugin as the worked example.
- `plugins/pace-mywhoosh/README.md`: setup (login, device approval email), commands, limits (unofficial API, free slots, token lifetime), attribution.

## API reference (exact requests, live-verified 2026-12-16)

All bodies are JSON; `Authorization: Bearer <AccessToken>` on every call except login and presigned S3/CDN URLs (fetched with no auth header). `<uid>` is the token's `userId` claim; `<dev>` the plugin's device id; `<uuid>` a fresh uuid4 per request. Timeout 30 s.

| Call | Method and URL | Body / params | Answer used |
|---|---|---|---|
| Login | `POST https://services.mywhoosh.com/http-service/api/login` (no auth) | `{"Username": email, "Password": pw, "Platform": "Android", "Action": 1001, "CorrelationId": <uuid>, "DeviceId": <dev>, "Authorization": ""}` | `Success`, `LoginType`, `Message`, `AccessToken`, `WhooshId` |
| Profile read | `POST https://services.mywhoosh.com/http-service/v1/player/player-data` | `{"WhooshId": <uid>, "Action": 1052, "CorrelationId": <uuid>, "DeviceId": <dev>, "Authorization": ""}` | whole record (`PlayerDataStruct`, `PlayerGameData`) |
| Profile write | `PUT` same URL | same keys with `"Action": 1051` plus `"PlayerData": json.dumps(<whole record>)` | HTTP 200, empty body |
| Activity list | `POST https://service14.mywhoosh.com/v2/rider/profile/activities` | `{"page": n, "sortDate": "DESC"}` | `data.results`, `data.totalPages` |
| Download link | `POST https://service14.mywhoosh.com/v2/rider/profile/download-activity-file` | `{"fileId": <activityFileId>, "key": <uid>}` | `data` = presigned URL (string), valid about 60 s |
| Workout list | `GET https://coaching.mywhoosh.com/api/v2/client/custom-workout-upload/0` | none | `data.workoutZipUrl` (zip of one JSON per workout), `data.workoutCount`; HTTP 400 "No workouts found" = empty; the zip may 403/404 for a few seconds after a write |
| Workout create / overwrite | `POST https://coaching.mywhoosh.com/api/v2/client/custom-workout-upload` | `{"SportsModeType": 0, "WorkoutsData": [<workout>]}` | HTTP 201 `{"status": true, ...}`; `status: false` with "credit" in `message` = no free slot |
| Workout delete | `DELETE https://coaching.mywhoosh.com/api/v2/client/custom-workout-upload/0/<Id>` | none | `{"status": true, ...}` |
| Credits | `GET https://coaching.mywhoosh.com/api/v2/client/my-credits` | none | `data.CurrentCredits` |
| Task create | `POST https://service14.mywhoosh.com/v1/task/create` | `{"TaskId": "", "TaskType": "E_Simple_Workout", "TaskStartedTimeEpoc": <start>, "TaskTypeId": "<workout Id>", "CurDayId": "", "TaskState": "E_NotStarted", "DayNo": 0, "TaskEndEpochTime": <end>, "MapId": 0, "TaskName": name, "TaskDescription": desc, "TotalKilometers": 0, "TotalElevation": 0, "TSS": tss, "SportMode": "E_Cycling"}` (`Epoc` sic) | `data.TaskId` |
| Task list | `GET https://service14.mywhoosh.com/v1/task/date-range-task-list` | params `startDate`, `endDate` (epoch s) | `data.taskList` |
| Task delete | `DELETE https://service14.mywhoosh.com/v1/task/<TaskId>` | none | HTTP 200; 404 `TASK_NOT_FOUND_TASK_DELETION` = already gone |

**Custom workout JSON** (keys and constant values as uploaded and read back live):
`Id` (int, client-chosen, unique; same `Id` overwrites), `Name`, `Description` (ASCII, non-empty), `Mode: "E_Ride"`, `ERGMode: "E_ON"`, `IsRecovery: false`, `IsIntervals` (bool), `FTPMode: "E_NoFTP"`, `IsTT: false`, `IsTSS: false`, `IsIF: false`, `FTPMultiplier: 1`, `StressPoint: 0`, `Time` (s), `CustomTagDescription: ""`, `CategoryId: 1`, `SubcategoryId: 0`, `Type: "E_Custom"`, `DisplayType: "E_byWatts"`, `StepCount`, `IsFavorite: false`, `CompletedCount: 0`, `WorkoutStepsArray` (steps), `WorkoutSteps` (`{str(step Id): step}`), `WorkoutstepsTMap: []`, `WokoutAssociationId: 0` (sic), `AuthorName: "pace"`, `TSS`, `IF`, `KJ`, `IsVODAvailable: false`, `Environment: "E_Outside"`, `ScheduledDate: ""`.

**Step:** `{"IntervalId": int (0 = none), "StepType": "E_Normal" | "E_WarmUp" | "E_CoolDown" | "E_FreeRide", "Id": int (1-based), "WorkoutMessage": [{"Id": 1.., "Time": s offset in the step, "Message": ascii}], "Rpm": int (0 = none), "Power": fraction, "Pace": 0, "StartPower": fraction, "EndPower": fraction, "Time": int s, "IsManualGrade": false, "ManualGradeValue": 0, "ShowAveragePower": true, "FlatRoad": 0}`. `E_Normal` uses `Power` (ramps 0); ramps use `StartPower`/`EndPower` (`Power` 0); free ride uses none.

These shapes were taken from the MIT client derbauer97/mywhoosh-mcp (`Copyright (c) 2026 derbauer97`) and checked live; no other source is needed to build the plugin.

## Live findings (2026-12-16)

- **Trusted devices (MyWhoosh 6.3.0).** A login sends a `DeviceId`; MyWhoosh trusts each id on its own. An unknown id gets `Success: false`, `LoginType: 6`, "Device trust verification required.", and MyWhoosh emails the account owner to approve the device (shown as an "Android device", from `Platform: "Android"`). After approval, a login with the same id succeeds (`LoginType: 1`).
- Others report `LoginType: 4`, "You are already logged in from another device", even with every app logged out (marcelorodrigo/mywhoosh-to-garmin#34). Not seen here.
- **Token lifetimes.** The access token is a JWT valid 15 days (`exp`, no `iat`); the refresh token is valid 60 days. Both carry the device id. Claims: `deviceId`, `exp`, `iss`, `platform`, `roles`, `sub`, `userId`, `userStatus`.
- **The token works while the app is logged in**, and an API login with the plugin's own approved device id did not log the app out.
- **Activity list** (`POST https://service14.mywhoosh.com/v2/rider/profile/activities`, body `page`, `sortDate: "DESC"`): envelope `{error, code, message, display, data}`; `data` has `results`, `currentPage`, `totalCount`, `totalPages`. Item fields: `id`, `activityFileId`, `title`, `routeName`, `sportType` (`"cycling"`), `type`, `startDatetime` (UTC ISO with `Z`), `date`, `createdAt`, `rideDuration` (`"HH:MM:SS.mmm"`), `distance` (km), `elevation`, `heartrate` (avg), `watt`, `wattPerKg`, `totalWorkout`. A `limit` in the body did not change the page.
- **FIT download** (`POST .../v2/rider/profile/download-activity-file`, body `fileId`, `key` = WhooshId): `data` is the presigned S3 URL as a string; fetched without auth it is a plain FIT (`.FIT` at bytes 8 to 12, not gzipped). The session message carries `sport: cycling`, `sub_sport: virtual_activity`, avg power, avg heart rate, avg cadence and max power. `file_id` manufacturer is `mywhoosh`; there is no `device_info` message.
- **Profile read** (`POST https://services.mywhoosh.com/http-service/v1/player/player-data`, `Action: 1052`): top keys `PlayerDataStruct`, `PlayerGameData`; FTP and weight at the paths above.
- **Custom workouts list** (`GET https://coaching.mywhoosh.com/api/v2/client/custom-workout-upload/0`): `data` has `workoutCount`, `workoutZipUrl`, `userId`, `sportsModeType`; the zip holds one JSON per workout with both `WorkoutSteps` and `WorkoutStepsArray`, plus `ScheduledDate`.
- **Credits** (`GET .../client/my-credits`): `CurrentCredits`, `IsSubscriptionExists`, `UnlockedWorkoutIds`, `UnlockedTrainingPlanIds`, `CancelRequested`. Credits are slots: a free account has 10; each custom workout holds one (its id is in `UnlockedWorkoutIds`), and deleting it gives the credit back at once (9 to 10 after a delete).
- **Delete** (`DELETE .../custom-workout-upload/0/{id}`): `{"status": true, "message": "Custom workout is being deleted."}`; gone from the list within 2 s. A completed calendar task that referenced it stayed in the calendar.
- **Calendar list** (`GET https://service14.mywhoosh.com/v1/task/date-range-task-list?startDate=&endDate=`, epoch seconds): `data.taskList`; task fields `TaskId`, `TaskType`, `TaskTypeId`, `TaskName`, `TaskDescription`, `TaskStartedTimeEpoc`, `TaskEndEpochTime`, `TaskState` (`E_Completed` after the ride), `TSS`, `SportMode`, and others.

### Live writes verified (2026-12-16, with the athlete's OK)

- **Create workout** (`POST .../client/custom-workout-upload`, `{"SportsModeType": 0, "WorkoutsData": [w]}`): HTTP 201, `{"status": true, "message": "Custom workout is being uploaded."}`; visible in the list within 2 s; credits 10 to 9. Read back unchanged: ramps keep `StartPower`/`EndPower`, steady steps `Power`, free ride `Rpm`, messages kept; fractions times FTP give back the planned watts exactly.
- **Update in place** (same `Id`, new name): HTTP 201; visible within 2 s; one copy; **credits unchanged**. So a re-push can overwrite its workout instead of delete and create.
- **Calendar create** (`POST .../v1/task/create`): HTTP 200; **the response `data` carries the new `TaskId`** (and echoes the task), so no list-and-match is needed. The task lists on that day with `TaskState: "E_NotStarted"`.
- **Profile write** (`PUT player-data`, `Action: 1051`, whole record unchanged as one JSON string): HTTP 200, empty body; read back with all 123 leaf fields identical.
- **The athlete checked the test workout in the app**: watts, ramps, free ride and messages as planned.
- **Workout delete** of the test workout: credits back to 10, list empty.
- **Calendar delete** (`DELETE .../v1/task/{id}`): HTTP 200, `{"status": true, "data": {"id": "<TaskId>"}}`; gone from the list at once. Deleting a task that no longer exists (deleted again, or removed by the athlete in the app) gives HTTP 404 `TASK_NOT_FOUND_TASK_DELETION`, which the plugin treats as already gone.
- **Ride sync to Garmin**: four MyWhoosh FITs downloaded; `upload_file` flagged the three already on Garmin as duplicates and uploaded the fourth. On Garmin: type `virtual_ride`, manufacturer MYWHOOSH, name as given, average and max HR, average, max and normalized power, average and max cadence all present. No Training Effect or Load (expected: non-goal).

## Calls made (open to correction)

- `pace plan unpush ID --forget` for sessions whose plugin is gone.
- `moves_from` is reported only by dry runs; the real push keeps refusing, so a move always unpushes first.
- Warmup and cooldown power ranges become ramps; other ranges their midpoint.
- HR-target steps become free ride with an on-screen HR message; distance steps convert to time at the nominal ride speed; open steps refuse the push.
- Calendar entries at 18:00 local time.
- HR and pace targets become free ride with an on-screen message.
- `remote.active` lets `plan new` refuse while a plugin still holds a slot for any session, past ones included.
- FTP out of sync at 1 W.
- First sync window 30 days; a failed ride holds the window open until it syncs.
- Cleanup frees a workout when its calendar task is completed or its day has passed.
- `renew_soon` at under 3 days of token life.
- The coach's check-in order: profile, sync, re-pushes.

## Left to the builder

- Module layout inside `plugins/pace-mywhoosh/`, names of internal functions, how much of the MIT client to port.
- The exact shape of `synced.json` and of per-session results, within the rules above.
- Response validation details and error wording (hints required as stated).
- How the latest Garmin weigh-in is read (the weigh-in API pace already uses for `log weight`).
- TSS/IF computation details.
