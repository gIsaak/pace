# Activity upload: design

Date: 2026-12-14.

## Intent

Some of the athlete's activities never reach Garmin Connect, so the coach cannot see them: rides recorded with the Strava phone app, and indoor rides from MyWhoosh, which syncs to Strava but not to Garmin.
pace reads Garmin only, and plan matching, load, zones and charts all expect Garmin activity rows.
Putting the missing activities into Garmin Connect makes every existing command see them with no change.

The need: recurring uploads of single files, such as each MyWhoosh ride, which the coach can drive.
The past activities missing from Garmin were already brought over by hand on 2026-12-14 (Findings, below), so this spec has no backfill.

## Research behind the choices (2026-12-14)

- The Strava API cannot feed pace: the Strava API Policy (effective 2026-06-01, section 5.3) forbids using Strava data in any AI application, including "ingestion into a context window"; the only allowed AI route is Strava's own MCP connector (section 3.5).
  It also caps caching at 7 days (6.2) and needs a paid Strava subscription.
- intervals.icu was considered as a MyWhoosh bridge and rejected for now: an extra account to keep.
- `python-garminconnect` 0.2.38 has `upload_activity(path)`: it checks the extension (FIT, GPX, TCX), raises `FileNotFoundError` for a missing path, posts to `/upload-service/upload` and returns the raw `requests.Response`, not JSON.
  Its `set_activity_name` and `set_activity_type` are two separate `PUT`s; pace sends one `PUT` through `connectapi` instead, as `activity effort` does.
- Echo back to Strava: Garmin reportedly stopped forwarding activities from non-Garmin sources to partners in 2021, and since late 2023 Strava blocks an upload whose first timestamp equals an existing activity's.
  Neither is official for this case; Task 0 checks it.
- Garmin computes Training Effect and Training Load only for activities from its own devices, so uploaded activities have none.
  pace's own load (km, elevation, hours, kJ), zones and charts use streams and summaries, which uploads have.

## Goals

1. `pace activity upload FILE` uploads one FIT or GPX file to Garmin Connect, skips it when Garmin already has the activity, and says which of the two happened.
2. The coach can upload a file the athlete hands over (a MyWhoosh ride), with the usual confirmation for writes.
3. Re-running is safe: what is already on Garmin is skipped, never duplicated.
4. An upload lands with the right type and the device's elevation, so it needs no fixing in the Garmin web app (Findings).
5. The upload is a Python function the CLI wraps, so a later plugin (MyWhoosh sync) can call it per file without a subprocess.

## Non-goals

- Any Strava API or Strava MCP use in pace.
- Fetching MyWhoosh files automatically (MyWhoosh login, intervals.icu); the athlete downloads the file. A later plugin may do this on top of goal 5.
- Garmin Training Effect or Training Load on uploads, including by rewriting the device in the file.
- Deleting activities, or editing activities other than the one this call uploaded.
- Uploading to Strava.
- A backfill from a Strava bulk export.
- Several files per call, a manifest, or gzipped files: several rides are several calls, and a `.gz` is unpacked by the caller.
- TCX files: none of the sources above produces them (builder check, 2026-12-14; my call).
- Overriding the duplicate check: when a watch recorded part of a ride and the phone all of it, the athlete deletes the fragment in Garmin Connect and re-runs (my call; no `--force`).

## Anti-goals

- A duplicate activity on Garmin, or one echoed back to Strava.
- An upload the athlete did not approve (coach sessions).
- An upload that landed but is reported as failed, losing its activity id.

## Design

### `pace activity upload`

```
pace activity upload FILE [--name TEXT] [--type KEY] [--dry-run]
```

- `FILE`: one path ending in `.fit` or `.gpx`, matched case-insensitively.
- `--name`: the activity name. Without it a GPX file gets its `trk/name` (Strava's title); a FIT file keeps the name Garmin gives.
- `--type`: a Garmin type key (`cycling`, `virtual_ride`, `indoor_cycling`, `running`, ...), looked up in `get_activity_types` (cached 30 days) for its `typeId` and `parentTypeId`; an unknown key is `bad_args` before any upload.

The work lives in `pace/upload.py` (`upload_file(path, name=None, type_key=None, dry_run=False)`); `pace activity upload` wraps it and prints the envelope.

#### Steps

1. **Local checks, no network.**
   The path must exist and be a readable file, else `bad_args` (checked before any Garmin call: the library's `FileNotFoundError` would otherwise surface as `auth_required` through `safe_call`).
   pace reads the start time, elapsed seconds, sport and, for GPX, name and `trk/type`:
   FIT: the `session` message (`start_time`, `total_elapsed_time`, `sport`, `sub_sport`) via `fitdecode`.
   GPX: first and last `trkpt` `time`, `trk/name`, `trk/type`.
   Times without a zone are taken as UTC (GPX 1.1 defines its times as UTC; FIT timestamps are UTC).
   The FIT checksum is checked but a bad one is not fatal (`CrcCheck.WARN`): Garmin decides whether to accept the file (my call, so a MyWhoosh file with a bad checksum still uploads).
   A file pace cannot read, or one shorter than 60 s, is `bad_args` with the reason.
2. **Type.**
   The type to set is `--type`; else, for GPX, `trk/type` mapped through a small table in `pace/upload.py` (filled from the GPX files of the backfill, Task 0); else none.
   A GPX file with no type is `bad_args` asking for `--type`: Garmin would type it `other` (Findings), which breaks the duplicate check and the coach's reads.
   A FIT file needs no type: Garmin kept the sport of every FIT in the backfill (Findings).
   If Task 0 shows a MyWhoosh FIT landing as anything but `virtual_ride`, FIT uploads also get step 5 with the type mapped from the file's `sport` and `sub_sport` (`virtual_activity` to `virtual_ride`) (my call).
3. **Duplicate check.**
   One live `get_activities_by_date` (never the cache) from the day before the file's start to the day after its end.
   For each Garmin activity: start `startTimeGMT` (a naive `YYYY-MM-DD HH:MM:SS` in GMT), length `elapsedDuration` (else `duration`), family `pace.sports.family(activityType.typeKey)`.
   The file is a duplicate when an activity overlaps its time span by at least half of the shorter of the two, and the families match or either side is `other`.
   Overlap rather than equal start times, so the same ride recorded on the watch and on the phone counts as one; `other` matches anything, so a file that did land but lost its type is not uploaded twice.
   A duplicate ends here with `action: "noop"`, no write.
4. **Upload** (`upload_activity`).
   The new activity id is read from the response (`detailedImportResult.successes[].internalId`, per Task 0).
   When the response carries only an upload id, pace looks for the activity instead: up to 3 live `get_activities_by_date` reads, 2, 4 and 8 s apart, for an activity overlapping the file (step 3's rule) whose id was not in step 3's list.
   Not found: `action: "create"`, `id: null` and a warning to check `pace activity list`; steps 5 and 6 are skipped.
   A 409 is a duplicate Garmin caught: `action: "noop"`, `duplicate_of` from the 409 body's `failures[].internalId` when present (Task 0), else null.
   pace keeps the 409 body: `safe_call` would report it as `rejected` with only the first 300 characters, so the upload goes through a small wrapper that returns the status and body.
   Any other refusal is the usual `rejected` envelope; nothing landed.
5. **Name and type.**
   With a name or type to set (`--name`, a GPX `trk/name`, `--type`, a mapped GPX type): one `PUT /activity-service/activity/{id}` through `connectapi` with `activityId`, `activityName` and `activityTypeDTO` (`typeId`, `typeKey`, `parentTypeId`) together, as `activity effort` sends its `PUT`.
   A 404 (Garmin still processing) is retried 2, 4 and 8 s later.
6. **Elevation, GPX only.**
   Garmin applies its elevation correction to GPX uploads and inflates the gain (Findings).
   pace reads the activity live (`get_activity`, never the cache; a 404 is retried 2, 4 and 8 s later) and, when `metadataDTO.elevationCorrected` is true, sends `POST /activity-service/activity/toggleElevationCorrection/{id}` with form body `elevationCorrected=true`.
   The call toggles, so sending it only on `true` keeps a re-run from switching the correction back on.
   Its response may be empty: pace sends it so that the body is not parsed as JSON (garth's `connectapi` calls `.json()`, and a `ValueError` would surface as `bad_args`).
   A second live read checks the flag is now false; else a warning.
   FIT files skip this step unless Task 0 shows Garmin corrects them too.

Once the activity id is known, nothing fails the command: a failure in step 5 or 6 is a warning on an `ok` envelope, so the id is never lost.
After an upload pace drops the cached activity lists (`get_activities_by_date:`, `activities:`, `get_last_activity`); after step 5 or 6 also `get_activity:{id}` and `zones:get_activity:{id}`.

#### Result

Upload: `{"action": "create", "resource": "activity", "id": <new id or null>, "echo": {"file", "name", "type"}, "start", "elapsed_s", "sport", "duplicate_of": null, "warnings": [...]}`.
Duplicate: the same with `action: "noop"`, `id: null`, `duplicate_of` the Garmin id (null when a 409 named none) and `duplicate_by` `overlap` (step 3) or `garmin` (409).
`start` is UTC ISO 8601 with `Z`; `sport` is pace's family (`running`, `cycling`, ...), and `echo.type` the Garmin type key set, or null.

#### `--dry-run`

It makes the reads steps 2 and 3 need and writes nothing: the activity types when `--type` or a mapped GPX type is used and the cache is cold, and one live activity list (one call to the library, which may page 20 rows at a time).
`data` is `{"dry_run": true, "payload": {"file", "start", "elapsed_s", "sport", "would": "upload" | "skip", "duplicate_of", "steps": [...]}}`, each step `{"step": "upload" | "update" | "elevation", "path", "json" | "form"}`; the update and elevation paths show `{id}` for the id the upload would return, as `plan push --dry-run` does.
The elevation step is listed as conditional: whether it runs depends on the uploaded activity's flag.

#### Calls

Dry-run: one list call, plus one types read when cold.
Upload: those, one upload, up to 3 list reads when the id must be looked up, one `PUT` (up to 4 tries), and for GPX up to 4 reads, one toggle and one read.
At most about 15 calls, under pace's rate limiter (10 per minute, 100 per hour, 500 per day), which waits rather than refuses; no budget, no `deferred`.

### Contract and docs

- `docs/CONTRACT.md`, Writes: sixteen commands with `activity upload`; the dry-run exception for its reads; `activity` among the write resources and `noop` among the actions, with the result above; line 176 ("The only activity edits are gear links and perceived effort") also allows the name, type and elevation source of an activity pace just uploaded.
- `pace/commands/schema.py`: the command entry (`write: true`, `args: ["FILE"]`, flags `--name`, `--type`, `--dry-run`); `WRITES.dry_run` names the exception; `WRITES.result` gets the `activity` resource and the `noop` action; `WRITES.idempotency` says a re-run of `activity upload` is safe, because of the duplicate check.
- `pace/skills/pace/SKILL.md` Writes list and `reference.md` command map get the command; `tests/test_skill.py` keeps them in step.
- `docs/PLUGINS.md` names `pace.upload.upload_file` as a function plugins may call.

### Coach

- `pace activity upload` joins the write commands that need the athlete's yes; the coach runs `--dry-run` first and shows what it would upload (or that Garmin already has it).
- When `plan status` shows a planned ride as missed or unconfirmed and the athlete says they rode on MyWhoosh (or recorded on the phone), the coach asks for the file path: MyWhoosh rides download from mywhoosh.com, Profile, Activities; Strava activities from the activity's menu, Export Original.
- Several files: one call each, each confirmed in one yes for the list the coach showed.

## Task 0: live checks before building

On the athlete's account:

1. Upload a MyWhoosh FIT downloaded from mywhoosh.com through the library: the status and body of `POST /upload-service/upload`; is the activity id in it at once, or only an upload id?
   Which Garmin type does the ride get? Are HR, power and cadence in `pace activity details`? Does Garmin correct its elevation? Does `fitdecode` with the CRC check on read the file?
2. Upload the same file again: the 409 body; does it carry the existing activity id?
3. Upload one GPX from the backfill set (after deleting its earlier import by hand) through the library, not the web Import page: does it land as `other` with `elevationCorrected: true`, as in the Findings?
4. A `PUT` with name and type straight after an upload: does it work at once, or 404 while Garmin processes?
5. The elevation toggle: status and body of the response; does it read `elevationCorrected` from the body or just flip; is the flag already true on the first read after upload?
6. `get_activity_types`: the shape, and that each entry has `typeId`, `typeKey` and `parentTypeId`.
7. The `trk/type` values in the backfill's GPX files, for the mapping table.
8. Echo: with the Strava "Activities" permission on in Garmin Connect, the uploaded MyWhoosh ride does not appear on Strava a second time.
   If it does, the build stops and the athlete decides (Decisions, 3).
   Done 2026-12-14: no echo (Findings, Echo).

### Findings from the manual backfill (2026-12-14)

The one-time backfill went through Garmin's web Import page, not the library's upload call, with the files staged by a scratch script; 86 of 397 Strava activities were missing (80 Strava-app runs as GPX, 3 MyWhoosh FIT, 1 Strava GPX ride, 2 Strava-app walks as FIT).

- Garmin ignored `trk/type` in Strava's GPX: all 81 GPX files came in as `other`, named "<town> Other"; FIT files kept their sport (`virtual_ride`, `walking`).
  So the upload must set the type of every GPX file; `PUT /activity-service/activity/{id}` with `activityName` and `activityTypeDTO` together worked (running: typeId 1, parent 17; cycling: typeId 2, parent 17).
- Garmin turned elevation corrections on (DEM) for the GPX uploads, which inflated their gain about 40% (one run 23 m on Strava, 454 m on Garmin, minimum -24 m).
  Setting `metadataDTO.elevationCorrected` by `PUT` flips the flag but does not recompute.
  The web app's switch ("change elevation source" to "your device") is `POST /activity-service/activity/toggleElevationCorrection/{id}` with form body `elevationCorrected=true` (the current state; the call toggles it), and it recomputes: the 81 uploads went from 23,943 m to 15,980 m (Strava 16,875 m, raw GPX 18,484 m).
  The upload should switch GPX uploads to the device's elevation after upload.
- Local time: the 3 MyWhoosh rides imported carry the athlete's own time zone, not that of the virtual world (checked 2026-12-14: "Al Ain Virtual Cycling", `startTimeLocal` = `startTimeGMT` + 1 h, `timeZoneId` 124, as most of the athlete's activities since November), so plan matching by local date sees them on the right day.

- Echo: a MyWhoosh ride uploaded through `pace activity upload`, with the Strava "Activities" permission on in Garmin Connect, did not reach Strava a second time (checked 2026-12-14 by the athlete).
  The ride (2026-12-13, already on Strava from MyWhoosh's own sync) was deleted from Garmin Connect (25391613203) and uploaded again with pace (25397405655, `virtual_ride`, device MyWhoosh); Strava kept one copy.
  This fits the research: Garmin does not forward activities from non-Garmin devices, and Strava blocks a second activity with the same start.
  Activities from Garmin devices were not checked.

## Decisions (2026-12-14)

1. Duplicate rule: overlap of at least half the shorter activity, same sport family (or either side `other`).
2. A GPX file with no type is refused (`bad_args`, asking for `--type`), not uploaded as `other`.
3. If Task 0 shows an uploaded MyWhoosh ride reaching Strava a second time, the build stops after Task 0 and the athlete picks a fix then, with the evidence in hand.
