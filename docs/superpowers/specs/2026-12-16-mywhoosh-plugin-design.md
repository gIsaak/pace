# MyWhoosh plugin: design

Date: 2026-12-16.
Status: in progress. The plan-state decision below is settled; activity sync, profile and login are still being designed (Open).

## Intent

Athletes who ride indoors on MyWhoosh should get the same coaching loop as outdoor riders: the coach plans the ride, puts it where it will be ridden, and sees the result afterwards.

The athlete tells the coach whether a ride can be done outside.
An outdoor ride is pushed to Garmin, as today, and reaches the bike computer.
An indoor ride is pushed to MyWhoosh.
Either way the finished ride is recorded in Garmin Connect: the outdoor one by the bike computer's own sync, the indoor one by this plugin's activity sync (`pace.upload.upload_file`).

The athlete usually decides indoor or outdoor when the plan is made, but plans change at short notice: an outdoor ride already on the bike computer can become an indoor ride because it rains.
So a pushed session must be movable from one destination to the other, and the plan must always say where a session is.

The plugin builds on the plugin plumbing (`docs/superpowers/specs/2026-12-15-plugin-plumbing-design.md`, PR #7).

## Decisions taken (2026-12-16)

- **One session, one destination.** A session is on Garmin, on MyWhoosh, or on neither; never on both.
- **The plan records MyWhoosh pushes (approach C below).** Core keeps a generic record of which plugin a session was pushed to, and its checks treat "on a plugin" like "on Garmin".
  The plugin does the MyWhoosh calls itself, with its own `push` and `unpush` commands.
  The Garmin push path and the session's `garmin` field are unchanged.
- **The plugin syncs every MyWhoosh ride to Garmin Connect.** No other route (Strava, manual upload) is assumed.
  Rides already on Garmin are left alone: `upload_file`'s duplicate check reports them as `noop`; nothing on Garmin is replaced or deleted.
- **Sync asks each time, one yes per check-in.** At the start of a check-in the coach runs the sync dry-run, lists the new rides, and uploads them all on one yes.
  No standing permission: sync follows the same "yes before every write" rule as everything else.
- **The check-in keeps the MyWhoosh profile in line with pace.** MyWhoosh workouts set power as a fraction of the profile's FTP, so a wrong FTP makes every indoor workout the wrong wattage.
  The coach compares MyWhoosh's FTP with pace's cycling FTP (CP of the current LT2 record) and MyWhoosh's weight with the latest Garmin weigh-in; when either is off, the update goes into the same check-in dry run and the same yes.

## Why the plan must record it

Only finished rides are safe without it: once ridden, the activity reaches Garmin Connect either way and `plan status` matches it to the session by date and sport family (`virtual_ride` is cycling).
The gap is between push and ride, which is when plans change.
If only the plugin knew about a MyWhoosh push, the session would read `planned` in `plan show`, and the coach would:

- offer to push it again, and a yes would put it on Garmin too, so it would be on the bike computer and on MyWhoosh;
- not notice when the session moves or changes, so MyWhoosh would keep the old workout on the old day;
- let `plan remove` delete the session and leave the workout and calendar entry on MyWhoosh, using up the free account's limited custom-workout slots;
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
The rain case is two writes (`pace plan unpush ID`, then `pace mywhoosh push ID`), shown together as dry-runs and confirmed with one yes.
Cost: about a dozen lines of checks plus three small functions and their tests in core; no migration; the Garmin push is untouched.

C was chosen because it is the smaller and safer core change, while the plan state still gets one general shape.

### When a second push destination arrives

Under C a second pushing plugin needs no core change: the record names the plugin, core's checks only ask "on Garmin or on any plugin?", and their hints name `pace <plugin> unpush ID`.
What C repeats per plugin is the push sequence (take the lock, refuse past sessions and sessions on another destination, dry-run, delete the old workout on a re-push, upload, schedule, save state after each step, handle several ids), and the coach learns one push and unpush command per destination.

So the second pushing plugin is the trigger to move to B:

1. Pull the shared steps out of `pace/planpush.py` into a destination interface; Garmin becomes its first implementation.
2. Make each plugin's push code a thin implementation of it, registered through `Plugin(...)`, and add `plan push ID --to <dest>`.
3. Merge `garmin` and `remote` into one `pushed: {to, ids}` field, with a one-time `plan.json` migration (the only data change).
4. Retire the plugins' own `push` and `unpush` commands.

Step 1 is real design work, best done then, with two working destinations to design from instead of one.

## Design: plan state (settled)

### Session record

- New session field `remote`: `null`, or `{"plugin": "<name>", "ids": {...}}`. The ids are whatever the plugin needs to delete its objects (for MyWhoosh: the custom-workout id and the calendar task id).
- `remote` and `garmin` are never both set.
- A remote push reuses `pushed_as` (the date and workout as pushed) and `status: "pushed"`, exactly as a Garmin push does.
- Sessions written before this change have no `remote` key and read as `null`. No migration.
- `plan show` and `plan status` add `pushed_to`: `"garmin"`, the plugin name, or `null`, so the coach sees where a session is at a glance.

### Core checks that now cover plugin pushes

Each refusal names the command that fixes it: `pace plan unpush ID` for Garmin, `pace <plugin> unpush ID` for a plugin.

- `plan.is_stale`: a session on a plugin is stale when its date or workout differs from `pushed_as`, as for Garmin.
- Status changes (`plan set --status`): same rule as a Garmin push; only skipped or done, and only once the date is past.
- `plan remove`: refuses a session on a plugin.
- `plan new`: refuses while a session is on a plugin with a date today or later (the horizon check covers `pushed_as.date` too).
- `plan push`: refuses a session on a plugin.
- `plan unpush`: refuses a session on a plugin.

### Core functions for plugins (`pace.plan`)

- `check_pushable(sid, plugin)`: the shared refusals before any remote call: session missing, past, skipped or done, sport not pushable, no workout, or on another destination (Garmin or another plugin). A session already on this plugin is allowed (re-push).
- `mark_pushed(sid, plugin, ids, ...)`: records `remote` and `pushed_as`; sets `status: "pushed"` only once both the workout and its calendar entry exist, as the Garmin push does.
- `clear_pushed(sid, plugin)`: clears `remote` and `pushed_as` and resets the status to `planned`.

A plugin holds core's push lock (`planpush.push_lock()`) for its whole push or unpush, so a core push and a plugin push never interleave.
It saves state after each remote step, so a failure halfway leaves the plan accurate.

### Plugin commands

`pace mywhoosh push ID...` and `pace mywhoosh unpush ID...`: writes with `--dry-run`, same result shape as `plan push` (per-session results, `action`, ids).
The plugin converts the workout to MyWhoosh's format (power as a fraction of FTP, ASCII names, repeats expanded) and schedules it on the MyWhoosh calendar.

### Coach (SKILL.md)

- Ask indoor or outdoor when a ride is planned; push an outdoor ride with `pace plan push`, an indoor one with `pace mywhoosh push`.
- A stale session is re-pushed to where it already is.
- Moving a ride: unpush from where it is, push to the other destination; show both dry-runs and ask one yes.

## Design: activity sync (settled)

`pace mywhoosh sync`: a write with `--dry-run`.

- The dry run lists the new rides (date, title, duration) and, for each, whether it is already on Garmin.
- Without `--dry-run` it downloads each ride's FIT file, uploads it with `pace.upload.upload_file`, and reports per ride `uploaded`, `noop` (duplicate, with what it duplicates) or `failed` (with the reason). One ride failing does not stop the others.
- **Which rides:** everything since the last sync. The plugin records which MyWhoosh files (`activityFileId`) it has handled, uploaded or duplicate, in its data directory. With no record yet, the first sync goes back 30 days, because the activity list has no date filter and pages about 10 rides at a time. `--since DATE` overrides the window.
- **Files:** FIT files are downloaded to a temporary directory, uploaded and discarded; no ride data stays on disk. The handled-rides record is the only state, and it is git-ignored.
- **Upload as is**, with no FIT repair: MyWhoosh rides already on Garmin show power, heart rate and cadence. The first live sync confirms it for a file downloaded from MyWhoosh's cloud.
- **Plan link:** an uploaded ride matches its session through `plan status` by date and sport family, like any ride.

## Design: profile (settled)

`pace mywhoosh profile`: a read; MyWhoosh's FTP and weight next to pace's cycling FTP and latest Garmin weigh-in, with an `in_sync` flag for each.
`pace mywhoosh profile set [--ftp W] [--weight KG]`: a write with `--dry-run`; with no option it sets both from pace.
The write reads the whole player record, changes only FTP and weight, writes it back as one JSON string, and reads it again to confirm only those fields changed.

Calls made here, open to correction:

- FTP counts as off when it differs by 1 W or more (my call); weight when it differs by 0.1 kg or more (the athlete's call). Height and every other profile field are never written.
- Weight and FTP change only through `profile set`, which the coach runs on the athlete's yes or the athlete runs. Sync, push and every other command never write the profile.
- MyWhoosh workouts cannot carry watts: a step's power is only a fraction of the profile's FTP (`DisplayType: E_byWatts` changes the display, not the encoding). So a push divides the planned watts by **MyWhoosh's FTP as read at push time**, which makes the app show and hold exactly the planned watts whatever pace's FTP is. The FTP used is stored with the push (`remote.ids`).
- pace's power targets are watt ranges; MyWhoosh holds one target per step (ERG). A range becomes its midpoint.
- When MyWhoosh's FTP changes, future sessions already on MyWhoosh would ride at different watts than planned. The profile dry run lists them and the coach offers to re-push them, inside the same check-in yes.

### Coach check-in

At the start of a check-in, when the plugin is loaded: run `pace mywhoosh sync --dry-run` and `pace mywhoosh profile`, show the new rides and any profile drift (and the sessions it would re-push) together, ask one yes, then run the writes.

## Live findings (2026-12-16)

- **Trusted devices (MyWhoosh 6.3.0).** A login sends a `DeviceId`; MyWhoosh trusts each id on its own. An unknown id gets `Success: false`, `LoginType: 6`, "Device trust verification required.", and MyWhoosh emails the account owner to approve the device (shown as an "Android device", from `Platform: "Android"`). After approval, a login with the same id succeeds (`LoginType: 1`).
  So the plugin creates one random device id, keeps it in its secrets directory, and always sends it; a new id means a new approval email. A `LoginType: 6` refusal needs its own hint: approve the MyWhoosh email, then log in again.
- Others report `LoginType: 4`, "You are already logged in from another device", even with every app logged out (marcelorodrigo/mywhoosh-to-garmin#34). Not seen here.
- **Token lifetimes.** The access token is a JWT valid 15 days (`exp`, no `iat`); the refresh token is valid 60 days. Both carry the device id. No refresh endpoint is known.
- **The token works while the app is logged in**, and an API login with the plugin's own approved device id did not log the app out. The "one session per account" refusal reported elsewhere was not seen.
- **Activity list** (`POST .../v2/rider/profile/activities`, `page`, `sortDate: "DESC"`): envelope `{error, code, message, display, data}`; `data` has `results`, `currentPage`, `totalCount`, `totalPages`, so paging stops on `totalPages`. Item fields: `id`, `activityFileId`, `title`, `routeName`, `sportType` (`"cycling"`), `type`, `startDatetime` (UTC ISO with `Z`), `date`, `createdAt`, `rideDuration` (`"HH:MM:SS.mmm"`), `distance` (km), `elevation`, `heartrate` (avg), `watt`, `wattPerKg`, `totalWorkout`.
- **FIT download** (`download-activity-file` with `fileId` and `key`): `data` is the presigned S3 URL as a string; fetched without auth it is a plain FIT (`.FIT` at bytes 8 to 12, not gzipped). The session message carries `sport: cycling`, `sub_sport: virtual_activity`, avg power, avg heart rate, avg cadence and max power, so no summary repair is needed. `file_id` manufacturer is `mywhoosh`; there is no `device_info` message.
- **Custom workouts list** (`GET .../client/custom-workout-upload/0`): `data` has `workoutCount`, `workoutZipUrl`, `userId`, `sportsModeType`; the zip holds one JSON per workout with both `WorkoutSteps` and `WorkoutStepsArray`, plus `ScheduledDate`.
- **Credits** (`GET .../client/my-credits`): `CurrentCredits`, `IsSubscriptionExists`, `UnlockedWorkoutIds`, `UnlockedTrainingPlanIds`, `CancelRequested`. Credits are slots, not a lifetime budget: a free account has 10; each custom workout holds one (its id is listed in `UnlockedWorkoutIds`), and deleting the workout gives the credit back at once (verified live: 9 to 10 after a delete). Whether an in-place update (same `Id`) is free is not verified.
- **Delete** (`DELETE .../custom-workout-upload/0/{id}`): `{"status": true, "message": "Custom workout is being deleted."}`; the workout was gone from the list within 2 s. A completed calendar task that referenced it stayed in the calendar.
- **Calendar list** (`GET .../v1/task/date-range-task-list`): `data.taskList`; task fields as documented (`TaskId`, `TaskType`, `TaskTypeId`, `TaskName`, `TaskStartedTimeEpoc`, `TaskEndEpochTime`, `TaskState`, `TSS`, `SportMode`, ...).

## Open (still being designed)

- Login, token storage and expiry; one-session-per-account behaviour.
- Workout conversion details: FTP used for the % conversion, free-slot limits, ramps, cadence and text cues.
- A session on a plugin that is no longer installed: how the athlete clears it.
- Live verification of every endpoint, read-only first; any live write only with the athlete's explicit OK.

## Constraints carried over

- MIT code from derbauer97/mywhoosh-mcp may be ported with its attribution; GPL/AGPL repositories are endpoint references only.
- Non-goal: rewriting the FIT device id so Garmin computes Training Effect or Load. It misreports the device.
- From the plugin plumbing: plugin login is `human_only` with prompts on stderr; the token lives in `secrets_dir`; plugin errors carry their own hints; transport errors map to `network`; entries are never exportable; plugin data stays git-ignored.
