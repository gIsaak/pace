"""`pace schema`: machine-readable manifest of every command."""

from typing import Any

import typer

from pace import __version__, exercises, fit, plugins
from pace import pagerequests as preq
from pace import cycling, cyclingzones
from pace import zones as zonesmod
from pace.commands.activity import ACTIVITY_GEAR_FIELDS, LIST_FIELDS, ZONE_TIME_HELP
from pace.commands.zones import ANALYZE_TESTS, DEFAULT_MAX_CALLS, DEFAULT_WEEKS, F3_RECENT_DAYS, TESTS
from pace.commands.zones import SPORTS as ZONE_SPORTS
from pace.commands.workout import WORKOUT_LIST_FIELDS
from pace.diary import (GEAR_DEFAULT, KINDS, PROFILE_KEYS, REF_PATTERN, SETTINGS_KEYS, UNIT_SYSTEMS,
                        WEIGHT_DAYS_DEFAULT, WEIGHT_DAYS_RANGE)
from pace.effort import FEEL_LEVELS
from pace.envelope import EXIT_CODES, HINTS, PaceError, Result, fail, run
from pace.factory import MAX_DAYS
from pace.plan import (
    INTENSITIES, MODIFIED_TOLERANCE, PHASES, SESSION_FIELDS, SETTABLE_STATUSES, STATUSES, WORKOUT_PREFIX,
)
from pace.ratelimit import CONCURRENCY, limiter
from pace.recipe import EXPORT_MAX_CALLS, EXPORT_MAX_SECONDS, RECIPE_VERSION, REFUSED_FLAGS
from pace.sports import PUSHABLE, SESSION_SPORTS, UNTRACKED
from pace.spec import GROUPS, REGISTRY, EndpointSpec
from pace.workout import DSL_REFERENCE

UNITS = {
    "distance": "m", "elevation": "m", "duration": "s", "speed": "m/s", "heart_rate": "bpm",
    "timestamps": "epoch ms GMT; fields ending in Local are ISO local time",
    "note": "Garmin returns SI regardless of the user's display preferences.",
    "sentinels": "Garmin encodes missing/off-wrist stress and body battery as -1/-2; "
                 "pace drops them from bucketed series",
}

#: What a caller can plan around before it starts a long fan-out.
LIMITS: dict[str, Any] = {
    "calls_per_minute": limiter.per_minute,
    "min_interval_s": int(limiter.min_interval) if float(limiter.min_interval).is_integer()
                      else limiter.min_interval,
    "concurrency": CONCURRENCY,
    "max_days": MAX_DAYS,
    # The per-minute cap, not the interval or the concurrency, is what a cold range costs.
    "cold_cache_seconds_per_day": round(60 / limiter.per_minute),
}

NOTES: list[str] = [
    "empty default_fields means all fields",
    "--from/--to swapped if inverted",
    "--help prints plain text (not JSON)",
    "auto buckets are scored against the whole requested range, not one day",
    "required_flags lists options that must be given; a command without the key has none",
    "keyed week: week-ranged (--weeks back, --weeks-ahead forward), no --from/--to; rows are whole ISO weeks",
]

SHAPE_FLAGS = ["--fields", "--bucket", "--raw", "--no-cache"]
RANGE_FLAGS = ["--from", "--to", "--days"]

#: The write safety contract, shared by every mutating command.
WRITES: dict[str, Any] = {
    "dry_run": "--dry-run on every write: no network, data.payload = exact Garmin body; exceptions: zones push --dry-run makes one live read of the watch zones, payload {before, after, body}; activity upload --dry-run makes the reads its steps need (activity types when cold, one live activity list), payload {file, start, elapsed_s, sport, would, duplicate_of, steps}; requests apply --dry-run makes its validation reads (activity, gear list, activity gear, the day's weigh-ins), returns each request with status planned and the dry-run payloads in did, and writes neither Garmin nor its log; workout push and plan push --dry-run of a strength workout may download Garmin's exercise catalog to check names; "
              "a plugin write's --dry-run sends nothing but may read (its own service, or Garmin through upload_file(dry_run=True)); its help names those reads",
    "result": {"action": "create | delete | update | link | unlink | noop (activity upload: Garmin already has it)",
               "resource": "workout | weight | hydration | bp | activity_gear | activity_effort | hr_zones | activity",
               "id": "Garmin-assigned id when the response carries one, else null",
               "echo": "the values you sent, for confirmation",
               "upload": "activity upload adds start (UTC, Z), elapsed_s, sport, duplicate_of (Garmin id of the existing activity, else null), "
                         "duplicate_by (overlap | garmin, on noop) and warnings[]; echo = {file, name, type}",
               "batch": "plan push/unpush return {results, done, failed}: results[] = {id, ok, action "
                        "(pushed | skipped | unpushed | noop | forgotten; null when refused), steps, error, garmin, "
                        "moves_from (a dry-run push of a session now on a plugin: that plugin, else null), session}, "
                        "results[].steps[] = {step: delete | upload | schedule, payload, id}; "
                        "ok: false only when every session failed and no step completed",
               "requests": "requests apply returns a list, one {id, version, op, status, code, reason, did} per request; "
                           "did lists the write results above (dry-run payloads with --dry-run)"},
    "invalidation": "successful writes drop the affected cache keys",
    "idempotency": "Writes are not idempotent: a retry after an ambiguous failure duplicates the "
                   "workout/weigh-in/hydration. Verify with the matching read (workout list, "
                   "log weight list, log bp list) before retrying. gear link/unlink and activity effort set a "
                   "state, so repeating them is harmless. A re-run of activity upload is safe: a file Garmin already has is a noop. "
                   "plan push skips unchanged pushed sessions (unless --force) and records every landed id. "
                   "requests apply skips a request its applied log ($PACE_HOME/requests-applied.jsonl) holds as applied, "
                   "and adds no weigh-in when the day already has a manual one within 100 g.",
    "confirm": "agents must show the planned external write (Garmin, or the service a plugin talks to) and get an explicit yes before calling; "
               "plugin commands with write: true or local_write: true included; "
               "local_write commands (diary, plan edits, zones, init) are outside this rule; the coaching skill decides when to ask about them. "
               "Exception: requests apply runs the requests the athlete pressed on the private dashboard page, which showed "
               "the planned write before the press, so the press is the yes.",
}

GLOBAL_FLAGS = {
    "--fields": "default | all | comma-separated dotted paths",
    "--bucket": "auto | none | 1m 5m 15m 1h 3h 1d (time series only; auto targets <=120 rows)",
    "--raw": "Garmin JSON verbatim inside the envelope",
    "--no-cache": "bypass the local cache for this call",
    "--verbose": "(root) log fetch/cache events to stderr",
    "--every": "date-keyed per-day commands: sample one day every N days (grid anchored on the calendar, plus the last day); not on the one-call range commands",
    "--from/--to/--days": "date-keyed commands; --from overrides --days; dates: YYYY-MM-DD | today | yesterday | -Nd",
    "--help": "plain-text usage, not JSON; exit 0",
    "required_flags": "not a flag: a command entry's `required_flags` lists the options that must be given",
}

STATIC_COMMANDS: list[dict[str, Any]] = [
    {"name": "activity list", "help": "Recent activities, or every activity in a date range.", "keyed": "date",
     "args": [], "flags": RANGE_FLAGS + ["--type", "--limit"] + SHAPE_FLAGS,
     "default_fields": list(LIST_FIELDS),
     "series": [], "ttl_s": 600},
    {"name": "activity show", "help": "One activity: summary metrics, plus rpe (1-10) and feel (label) when set.",
     "keyed": "id", "args": ["ACTIVITY_ID"], "flags": SHAPE_FLAGS, "default_fields": [], "series": [], "ttl_s": 86400},
    {"name": "activity gear", "help": "Gear linked to one activity.", "keyed": "id", "args": ["ACTIVITY_ID"],
     "flags": SHAPE_FLAGS, "default_fields": list(ACTIVITY_GEAR_FIELDS), "series": [], "ttl_s": 300},
    {"name": "activity effort", "help": "Set perceived exertion and/or feel on one activity; only the given field(s) are sent.",
     "keyed": "id", "args": ["ACTIVITY_ID"], "flags": ["--rpe", "--feel", "--dry-run"], "default_fields": [],
     "series": [], "ttl_s": 0, "write": True},
    {"name": "activity upload", "help": "Upload one FIT or GPX file (FILE) unless Garmin already has the activity (a live list overlapping it by half the shorter span, same sport family or either side other; Garmin's own 409 also counts): a duplicate returns action noop with duplicate_of. Then sets the name (--name, else a GPX track name), the type (--type, else a GPX track type) and, for GPX, switches the elevation source back to the device. A GPX file with no known type needs --type. Once Garmin has the id, later failures are data.warnings. --dry-run makes the reads (activity types when cold, one live activity list) and writes nothing.",
     "keyed": "none", "args": ["FILE"], "flags": ["--name", "--type", "--dry-run"], "default_fields": [], "series": [],
     "ttl_s": 0, "write": True},
    {"name": "activity splits", "help": "Laps / splits of one activity.", "keyed": "id", "args": ["ACTIVITY_ID"],
     "flags": SHAPE_FLAGS, "default_fields": [], "series": [], "ttl_s": 86400},
    {"name": "activity hr-zones", "help": ZONE_TIME_HELP.format(what="HR", n="five", unit="bpm"), "keyed": "id",
     "args": ["ACTIVITY_ID"], "flags": SHAPE_FLAGS, "default_fields": [], "series": [], "ttl_s": 86400},
    {"name": "activity power-zones", "help": ZONE_TIME_HELP.format(what="power", n="seven", unit="W"), "keyed": "id",
     "args": ["ACTIVITY_ID"], "flags": SHAPE_FLAGS, "default_fields": [], "series": [], "ttl_s": 86400},
    {"name": "activity details", "help": "Per-sample metrics as one bucketed table (cols: t, hr, speed_mps, dist_m, elev_m, cadence, power_w).",
     "keyed": "id", "args": ["ACTIVITY_ID"], "flags": ["--bucket", "--raw", "--no-cache"], "default_fields": [],
     "series": ["table"], "ttl_s": 86400},
    {"name": "activity weather", "help": "Weather during one activity.", "keyed": "id", "args": ["ACTIVITY_ID"],
     "flags": SHAPE_FLAGS, "default_fields": [], "series": [], "ttl_s": 86400},
    {"name": "activity last", "help": "Most recent activity.", "keyed": "none", "args": [], "flags": SHAPE_FLAGS,
     "default_fields": [], "series": [], "ttl_s": 600},
    {"name": "activity export", "help": "Download one activity file; data.files lists written paths.", "keyed": "id",
     "args": ["ACTIVITY_ID"], "flags": ["--format", "--out"], "default_fields": [], "series": [], "ttl_s": 0},
    {"name": "activity export-range", "help": "Download every activity in a range into --out-dir.", "keyed": "date",
     "args": [], "flags": ["--from", "--to", "--format", "--out-dir", "--type"], "required_flags": ["--from"],
     "default_fields": [], "series": [], "ttl_s": 0},
    {"name": "profile show", "help": "Name, profile and unit system.", "keyed": "none", "args": [], "flags": SHAPE_FLAGS,
     "default_fields": [], "series": [], "ttl_s": 604800},
    {"name": "training lactate-threshold", "help": "Garmin's running lactate threshold (auto-detected by the watch, or set by hand; an LT2-type marker): data = {date, hr, pace_s_per_km, pace, speed_mps, run_ftp_w, run_ftp_date, power_to_weight, weight_kg} (hr_cycling when Garmin has one), all null when Garmin holds none. With --from/--to/--days: one row per day a value was set, oldest first, {date, hr, pace_s_per_km, pace, speed_mps, run_ftp_w}; null where that series has no entry that day; the first row can be a value set before the range. Speed is converted from Garmin's 10 m/s units; a converted speed outside 1.5-7 m/s gives null pace fields and speed_suspect (the raw value). Garmin's estimate, not one of pace's zones records. --raw gives Garmin's answers.", "keyed": "date", "args": [],
     "flags": RANGE_FLAGS + ["--raw", "--no-cache"], "default_fields": [], "series": [], "ttl_s": 3600},
    {"name": "auth status", "help": "Whether tokens exist. data = {logged_in, token_store, oauth2_expires_at, folder (the athlete folder, or null),"
     " skills_current (null outside a folder), pace_home (the data directory in use),"
     " plugins (sorted names of the loaded extensions, [] when none; a missing or broken one shows its reason in"
     " the plugins block of `pace schema`)}."
     " If logged_in is false, the USER must run `pace auth login` in the athlete folder.", "keyed": "none",
     "args": [], "flags": [], "default_fields": [], "series": [], "ttl_s": 0},
    {"name": "auth logout", "help": "Delete cached tokens.", "keyed": "none", "args": [], "flags": [], "default_fields": [], "series": [], "ttl_s": 0},
    {"name": "cache stats", "help": "Cache entry count and size.", "keyed": "none", "args": [], "flags": [], "default_fields": [], "series": [], "ttl_s": 0},
    {"name": "cache clear", "help": "Delete all cached responses.", "keyed": "none", "args": [], "flags": [], "default_fields": [], "series": [], "ttl_s": 0},
    {"name": "cache path", "help": "Cache database path.", "keyed": "none", "args": [], "flags": [], "default_fields": [], "series": [], "ttl_s": 0},
    {"name": "config show", "help": "Effective configuration.", "keyed": "none", "args": [], "flags": [], "default_fields": [], "series": [], "ttl_s": 0},
    {"name": "config path", "help": "Config file path.", "keyed": "none", "args": [], "flags": [], "default_fields": [], "series": [], "ttl_s": 0},
    {"name": "workout list",
     "help": "Saved workouts. truncated is true when the result length equals --limit; raise --limit to see more.",
     "keyed": "none", "args": [],
     "flags": ["--limit"] + SHAPE_FLAGS, "default_fields": list(WORKOUT_LIST_FIELDS), "series": [], "ttl_s": 600},
    {"name": "workout show", "help": "One saved workout, full structure.", "keyed": "id", "args": ["WORKOUT_ID"],
     "flags": SHAPE_FLAGS, "default_fields": [], "series": [], "ttl_s": 86400},
    {"name": "workout calendar",
     "help": "Workouts scheduled on the Garmin calendar in a range (default: today to 14 days ahead); one call per month, at most 12.",
     "keyed": "date", "args": [], "flags": ["--from", "--to", "--past", "--ahead", "--no-cache"], "default_fields": [],
     "series": [], "ttl_s": 300},
    {"name": "workout exercises",
     "help": "Garmin's strength exercise catalog (for workout DSL `exercise`); cached until the next `pace auth login`.",
     "keyed": "none", "args": [], "flags": ["--search", "--category", "--limit", "--no-cache"],
     "default_fields": [], "series": [], "ttl_s": exercises.TTL_S},
    {"name": "workout push", "help": "Create a workout on Garmin Connect from the compact DSL (see `pace schema` -> workout_dsl).",
     "keyed": "none", "args": ["FILE"], "flags": ["--dry-run"], "default_fields": [], "series": [], "ttl_s": 0, "write": True},
    {"name": "workout schedule", "help": "Put a saved workout on the Garmin calendar (syncs to the watch).",
     "keyed": "id+date", "args": ["WORKOUT_ID", "DATE"], "flags": ["--dry-run"], "default_fields": [], "series": [],
     "ttl_s": 0, "write": True},
    {"name": "workout delete", "help": "Delete a saved workout (only workouts; activities are never deleted).",
     "keyed": "id", "args": ["WORKOUT_ID"], "flags": ["--dry-run"], "default_fields": [], "series": [], "ttl_s": 0,
     "write": True},
    {"name": "gear link", "help": "Link one gear item to one activity (other linked gear is kept).", "keyed": "id",
     "args": ["ACTIVITY_ID", "GEAR_UUID"], "flags": ["--dry-run"], "default_fields": [], "series": [], "ttl_s": 0,
     "write": True},
    {"name": "gear unlink", "help": "Unlink one gear item from one activity.", "keyed": "id",
     "args": ["ACTIVITY_ID", "GEAR_UUID"], "flags": ["--dry-run"], "default_fields": [], "series": [], "ttl_s": 0,
     "write": True},
    {"name": "requests apply", "help": "Apply the requests the athlete made on the dashboard page, each checked in code: "
     "shoe.set (link the shoe, then unlink the activity's other shoes), effort.set (RPE and/or feel), weight.add "
     "(not written when the day already has a manual weigh-in within 100 g). FILE is a JSON list of {id, version, at, "
     "op, params} (- reads stdin), applied in `at` order. data lists per request {id, version, op, status (applied | "
     "refused | failed; planned with --dry-run), code, reason, did}. The applied log ($PACE_HOME/requests-applied.jsonl) "
     "skips a request applied before and counts failures (the third, or any a week after the first, becomes refused). The run has a 30-call, 240 s "
     "budget, and a throttle or no answer from Garmin ends it: the remaining requests are failed, not attempted. "
     "--dry-run makes the validation reads and writes nothing, not even the log.",
     "keyed": "none", "args": ["FILE"], "flags": ["--dry-run"], "default_fields": [], "series": [], "ttl_s": 0,
     "write": True},
    {"name": "log weight add", "help": "Record a weigh-in (plus optional body composition).", "keyed": "none",
     "args": ["KG"], "flags": ["--date", "--fat", "--water", "--muscle", "--bone", "--bmi", "--dry-run"],
     "default_fields": [], "series": [], "ttl_s": 0, "write": True},
    {"name": "log weight list", "help": "Weigh-ins in a date range (one Garmin call).", "keyed": "date", "args": [],
     "flags": RANGE_FLAGS + SHAPE_FLAGS, "default_fields": ["dailyWeightSummaries", "totalAverage"], "series": [], "ttl_s": 600},
    {"name": "log weight delete", "help": "Delete one weigh-in.", "keyed": "id+date", "args": ["SAMPLE_PK"],
     "flags": ["--date", "--dry-run"], "required_flags": ["--date"], "default_fields": [], "series": [],
     "ttl_s": 0, "write": True},
    {"name": "log hydration", "help": "Add water intake for a day.", "keyed": "none", "args": ["ML"],
     "flags": ["--date", "--dry-run"], "default_fields": [], "series": [], "ttl_s": 0, "write": True},
    {"name": "log bp add", "help": "Record a blood pressure reading.", "keyed": "none", "args": ["SYS", "DIA", "PULSE"],
     "flags": ["--date", "--notes", "--dry-run"], "default_fields": [], "series": [], "ttl_s": 0, "write": True},
    {"name": "log bp delete", "help": "Delete one blood pressure reading.", "keyed": "id+date", "args": ["VERSION"],
     "flags": ["--date", "--dry-run"], "required_flags": ["--date"], "default_fields": [], "series": [],
     "ttl_s": 0, "write": True},
    {"name": "log bp list", "help": "Blood pressure readings in a date range (one Garmin call).", "keyed": "date",
     "args": [], "flags": RANGE_FLAGS + SHAPE_FLAGS, "default_fields": ["measurementSummaries"], "series": [], "ttl_s": 600},
    {"name": "diary show", "help": 'Profile, active constraints/injuries, due entries and recent entries (newest first); truncated when --limit cuts entries.', "keyed": "none", "args": [], "flags": ["--since", "--kind", "--ref", "--limit"],
     "default_fields": [], "series": [], "ttl_s": 0},
    {"name": "diary set", "help": 'Set a profile field (see the diary block for keys).', "keyed": "none", "args": ["KEY", "VALUE"], "flags": [],
     "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "diary unset", "help": 'Remove a profile field.', "keyed": "none", "args": ["KEY"], "flags": [],
     "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "diary add", "help": 'Append an entry. TEXT goes after `--` when it may start with `-`.', "keyed": "none", "args": ["TEXT..."], "flags": ["--kind", "--date", "--tag", "--ref", "--due"], "required_flags": ["--kind"],
     "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "diary remove", "help": 'Delete an entry; ids are never reused.', "keyed": "none", "args": ["ID"], "flags": [],
     "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "diary set-due", "help": "Set or clear an entry's due date. Give exactly one of --date or --clear.", "keyed": "none", "args": ["ID"], "flags": ["--date", "--clear"],
     "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "diary resolve", "help": 'Mark a constraint or injury resolved (--date, default today), or --reopen it. Not both.', "keyed": "none", "args": ["ID"], "flags": ["--date", "--reopen"],
     "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "wellness sleep-range", "help": "Nightly sleep (deep, light, REM, awake seconds), resting HR, average HR, HRV and sleep score for a date range, from one Garmin call per 28 days; fields are null when absent (HRV and score on the current watch). Rows: date, sleep_s, deep_s, light_s, rem_s, awake_s, rhr, avg_hr, hrv, hrv_7d, score.", "keyed": "date", "args": [], "flags": RANGE_FLAGS + ["--no-cache"], "default_fields": [], "series": [], "ttl_s": 3600},
    {"name": "load", "help": "Weekly and daily training load (km, elev_m, hours): actual, planned, projected and a rolling 7-day sum, from Garmin activities and the plan. --sport running|cycling|all (default running). For cycling and all, `actual` also has kj: the work of the rides with power (average power x timer time; done work only, no planned or projected value). --sport cycling adds per week power_bands_s {below_lt1, lt1_cp, above_cp} (seconds by power against the current cycling LT1 power and CP, counted from each ride's samples; null when no ride of the week has it), power_bands_missing (rides with power left out) and, at the top, power_thresholds {lt1_w, cp_w} (null without a current LT1 and LT2 power: then nothing is read). That costs one Garmin call per ride not yet cached (60 days), newest first, capped by --max-calls (default 20; 0 reads the cache only). --export PATH writes dashboard rows (every sport, no power_bands_s; --sport is bad_args) and returns data = {path, rows}; --rows returns those rows as data (not with --export or --sport). Default: 16 weeks back through the plan's last session (at most 26 weeks ahead).", "keyed": "week", "args": [], "flags": ["--weeks", "--weeks-ahead", "--sport", "--export", "--rows", "--max-calls", "--no-cache"], "default_fields": [], "series": [], "ttl_s": 600},
    {"name": "chart", "help": "Render a PNG chart (1200 x 675 px) and return data = {path, kind, range, summary}. KIND: volume (weekly bars and rolling 7-day line; week-ranged like `load`: --weeks, --weeks-ahead; --metric km|elev|hours, --sport running|cycling|all), plan (sessions by status and unplanned activities; day-ranged: --from, --to, --past, --ahead; default 14 days back, 14 ahead), recovery (resting HR, its 7-day mean, HRV when recorded; day-ranged, default 90 back through today), sleep (stacked sleep stages per night, score when recorded; day-ranged, default 90 back through today), weight (weigh-ins and their 7-day mean; day-ranged, default 90 back through today), intensity (HR-zone time against planned intensity per ISO week; day-ranged, default 56 back and 14 ahead snapped to whole ISO weeks, --sport running|cycling|all; for cycling with a current LT1 power and CP the actual bars are the three-zone power time, summary.measure `power`, at the cost `load --sport cycling` has, else HR zones, measure `hr`), power (best mean power per duration from the rides' Garmin power curves, with the critical-power model of the current cycling LT2 record and the stored efforts; day-ranged, default 112 back through today; one list read) or activity ID (pace, or power for a ride with a power meter, or speed; heart rate and elevation over distance, and a cadence panel on such a ride; positional activity ID, no range flags). Health kinds stop at today even when --to is later. A flag the kind does not use is bad_args. Default path $PACE_HOME/charts/<name>.png; --out must end in .png.", "keyed": "none", "args": ["KIND", "[ID]"], "flags": ["--weeks", "--weeks-ahead", "--from", "--to", "--past", "--ahead", "--metric", "--sport", "--out", "--no-cache"], "default_fields": [], "series": [], "ttl_s": 600},
    {"name": "export", "help": "Run the dashboard recipe ($PACE_HOME/dashboard/recipe.json, else the built-in default recipe) in one process within a call and time budget (--max-calls, --max-seconds; cache hits are free), and write the bundle file (--out, default $PACE_HOME/dashboard/bundle.json, replaced atomically). data is a summary: path, recipe, bytes, calls, seconds and per dataset rows, calls, stale, reason, error {code, message}, day_errors, errors. A dataset that fails keeps the previous bundle's rows, marked stale; auth_required writes nothing. --check validates the recipe without network calls; --init writes the default recipe for editing (refused when the file exists, and with --check).", "keyed": "none", "args": [], "flags": ["--recipe", "--out", "--max-calls", "--max-seconds", "--check", "--init"], "default_fields": [], "series": [], "ttl_s": 0},
    {"name": "init", "help": "Create or refresh an athlete folder: DIR/.pace (this athlete's data and Garmin login), CLAUDE.md (kept when present) and the coach skills pace and dash in DIR/.claude/skills (replaced when they differ from the installed pace; other skills are left alone). Without DIR, refreshes the athlete folder the current directory is in. --adopt moves the default data (~/.pace) and login (~/.garminconnect) into the folder; a human step, never run by the coach. Rerun --adopt to finish one that stopped (its journal, adopting.json naming the folder, is in the folder's .pace and in ~/.pace); until then every command but init and schema whose data directory holds the journal is refused (bad_args), and --adopt into another folder too. data = {folder, created, skills: written|refreshed|unchanged, replaced_links (absolute paths of a symlinked .claude, .claude/skills or managed skill directory that init removed, never its target, to write real directories; [] when none), claude_md: written|kept, adopted (the names this run moved), left_behind, notes (sentences for the user, also printed to stderr: PACE_HOME or GARMINTOKENS winning over the folder, an unfinished adopt (into this folder or another), or default data the folder does not use; [] when none and with --adopt)}.", "keyed": "none", "args": ["[DIR]"], "flags": ["--adopt"], "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "plan new", "help": "Start a new plan; the current one is archived to $PACE_HOME/plans/.", "keyed": "none", "args": [], "flags": ["--name", "--goal", "--event-date"], "required_flags": ["--name"], "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "plan show", "help": "Plan meta, all blocks and the sessions in the range (default: 7 days back, 28 ahead).", "keyed": "none", "args": [], "flags": ["--from", "--to", "--past", "--ahead"], "default_fields": [], "series": [], "ttl_s": 0},
    {"name": "plan status", "help": "Planned vs done for a range (default: 7 days back, 7 ahead): sessions matched to Garmin activities (derived status done, modified, missed, unconfirmed, rest), unplanned activities, totals. Effort (RPE, feel) costs one Garmin call per activity, cached one day; --no-effort skips it. power_bands_s (a ride's seconds below LT1, LT1 to CP and at or above CP by power; null without a current cycling LT1 and LT2 power) costs one Garmin call per ride with power, cached 60 days; --no-bands skips it.", "keyed": "date", "args": [], "flags": ["--from", "--to", "--past", "--ahead", "--no-effort", "--no-bands", "--no-cache"], "default_fields": [], "series": [], "ttl_s": 600},
    {"name": "plan meta", "help": "Set a plan field (name, goal, event_date).", "keyed": "none", "args": ["KEY", "VALUE"], "flags": [], "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "plan block add", "help": "Add a block; ids are b1, b2, ...", "keyed": "none", "args": [], "flags": ["--name", "--phase", "--start", "--end", "--focus"], "required_flags": ["--name", "--phase", "--start", "--end"], "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "plan block set", "help": "Change a block; only the given fields change.", "keyed": "none", "args": ["ID"], "flags": ["--name", "--phase", "--start", "--end", "--focus"], "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "plan block remove", "help": "Delete a block no session uses.", "keyed": "none", "args": ["ID"], "flags": [], "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "plan add", "help": "Add sessions from a JSON file or - (one session or a list; all or nothing).", "keyed": "none", "args": ["FILE"], "flags": [], "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "plan set", "help": "Change a session; only the given fields change; `none` clears duration, distance, elevation, block, activity and workout.", "keyed": "none", "args": ["ID"], "flags": ["--date", "--title", "--purpose", "--intensity", "--sport", "--block", "--duration", "--distance", "--elevation", "--notes", "--status", "--activity", "--workout"], "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "plan remove", "help": "Delete sessions; refused for any pushed session (unpush first), except a plugin session whose remote objects were already freed.", "keyed": "none", "args": ["ID..."], "flags": [], "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "plan push", "help": "Upload and schedule sessions on Garmin (workout named 'pace: <name>'); unchanged pushed sessions are skipped unless --force; past sessions are refused. A session on a plugin is refused, except in --dry-run, which previews the move (results[].moves_from = that plugin).", "keyed": "none", "args": ["ID..."], "flags": ["--force", "--dry-run"], "default_fields": [], "series": [], "ttl_s": 0, "write": True},
    {"name": "plan unpush", "help": "Delete the sessions' workouts from Garmin (404 counts as done); the sessions stay, planned; refused when both the session date and the date its workout was pushed to are past. A session on a plugin is refused (use `pace <plugin> unpush`). --forget (only if the athlete decides the plugin is gone for good; refused while the plugin is loaded or installed but failed to load) clears the record locally; its workouts and slots stay on that service.", "keyed": "none", "args": ["ID..."], "flags": ["--forget", "--dry-run"], "default_fields": [], "series": [], "ttl_s": 0, "write": True},
    {"name": "zones show", "help": "Current LT1 and LT2 records with provenance, expired (per threshold), derived zones (rule lt-5z-v1), all records (current_for), candidates, due (estimate, field_test per threshold, reasons), hr_max, the alpha1 (h4) status, the watch's HR zones (garmin; null when unreadable) and in_sync. Two Garmin reads: the activity list for the due rule and the watch zones (cached). With --sport cycling (default: `sport` in config.toml, else running) the command works on the cycling records in zones-cycling.json: thresholds are HR and power. The cycling view adds applied (whether pushed floors reached the rides recorded since the push: per set, the newest ride of each source with applied true, false or null; one read per ride listed), zones.power_floors (rule coggan-7z-v1: Coggan's levels on FTP = CP) and three_power (below LT1, LT1 to CP, at or above CP; not sums of the seven zones), efforts, garmin {hr, power} (Garmin's CYCLING HR-zone entry, else DEFAULT, and its cycling power zones with the FTP) and in_sync {hr, power}; it has no h4.", "keyed": "none", "args": [], "flags": ["--no-cache", "--sport"], "default_fields": [], "series": [], "ttl_s": 600},
    {"name": "zones estimate", "help": "Estimate LT1 and LT2 from recent runs (critical speed, HR-speed regression, alpha1, HR drift). Hard cap --max-calls on Garmin calls: the rest is deferred and the estimate logged as partial; a cold run takes up to about 4 minutes (use a 10-minute timeout), near-instant from cache. Always appends a summary to the local estimates log and raises hr_max; --save also stores a full record (source estimate); records never become current without `zones accept`. H4 runs report dropped_coupling and dropped_step (alpha1 windows dropped for coupling or step interference); an H4 marked unreliable by this same estimate keeps its values with flags [alpha1_unreliable] and is not combined into lt1. With --sport cycling (default: `sport` in config.toml, else running) the command works on the cycling records in zones-cycling.json: thresholds are HR and power. Cycling methods: C1 critical power from the best 3, 7 and 12-minute efforts of rides with power (a lower bound unless three stored maximal efforts carry it), C2 HR-power line, C5 HR drift at steady power, C3 LT1 as 0.70 x CP (a proxy, used only without drift evidence); --retry-h4 is refused.", "keyed": "none", "args": [], "flags": ["--weeks", "--max-calls", "--include-wrist", "--retry-h4", "--save", "--no-cache", "--sport"], "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "zones analyze", "help": "Analyze a field-test run: drift (F1, LT1 HR and pace), time_trial (F2, LT2) or ramp (F3, alpha1 steps; needs the FIT file, downloaded once), or an all-out effort the user or coach marks with race (R, LT2; --laps A-B selects the effort laps, 1-based inclusive, else the whole activity, refused when its first or last lap looks like a warm-up or cool-down; by moving time: 120-1200 s a critical-speed point, CS from the stored efforts and Garmin PRs of the last 16 weeks or a single-effort range from 600 s, else status point_only, LT2 HR from H2 at CS, flagged extrapolated above H2's top speed and null above 1.1x; 1200-3600 s the F2 rules; above 3600 s status check_only; below 120 s bad_args; --save also stores a 120-1200 s effort in zones.json efforts). Needs laps for F2 and F3. Always raises hr_max (strap runs) and, for ramp, records the alpha1 gate outcome (ramp steps carry step_share; a step dominated by step interference is dropped, counted in dropped_step); --save also stores a field-test record, refused (bad_args, the verdict and next test in the message) for an F1 that is not 'at LT1' with even pace, a rejected F2 or an unusable or unbracketed F3. With --sport cycling (default: `sport` in config.toml, else running) the command works on the cycling records in zones-cycling.json: thresholds are HR and power. Cycling tests: drift (CF1, 60 min at constant power, LT1 HR and power), cp (CF2, three maximal lap efforts of about 3, 7 and 12 min, LT2 power) and race (CR: 120-900 s is a critical-power point, 1200-3600 s gives an LT2 HR and no power); --save also stores the maximal efforts; --treadmill is refused.", "keyed": "id", "args": ["ACTIVITY_ID"], "flags": ["--test", "--laps", "--treadmill", "--save", "--no-cache", "--sport"], "required_flags": ["--test"], "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "zones test-workout", "help": "Workout DSL for a field test (drift, time_trial, ramp), targets from the current LT1 record or the newest estimate; add it to the plan. No Garmin call. With --sport cycling (default: `sport` in config.toml, else running) the command works on the cycling records in zones-cycling.json: thresholds are HR and power. Cycling kinds: drift, cp.", "keyed": "none", "args": ["KIND"], "flags": ["--sport"], "default_fields": [], "series": [], "ttl_s": 0},
    {"name": "zones add", "help": "Add a threshold record (lab, field_test or estimate); paces are m:ss per km. A lab record becomes current for each threshold it has unless that threshold's current record is newer. Refused when LT1 HR is not below LT2 HR. With --sport cycling (default: `sport` in config.toml, else running) the command works on the cycling records in zones-cycling.json: thresholds are HR and power. Cycling records take --lt1-power, --lt2-power (watts) and --w-prime (joules) in place of the pace flags; a flag of the other sport is refused.", "keyed": "none", "args": [], "flags": ["--source", "--date", "--lt1-hr", "--lt1-pace", "--lt2-hr", "--lt2-pace", "--max-hr", "--rest-hr", "--method", "--confidence", "--activity", "--notes", "--lt1-power", "--lt2-power", "--w-prime", "--sport"], "required_flags": ["--source"], "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "zones accept", "help": "Make a record current for every threshold it has, or only --only lt1|lt2; refused when the resulting LT1 HR is not below LT2 HR. With --sport cycling (default: `sport` in config.toml, else running) the command works on the cycling records in zones-cycling.json: thresholds are HR and power.", "keyed": "none", "args": ["ID"], "flags": ["--only", "--sport"], "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "zones remove", "help": "Delete a record; refused while it is current for a threshold unless --force (then that threshold has no current record). With --sport cycling (default: `sport` in config.toml, else running) the command works on the cycling records in zones-cycling.json: thresholds are HR and power.", "keyed": "none", "args": ["ID"], "flags": ["--force", "--sport"], "default_fields": [], "series": [], "ttl_s": 0, "local_write": True},
    {"name": "zones push", "help": "Write the current zones to the watch: the five floors (rule lt-5z-v1), and max HR when pace knows it (else Garmin's is kept and zone5Floor must be below it), into every DEFAULT and RUNNING entry of Garmin's HR zones; other entries and fields are kept. Built from one live read of the watch zones (never the cache), then one write; drops the cached watch zones. Refused (bad_args) without a current LT1 and LT2 with HR or with invalid floors; endpoint_unavailable without a DEFAULT or RUNNING entry. --dry-run makes the read, shows {before, after, body} and writes nothing. With --sport cycling (default: `sport` in config.toml, else running) it writes the cycling zones instead and leaves DEFAULT and RUNNING alone: the five HR floors into the CYCLING HR entry (added as a copy of DEFAULT when absent; every entry is sent, since Garmin replaces the list), and CP as Garmin's cycling FTP with the seven power floors (rule coggan-7z-v1). --only hr|power pushes one set; without it a set pace cannot derive is named in `skipped`. One live read and one write per set; the dry-run payload is {hr, power}, each {before, after, body}.", "keyed": "none", "args": [], "flags": ["--dry-run", "--sport", "--only"], "default_fields": [], "series": [], "ttl_s": 0, "write": True},
]


#: Static commands a dashboard recipe may run: read-only and free of file output. Everything else is refused.
EXPORTABLE_STATIC = frozenset({
    "activity list", "activity show", "activity gear", "activity splits", "activity hr-zones",
    "activity power-zones", "activity details", "activity weather", "activity last", "load", "plan show", "plan status", "wellness sleep-range", "log weight list", "log bp list",
    "workout list", "workout show", "workout calendar", "zones show",
})
EXPORT_REFUSED_FLAGS = REFUSED_FLAGS

STATIC_COMMANDS = [{**c, "exportable": c["name"] in EXPORTABLE_STATIC} for c in STATIC_COMMANDS]


def _keyed(spec: EndpointSpec) -> str:
    if spec.id_arg and spec.dated:
        return "id+date"
    if spec.id_arg:
        return "id"
    if spec.dated:  # single, range and span
        return "date"
    return "none"


def _entry(spec: EndpointSpec) -> dict[str, Any]:
    return {
        "name": spec.command, "help": spec.help, "keyed": _keyed(spec),
        "args": [spec.id_arg] if spec.id_arg else [],
        "flags": (RANGE_FLAGS if spec.dated else []) + (["--every"] if spec.dated in ("single", "range") else [])
                 + SHAPE_FLAGS,
        "default_fields": list(spec.default_fields),
        "series": [s.path for s in spec.series],
        "ttl_s": spec.ttl,
        "exportable": True,
    }


def build_schema(group: str | None) -> dict[str, Any]:
    commands = [_entry(s) for s in REGISTRY] + STATIC_COMMANDS
    for name, loaded in plugins.LOADED.items():
        commands += [{**c, "plugin": name} for c in loaded.commands]
    if group is not None:
        commands = [c for c in commands if c["name"].split(" ")[0] == group]
    commands.sort(key=lambda c: c["name"])
    statuses: dict[str, dict[str, Any]] = {}
    for st in plugins.STATUSES:
        info: dict[str, Any] = {"status": st.status, "error": st.error, "module": st.module}
        loaded = plugins.LOADED.get(st.name) if st.status == "loaded" else None
        if loaded is not None:
            info["extra"] = loaded.plugin.extra
            info["has_notes"] = loaded.plugin.notes is not None
            if group == st.name:
                info["notes"] = loaded.notes_text
        statuses[st.name] = info
    if group is None:
        extra_view: dict[str, Any] = {"plugins": statuses}
    elif group in plugins.LOADED:
        extra_view = {"plugins": {group: statuses[group]}}
    else:
        extra_view = {}
    return {
        "version": __version__,
        "units": UNITS,
        "exit_codes": {"0": "ok", "1": "api or internal error",
                       **{str(v): k for k, v in EXIT_CODES.items()}, "130": "aborted by user"},
        "error_codes": list(HINTS),
        "limits": LIMITS,
        "global_flags": GLOBAL_FLAGS,
        "notes": NOTES,
        "groups": {**GROUPS, "activity": "Workouts and activity history; set effort (RPE/feel) on one activity; upload a FIT or GPX file.", "auth": "Authentication.",
                   "cache": "Local cache.", "config": "User configuration.",
                   "workout": "Structured workouts: list, show, push, schedule, delete.",
                   "log": "Health logs written to Garmin Connect.",
                   "diary": "Athlete diary: the coach's durable memory (local file).",
                   "plan": "Training plan: blocks and dated sessions (local file); push sessions to Garmin.",
                   "load": "Weekly and daily training load.",
                   "chart": "PNG charts: volume, plan, recovery, sleep, weight, intensity, activity, power.",
                   "export": "Dashboard export: run the recipe of read commands and write the bundle file.",
                   "init": "Athlete folders: create or refresh one; adopt the default data.",
                   "requests": "Dashboard page requests: apply the shoe, effort and weigh-in requests the athlete pressed.",
                   "zones": "Lactate thresholds and zones: estimate from history, analyze field tests, record, accept (local file); push to the watch.",
                   **{name: loaded.help for name, loaded in plugins.LOADED.items()}},
        "commands": commands,
        **extra_view,
        "export": {"recipe_path": "$PACE_HOME/dashboard/recipe.json", "bundle_path": "$PACE_HOME/dashboard/bundle.json",
                   "recipe_version": RECIPE_VERSION, "refused_flags": list(EXPORT_REFUSED_FLAGS),
                   "max_calls_default": EXPORT_MAX_CALLS, "max_seconds_default": EXPORT_MAX_SECONDS},
        "requests": {"collection": preq.COLLECTION, "log_path": f"$PACE_HOME/{preq.LOG_NAME}",
                     "ops": {op: {"params": list(preq.PARAMS[op]), "required": list(preq.REQUIRED[op])}
                             for op in preq.OPS},
                     "rule": "effort.set needs rpe or feel or both", "rpe_range": [1, 10], "feel": list(FEEL_LEVELS),
                     "kg_range": list(preq.KG_RANGE), "max_age_days": preq.MAX_AGE_DAYS,
                     "max_ahead_days": preq.MAX_AHEAD_DAYS, "id_pattern": preq.ID_PATTERN,
                     "max_attempts": preq.MAX_ATTEMPTS, "max_failing_days": preq.MAX_FAILING_DAYS,
                     "max_calls": preq.MAX_CALLS, "max_seconds": preq.MAX_SECONDS,
                     "refused_codes": list(preq.REFUSED_CODES), "statuses": list(preq.STATUSES)},
        "folder": {"data_dir": ".pace", "marker": ".pace/folder.json", "token_store": ".pace/garmin",
                   "adopt_journal": ".pace/adopting.json",
                   "rule": "the nearest athlete folder at or above the current directory; PACE_HOME and GARMINTOKENS win when set; no folder: ~/.pace and ~/.garminconnect",
                   "managed_skills": ["pace", "dash"]},
        "workout_dsl": DSL_REFERENCE,
        "writes": WRITES,
        "diary": {"path": "$PACE_HOME/diary.json", "kinds": KINDS, "profile_keys": PROFILE_KEYS,
                  "ref_pattern": REF_PATTERN, "checkin_weight_days_default": WEIGHT_DAYS_DEFAULT,
                  "checkin_weight_days_range": list(WEIGHT_DAYS_RANGE), "checkin_gear_default": GEAR_DEFAULT,
                  "units_values": list(UNIT_SYSTEMS), "settings_keys": list(SETTINGS_KEYS)},
        "plan": {"path": "$PACE_HOME/plan.json", "sports": SESSION_SPORTS, "pushable": PUSHABLE,
                 "untracked": UNTRACKED, "intensities": INTENSITIES, "statuses": STATUSES,
                 "settable_statuses": SETTABLE_STATUSES,
                 "derived_statuses": ["done", "modified", "missed", "unconfirmed", "rest"], "phases": PHASES,
                 "session_fields": SESSION_FIELDS, "modified_tolerance": MODIFIED_TOLERANCE,
                 "workout_name_prefix": WORKOUT_PREFIX},
        "zones": {"path": "$PACE_HOME/zones.json", "rule": zonesmod.ZONE_RULE,
                  "sports": list(ZONE_SPORTS), "sport_default": "config.toml key `sport`, else running",
                  "cycling": {"path": "$PACE_HOME/zones-cycling.json", "power_rule": cyclingzones.POWER_RULE,
                              "tests": list(cycling.TESTS), "analyze_tests": list(cycling.ANALYZE_TESTS),
                              "effort_seconds": list(cycling.EFFORT_S), "lt1_proxy_fraction": cycling.LT1_FRACTION,
                              "methods": "docs/superpowers/specs/2026-12-13-cycling-zones-methods.md"}, "sources": list(zonesmod.SOURCES),
                  "confidences": list(zonesmod.CONFIDENCES), "tests": list(TESTS), "analyze_tests": list(ANALYZE_TESTS),
                  "lab_valid_days": zonesmod.LAB_VALID_DAYS, "weeks_default": DEFAULT_WEEKS,
                  "due": {"estimate_every_days": zonesmod.ESTIMATE_EVERY_DAYS,
                          "field_test_every_days": zonesmod.FIELD_TEST_EVERY_DAYS,
                          "break_days": zonesmod.BREAK_DAYS, "retrain_days": zonesmod.RETRAIN_DAYS,
                          "hr_drift_bpm": zonesmod.HR_DRIFT_BPM, "pace_drift_frac": zonesmod.PACE_DRIFT_FRAC,
                          "hard_training_effect": zonesmod.HARD_EFFORT_TE,
                          "f3_recent_days": F3_RECENT_DAYS},
                  "max_calls": {"default": DEFAULT_MAX_CALLS,
                                "rule": "hard cap on all Garmin calls of one estimate, extension included; each "
                                        "picked run costs get_activity + get_activity_details, a FIT download one "
                                        "call; cache hits are free; at the cap the rest is deferred and the "
                                        "estimate is logged partial (the due rule skips partial entries)"},
                  "no_rr_reasons": list(fit.NO_RR_REASONS)},
    }


def schema(group: str | None = typer.Argument(None, help="Restrict to one group.")) -> None:
    """Machine-readable manifest of every command, flag, unit and error code."""
    known = set(GROUPS) | {"activity", "auth", "cache", "config", "workout", "log", "diary", "plan", "load", "chart", "export", "init", "requests", "zones"} | set(plugins.LOADED)
    if group is not None and group not in known:
        fail("schema", PaceError("bad_args", f"Unknown group {group!r}. Groups: {', '.join(sorted(known))}."))

    async def work() -> Result:
        return Result(build_schema(group))

    run("schema", {"group": group}, work)
