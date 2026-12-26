# Strength workouts: design

Date: 2026-12-24.

## Intent

The coach already plans strength sessions (two a week, per `coaching.md`), but they are text-only: `sport` strength, no `workout`, never pushed.
The athlete follows them from memory.
This feature lets the coach write a strength session as a structured workout (exercises, sets, reps, timed holds, rest, optional weight) and push it to Garmin, so it runs step by step on the watch like a run or ride does.

Device scope: any Garmin watch that runs strength workouts, not one model.
pace never talks to a watch; it uploads to Garmin Connect, which syncs to whatever device the athlete owns.
The design must not name, assume or branch on a device model.
Non-Garmin devices are out of scope (pace is Garmin-only).

## Research behind the choices (2026-12-15)

- Garmin's exercise catalog is public JSON: `https://connect.garmin.com/web-data/exercises/Exercises.json` (HTTP 200, no login, ~300 KB).
  Shape: `{"categories": {CATEGORY: {"exercises": {EXERCISE: {"primaryMuscles": [...], "secondaryMuscles": [...]}}}}}`.
  On 2026-12-15 it held 47 categories and 1,536 exercises.
  It is undocumented; its URL or shape may change.
- A workout step names an exercise as category + exercise name (e.g. `BENCH_PRESS` + `BARBELL_BENCH_PRESS`).
  Older devices that lack a catalog entry show a generic step rather than fail (reported behaviour, not verified here).
- The installed `garminconnect` library has no strength-workout builder (only `get_activity_exercise_sets`); pace builds the workout JSON itself, as `pace/workout.py` already does for runs and rides.
- Garmin's strength workout JSON, read back from a workout built by hand in Garmin Connect (read and push verified, see Task 0):
  - sport type: `sportTypeId` 5, `sportTypeKey` `strength_training`, `displayOrder` 3;
  - exercise step: `category` and `exerciseName` on an `ExecutableStepDTO` (the catalog keys);
  - reps end: `conditionTypeId` 10, `conditionTypeKey` `reps`, `endConditionValue` = count;
  - weight: `weightValue` in kg, `weightUnit` `{"unitId": 8, "unitKey": "kilogram", "factor": 1000.0}`;
  - note: `description`; timed and rest steps and `RepeatGroupDTO` as pace already builds them, the group also carrying `skipLastRestStep`;
  - weight by load category: `relativeWeight` (`MODERATE` seen) instead of `weightValue`/`weightUnit`; the editor offers light, moderate, heavy and very heavy;
  - rest after the last set: `skipLastRestStep` on the `RepeatGroupDTO`;
  - Garmin Connect calls a step's end condition its "target" (reps, time, lap button press);
  - Garmin also returns `strokeType`, `equipmentType` (zeros) and `endConditionCompare`; to be left out unless the push test shows they are needed.
- Some common bodyweight moves exist in the catalog only as loaded variants, and some have no entry at all; hence the closest-match rule below.

## Goals

1. The workout DSL accepts `sport: "strength"` with steps that name a Garmin catalog exercise and end on reps, a duration or the lap button, with an optional weight.
2. `pace workout push` creates such a workout on Garmin; it shows on any compatible Garmin watch after sync.
3. A plan session with `sport` strength may carry a workout, and `pace plan push` / `unpush` handle it like any pushable sport.
4. `pace workout exercises` lets the coach search the catalog to find the right (or closest) exercise.
5. A push that names an exercise not in the catalog is refused before anything is written.
6. The coach writes strength sessions as workouts, using the rules below.
7. Supersets (several exercises inside one set) work on the watch.
8. An athlete with no device that supports strength workouts keeps text sessions, as today.

## Non-goals

- New DSL syntax for supersets or circuits: a `repeat` block holding several exercise steps already expresses them.
- Per-side steps (left/right). Decided: one step covers both sides (see DSL).
- Mobility, yoga and Pilates workouts (they stay text): follow-up.
- HIIT and cardio workouts: later, when wanted; they need their own research.
- Steps with no catalog exercise / custom exercise names. Decided: never; see the closest-match rule.
- Pushing strength workouts through plugins (MyWhoosh etc.): Garmin only.
- Reading back logged strength sets from activities (`exerciseSets`); possible follow-up.
- Device-specific handling of any kind.
- Converting or changing sessions already in a plan. The work ends at the code and the coach-skill diff; the coach writes strength workouts from then on.

## Anti-goals

- Anything that ties the feature to one watch model or any other (device lists, model checks, per-device catalogs).
- A push that lands on Garmin with a silently wrong or dropped exercise.
- Breaking existing run/ride DSL or pushes.

## Decisions (made with the athlete)

1. **Garmin-only, any Garmin watch.**
2. **Catalog first, closest match + note.** Every exercise step names a catalog exercise. When the exact exercise is not in the catalog, the coach picks the closest catalog entry and puts the real exercise name (and cues) in the step `note`. Example: Copenhagen plank -> `PLANK/SIDE_PLANK`, note "Copenhagen plank".
3. **Per side: one step for both sides, values are totals.** `reps` and `duration` are the total over both sides, `weight` is what is held in one rep (both dumbbells if both are held), and the note gives the per-side figures (e.g. reps 16, note "8/side"; `20kg`, note "10kg each hand").
4. **Approach A** (below): extend the existing DSL; fetch the catalog live and cache it.
5. **The catalog cache does not expire.** It is dropped on every successful `pace auth login`, refreshed once before refusing an unknown exercise, and refreshed by `--no-cache`.
6. **Supersets are in.** One `repeat` block, several exercise steps, rest steps where the athlete rests. Garmin Connect's editor also wraps each exercise of a superset in its own one-iteration repeat; Task 0 pushed both shapes and both showed correctly in Garmin Connect.
7. **Text fallback is a coach rule, not a push check.** The coach attaches a strength workout when any row of `pace device list --fields strengthWorkoutCapable` is true and the athlete has not asked for text; otherwise the session stays text, with exercises in `notes`. Garmin's own capability flag decides: no model names.

## Approaches considered

- **A. Extend the existing DSL; fetch the catalog live and cache it (chosen).** Strength is one more sport in `pace/workout.py`; the catalog is downloaded and cached in pace's cache. Push and plan push reuse all existing machinery. Cost: first lookup needs network; the catalog URL is undocumented.
- **B. Same DSL, catalog snapshot shipped in the package.** Offline and deterministic, but stale until a pace release when Garmin adds exercises; ~300 KB in the package. Rejected: the athlete prefers fresh data.
- **C. Separate `pace strength` command or plugin with its own format.** Duplicates push/schedule/plan machinery; strength sessions would not flow through `plan push`. Dropped.

## Design

### DSL (in `pace/workout.py`)

`sport: "strength"` is added to `SPORTS` (id/key from Task 0).
For a strength workout, executable steps take:

| key | meaning |
|---|---|
| `type` | existing step types; `interval` for working sets, `warmup`, `rest`, `cooldown`, `recovery` as today |
| `exercise` | `"CATEGORY/EXERCISE"`, required on `interval` and `warmup`/`cooldown` steps of a strength workout; optional on `rest`/`recovery` (normally absent) |
| end condition | what Garmin Connect calls the "target": exactly one of `reps` (int >= 1, new), `duration`, `open` = lap button press (existing), on work and rest steps alike; `distance` is not allowed for strength |
| `weight` | optional: kg (`"8kg"`, `"12.5kg"`; the coach converts imperial, as it already does for pace) or a load category: `light`, `moderate`, `heavy`, `very_heavy` |
| `note` | existing; carries the real exercise name when the closest match is used, "per side", tempo, cues |
| `target` | pace's `target` is an intensity range (pace, HR, power, cadence); not allowed for strength steps |

Sets are `repeat` blocks, as today. A strength repeat takes an optional `skip_last_rest` (bool, default false: the rest after the last set covers the move to the next exercise):

```json
{"name": "Strength demo", "sport": "strength", "steps": [
  {"repeat": 2, "steps": [
    {"type": "interval", "exercise": "PUSH_UP/PUSH_UP", "reps": 8},
    {"type": "rest", "duration": "60s"}]}]}
```

`exercise`, `reps`, `weight` and `skip_last_rest` are refused on non-strength sports; `target` and `distance` are refused on strength.
Errors use the existing `bad_args` path messages (`steps[1].steps[0].exercise: ...`).
The `DSL_REFERENCE` (shown by `pace schema` -> `workout_dsl`) gains the strength keys and a strength example.

`build_workout` stays pure (no network): it checks the shape of `exercise` (`CATEGORY/EXERCISE`, upper-case keys).
Catalog membership is checked at push time (next section), so `plan add/set` validation and tests stay offline.

### Catalog (`pace workout exercises` and push-time check)

- A small module fetches the catalog JSON with `requests` (the same library pace already uses), stores it in pace's existing `Cache` under its own key with no practical expiry, and exposes lookup/search. A successful `pace auth login` drops that key, so the next use fetches it again.
- `pace workout exercises [--search TEXT] [--category CAT] [--no-cache]` returns rows `{category, exercise, primary_muscles, secondary_muscles}`; `--search` matches words in category or exercise name (case-insensitive, `_` and spaces equivalent). Standard envelope, cache report included.
- At push (`workout push`, `plan push`), every `exercise` in a strength workout is checked against the catalog. If any is unknown, pace refreshes the catalog once and checks again; still unknown -> `bad_args` naming the step path and the unknown name, with a hint to `pace workout exercises --search`. Nothing is written: in `plan push` the check runs before a re-push deletes the old workout.
- Catalog unreachable at push time with no cached copy -> the push fails with a network error, nothing is written. With a cached copy the check uses it: never push unchecked, never block on a network failure when a copy exists.

### Plan

- `strength` joins `PUSHABLE` in `pace/sports.py`; that flows to plan validation, `plan push`, and `pace schema`.
- `strength` stays in `UNTRACKED` (a past unmatched strength session is still "unconfirmed", not "missed").
- A strength session without a workout stays valid (text session), exactly as today.

### Garmin JSON

Built in `pace/workout.py` alongside the existing builder, using the ids/keys found in Task 0.
Estimated duration: timed steps as today; reps steps at a nominal seconds-per-rep constant (builder's call, e.g. 3 s, named like `RIDE_KMH`).

### Coach skill changes

Changes to `SKILL.md`, `reference.md` and `coaching.md` are shown to the athlete as a diff and applied only on yes.
Content to cover:
- Strength sessions carry a workout when a device supports it (decision 7), else stay text (replaces "Strength and mobility are text sessions" in SKILL.md; mobility stays text).
- Supersets: several exercise steps in one `repeat`.
- Workout style is the athlete's choice (skip the last rest, rests ending on lap press, load categories or kg): the coach stores it in the profile key `preferences` and reads it before writing a workout.
- Find exercises with `pace workout exercises --search`; catalog first, closest match + note with the real name.
- Per side: `reps` and `duration` are totals for both sides, `weight` is what is held in one rep; the note gives the per-side figures.
- Rest steps: timed at the top of the planned range (e.g. 60-90 s -> 90 s); the athlete can press lap to end rest early.
- Bodyweight: omit `weight`; add it once load is used.
- `reference.md` DSL section: the strength keys and example; the command map gains `pace workout exercises`.

### Task 0: live verification (done)

Hand-written JSON in the format above was pushed, read back identical, checked in Garmin Connect and deleted: catalog exercises (banded, warm-up, hip-stability and carry categories included), reps, time and lap-button ends, kg weight, load categories `LIGHT`, `MODERATE`, `HEAVY`, `VERY_HEAVY`, `skipLastRestStep`, and supersets in both shapes (the coach uses the plain one).
`strokeType`, `equipmentType` and `endConditionCompare` are not needed.
Not checked on a watch (the athlete's choice); `DSL_REFERENCE["verified"]` says so.
**Stop rule** still applies: if Garmin does not support part of the design, stop and ask the athlete.

## Constraints

- One JSON envelope on stdout per invocation (existing contract).
- No personal data in docs, tests, commits or PRs.
- Tests run offline: a small catalog fixture (a handful of categories) stands in for the live JSON.
- Writes keep `--dry-run` and the existing write/invalidate machinery.

## Left to the builder

- Module/file layout for the catalog code; cache key naming.
- Exact search matching and ordering in `pace workout exercises`.
- The seconds-per-rep constant.
