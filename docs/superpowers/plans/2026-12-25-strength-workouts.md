# Strength Workouts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `pace` pushes strength workouts (catalog exercises, sets, reps or time, weight, rest) to Garmin, both directly and from plan sessions.

**Architecture:** Strength is one more sport in the workout DSL (`pace/workout.py`, pure, no network). A new `pace/exercises.py` downloads and caches Garmin's public exercise catalog; `workout push` and `plan push` check exercise names against it before any write.

**Tech Stack:** Python 3.14, typer, requests, pace's SQLite `Cache`, pytest.

**Spec:** `docs/superpowers/specs/2026-12-24-strength-workouts-design.md`

## Global Constraints

- Garmin only, any Garmin watch: no device names, model checks or per-device catalogs.
- One JSON envelope on stdout per invocation.
- No personal data (ids, account names, weights, dates of activities) in docs, tests, commits.
- Tests run offline.
- Run/ride/swim/walk/hike payloads do not change.
- Do not change any session in the athlete's plan.
- **Stop rule:** if Garmin does not support part of the design (reps end, weight, repeats, catalog keys), stop and ask the athlete; never drop it quietly.
- Every Garmin write in Task 0 needs the athlete's yes first.
- Skill files are ASCII only; their text is exactly as written here.
- Test command: `.venv/bin/pytest -q`.

## Review Focus

1. Exercise typed as `plank/side_plank` or `Side Plank`: refused with the expected form, not sent (Task 1).
2. Catalog URL answers with HTML or another shape: `network` error, nothing bad cached (Task 2).
3. Re-push of a session whose new workout has an unknown exercise: the old workout stays on Garmin (Task 3).
4. `reps: 0`, `reps: true`, `weight: "8"`, `"8lb"`, `"0kg"`: refused (Task 1).
5. Cached catalog lacks a newly added exercise: one refresh, then accepted (Task 2).

Also from the spec: a superset is a plain `repeat` with several exercises (Task 1); no capable device means a text session (Task 4).

---

### Task 0: Live push check (no code, needs the athlete)

Run from the athlete folder with the repo's venv (`PYTHONPATH=<repo>`). The script lives in the scratchpad, never in the repo.

**Done.** Both probe workouts read back identical and showed correctly in Garmin Connect (four load categories, skip last rest, superset, all exercises named); both deleted. The athlete skipped the watch check. Task 1 builds exactly this shape, superset in the plain form.

- [x] **Step 1: Write the probe script**

```python
import asyncio, json
from pace.api import safe_call

SPORT = {"sportTypeId": 5, "sportTypeKey": "strength_training", "displayOrder": 3}
TYPES = {"warmup": 1, "interval": 3, "rest": 5}
ENDS = {"lap.button": 1, "time": 2, "reps": 10}
KG = {"unitId": 8, "unitKey": "kilogram", "factor": 1000.0}
order = 0

def cond(key, iid, shown=True):
    return {"conditionTypeId": iid, "conditionTypeKey": key, "displayOrder": iid, "displayable": shown}

def step(kind, end, value, exercise=None, kg=None, note=None, load=None):
    global order
    order += 1
    s = {"type": "ExecutableStepDTO", "stepOrder": order,
         "stepType": {"stepTypeId": TYPES[kind], "stepTypeKey": kind, "displayOrder": TYPES[kind]},
         "endCondition": cond(end, ENDS[end]), "endConditionValue": float(value),
         "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target", "displayOrder": 1},
         "targetValueOne": None, "targetValueTwo": None, "zoneNumber": None,
         "description": note, "childStepId": None}
    if exercise:
        s["category"], s["exerciseName"] = exercise.split("/")
    if kg is not None:
        s["weightValue"], s["weightUnit"] = float(kg), KG
    if load:
        s["relativeWeight"] = load
    return s

def repeat(n, build, skip=False):
    global order
    order += 1
    mine = order
    return {"type": "RepeatGroupDTO", "stepOrder": mine,
            "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat", "displayOrder": 6},
            "numberOfIterations": n, "workoutSteps": build(),
            "endCondition": cond("iterations", 7, False), "endConditionValue": float(n),
            "smartRepeat": False, "skipLastRestStep": skip, "childStepId": None}

def superset(wrapped):
    def wrap(build):
        return [repeat(1, build)] if wrapped else build()
    return repeat(2, lambda: [
        *wrap(lambda: [step("interval", "reps", 10, "PULL_UP/PULL_UP"), step("rest", "time", 30)]),
        *wrap(lambda: [step("interval", "reps", 10, "PUSH_UP/PUSH_UP")]),
        step("rest", "time", 60)])

def build(wrapped):
    global order
    order = 0
    steps = [
    step("warmup", "reps", 20, "WARM_UP/FORWARD_AND_BACKWARD_LEG_SWINGS", note="easy"),
    repeat(2, lambda: [
        step("interval", "reps", 20, "BENCH_PRESS/BARBELL_BENCH_PRESS", kg=8, note="easy"),
        step("interval", "reps", 24, "BANDED_EXERCISES/LATERAL_BAND_WALKS"),
        step("interval", "time", 40, "PLANK/SIDE_PLANK", note="hold"),
        step("interval", "lap.button", 0, "HIP_STABILITY/DEAD_BUG"),
        step("rest", "time", 90)]),
    superset(wrapped),
    *[step("interval", "time", 30, "CARRY/FARMERS_WALK", load=x)
      for x in ("LIGHT", "MODERATE", "HEAVY", "VERY_HEAVY")],
    repeat(2, lambda: [step("interval", "reps", 10, "SQUAT/GOBLET_SQUAT", kg=8),
                       step("rest", "lap.button", 0)], skip=True),
    ]
    return {"workoutName": "pace probe " + ("wrapped" if wrapped else "plain"), "description": None,
            "sportType": SPORT, "estimatedDurationInSecs": 600,
            "workoutSegments": [{"segmentOrder": 1, "sportType": SPORT, "workoutSteps": steps}]}

async def main():
    for wrapped in (False, True):
        ok, data, err = await safe_call("upload_workout", build(wrapped))
        print(json.dumps({"wrapped": wrapped, "ok": ok, "workoutId": (data or {}).get("workoutId"),
                          "err": str(err) if err else None}))

asyncio.run(main())
```

- [x] **Step 2:** Ask the athlete for a yes, run it. Expected: two lines with `"ok": true` and a `workoutId`. Steps 3-5 cover both ids.
- [x] **Step 3:** `pace workout show <id> --no-cache --raw`. Every step keeps `category`, `exerciseName`, `endCondition`, `endConditionValue`, `weightValue`, `relativeWeight` (all four values), `skipLastRestStep`, `description`; the sport stays `strength_training`. In Garmin Connect the athlete confirms the four farmer's walks show light, moderate, heavy, very heavy. Any dropped or rewritten value: stop rule.
- [x] **Step 4:** Ask the athlete whether to check it on the watch. On yes: `pace workout schedule <id> +1d`, wait for their confirmation that the superset in the `plain` one runs as intended. If only `wrapped` does: stop rule.
- [x] **Step 5:** Ask for a yes, then `pace workout delete <id>`.

---

### Task 1: Strength in the workout DSL

**Files:**
- Modify: `pace/workout.py`
- Test: `tests/test_workout_dsl.py`

**Interfaces:**
- Produces: `build_workout(dsl)` accepts `sport: "strength"`; `exercise_refs(dsl: dict) -> list[tuple[str, str]]` returns `(path, "CATEGORY/EXERCISE")` for every step with an exercise, in order, path like `steps[1].steps[0].exercise`; empty for other sports. It expects a dsl that `build_workout` accepted.

- [ ] **Step 1: Write the failing tests**

```python
def _strength(*steps):
    return {"name": "S", "sport": "strength", "steps": list(steps)}

SPLIT = {"type": "interval", "exercise": "BENCH_PRESS/BARBELL_BENCH_PRESS", "reps": 8,
         "weight": "40kg", "note": "slow lowering"}


def test_build_strength_workout() -> None:
    w = build_workout(_strength(
        {"repeat": 3, "steps": [SPLIT, {"type": "rest", "duration": "90s"}]},
        {"type": "interval", "exercise": "PLANK/SIDE_PLANK", "duration": "40s"}))
    assert w["sportType"] == {"sportTypeId": 5, "sportTypeKey": "strength_training", "displayOrder": 3}
    group, plank = w["workoutSegments"][0]["workoutSteps"]
    assert group["skipLastRestStep"] is False
    work, rest = group["workoutSteps"]
    assert (work["category"], work["exerciseName"]) == ("BENCH_PRESS", "BARBELL_BENCH_PRESS")
    assert work["endCondition"]["conditionTypeId"] == 10 and work["endCondition"]["conditionTypeKey"] == "reps"
    assert work["endConditionValue"] == 20.0 and work["weightValue"] == 32.0
    assert work["weightUnit"] == {"unitId": 8, "unitKey": "kilogram", "factor": 1000.0}
    assert work["description"] == "slow lowering" and work["targetType"]["workoutTargetTypeKey"] == "no.target"
    assert not {"category", "exerciseName", "weightValue", "weightUnit"} & set(rest)
    assert "weightValue" not in plank and "weightUnit" not in plank
    assert w["estimatedDurationInSecs"] == 3 * (20 * 3 + 90) + 40


@pytest.mark.parametrize("change, where", [
    ({"exercise": None}, "steps[0]"),
    ({"exercise": "plank/side_plank"}, "steps[0].exercise"),
    ({"exercise": "Side Plank"}, "steps[0].exercise"),
    ({"reps": 0}, "steps[0].reps"), ({"reps": True}, "steps[0].reps"), ({"reps": 2.5}, "steps[0].reps"),
    ({"weight": "8"}, "steps[0].weight"), ({"weight": "8lb"}, "steps[0].weight"),
    ({"weight": "0kg"}, "steps[0].weight"), ({"weight": "huge"}, "steps[0].weight"),
    ({"duration": "30s"}, "steps[0]"),
    ({"distance": "1km", "reps": None}, "steps[0]"),
    ({"target": {"hr": "z2"}}, "steps[0]"),
])
def test_strength_step_refusals(change, where) -> None:
    step = {k: v for k, v in {**SPLIT, **change}.items() if v is not None}
    with pytest.raises(PaceError) as exc:
        build_workout(_strength(step))
    assert exc.value.code == "bad_args" and exc.value.message.startswith(where + ":")


@pytest.mark.parametrize("key, value", [("exercise", "PLANK/SIDE_PLANK"), ("reps", 10), ("weight", "8kg")])
def test_strength_keys_refused_on_other_sports(key, value) -> None:
    step = {"type": "interval", "duration": "1m", key: value}
    with pytest.raises(PaceError) as exc:
        build_workout({"name": "r", "sport": "running", "steps": [step]})
    assert "strength" in exc.value.message


def test_superset_is_a_repeat_with_several_exercises() -> None:
    pull = {"type": "interval", "exercise": "PULL_UP/PULL_UP", "reps": 10}
    push = {"type": "interval", "exercise": "PUSH_UP/PUSH_UP", "reps": 10}
    w = build_workout(_strength({"repeat": 3, "steps": [
        pull, {"type": "rest", "duration": "30s"}, push, {"type": "rest", "duration": "1m"}]}))
    (group,) = w["workoutSegments"][0]["workoutSteps"]
    assert [s.get("exerciseName") for s in group["workoutSteps"]] == ["PULL_UP", None, "PUSH_UP", None]
    assert [s["stepOrder"] for s in group["workoutSteps"]] == [2, 3, 4, 5]


@pytest.mark.parametrize("given_, sent", [("light", "LIGHT"), ("moderate", "MODERATE"),
                                          ("heavy", "HEAVY"), ("very_heavy", "VERY_HEAVY")])
def test_load_category(given_, sent) -> None:
    (step,) = build_workout(_strength({**SPLIT, "weight": given_}))["workoutSegments"][0]["workoutSteps"]
    assert step["relativeWeight"] == sent and "weightValue" not in step and "weightUnit" not in step


def test_skip_last_rest() -> None:
    block = {"repeat": 2, "skip_last_rest": True, "steps": [SPLIT, {"type": "rest", "open": True}]}
    (group,) = build_workout(_strength(block))["workoutSegments"][0]["workoutSteps"]
    assert group["skipLastRestStep"] is True
    assert group["workoutSteps"][1]["endCondition"]["conditionTypeKey"] == "lap.button"
    with pytest.raises(PaceError) as exc:
        build_workout(_strength({**block, "skip_last_rest": "yes"}))
    assert exc.value.message.startswith("steps[0].skip_last_rest:")
    with pytest.raises(PaceError):
        build_workout({"name": "r", "sport": "running", "steps": [
            {"repeat": 2, "skip_last_rest": True, "steps": [{"type": "interval", "duration": "1m"}]}]})


def test_exercise_refs() -> None:
    dsl = _strength({"repeat": 2, "steps": [SPLIT, {"type": "rest", "duration": "1m"}]})
    assert exercise_refs(dsl) == [("steps[0].steps[0].exercise", "BENCH_PRESS/BARBELL_BENCH_PRESS")]
    assert exercise_refs(_dsl()) == []
```

Add `exercise_refs` to the import list.

- [ ] **Step 2:** `.venv/bin/pytest tests/test_workout_dsl.py -q` -> FAIL (`cannot import name 'exercise_refs'`).
- [ ] **Step 3: Implement in `pace/workout.py`**

- `SPORTS["strength"] = (5, "strength_training")`; its `displayOrder` is 3 (the others keep `displayOrder` = id).
- `END["reps"] = 10`.
- `exercise` matches `^[A-Z0-9_]+/[A-Z0-9_]+$`; the error says to use `CATEGORY/EXERCISE` from `pace workout exercises`. Required on `interval`, `warmup`, `cooldown`; optional on `rest`, `recovery`.
- `reps`: int >= 1, not bool. `weight`: `"8kg"` / `"12.5kg"`, > 0, sent as `weightValue` + `weightUnit`; or `light`, `moderate`, `heavy`, `very_heavy`, sent as `relativeWeight` (upper case), without the other two.
- Strength end condition: exactly one of `reps`, `duration`, `open`. `distance` and `target` are refused.
- `REP_SECONDS = 3.0` (nominal, for the duration estimate).
- Strength repeat blocks take `skip_last_rest` (bool, default false), sent as `skipLastRestStep`; other sports refuse the key and their payload is unchanged.
- The step shape is the one Task 0 round-tripped.
- `DSL_REFERENCE`: add key `"strength"` describing `exercise`, `reps`, `weight` (both forms), `skip_last_rest`, the allowed end conditions, totals for both sides, and the example below; append the Task 0 result to `"verified"`, and replace "other sports are untested" wording accordingly.

```json
{"name": "Strength demo", "sport": "strength", "steps": [
  {"repeat": 3, "steps": [
    {"type": "interval", "exercise": "BENCH_PRESS/BARBELL_BENCH_PRESS", "reps": 8, "note": "slow lowering"},
    {"type": "rest", "duration": "90s"}]},
  {"type": "interval", "exercise": "PLANK/SIDE_PLANK", "duration": "40s", "note": "hold"}]}
```

- [ ] **Step 4:** `.venv/bin/pytest -q` -> PASS.
- [ ] **Step 5:** `git add pace/workout.py tests/test_workout_dsl.py && git commit -m "feat(workout): strength steps in the workout DSL"`

---

### Task 2: Exercise catalog and `pace workout exercises`

**Files:**
- Create: `pace/exercises.py`, `tests/test_exercises.py`
- Modify: `pace/commands/workout.py`, `pace/commands/auth.py`, `pace/commands/schema.py`, `pace/skills/pace/reference.md`, `tests/conftest.py`

**Interfaces:**
- Consumes: `exercise_refs(dsl)` from Task 1.
- Produces, in `pace/exercises.py`:
  - `URL = "https://connect.garmin.com/web-data/exercises/Exercises.json"`, `CACHE_KEY = "exercise_catalog:"`, `TTL_S = 100 * 365 * 86400`
  - `_download() -> dict[str, dict]`: `requests.get(URL, timeout=30)`, returns `{category: {exercise: {"primaryMuscles": [...], "secondaryMuscles": [...]}}}`; transport error, non-200, non-JSON, or a shape other than `categories.*.exercises` raises `PaceError("network", ...)`.
  - `async load_catalog(*, refresh: bool = False, tracker: CacheTracker | None = None) -> dict[str, dict]`
  - `search(catalog, text: str | None = None, category: str | None = None) -> list[dict]`: rows `{"category", "exercise", "primary_muscles", "secondary_muscles"}`, sorted by (category, exercise).
  - `async check_exercises(dsl: dict) -> None`: no network when the workout has no exercise; unknown name -> one refresh (a failed refresh keeps the cached copy) -> `PaceError("bad_args", "<path>: unknown exercise '<name>'", hint="Search the catalog: pace workout exercises --search <words>")`.

- [ ] **Step 1: Guard the network in `tests/conftest.py`**: an autouse fixture that replaces `exercises._download` with a function raising `AssertionError("test reached the real exercise catalog: monkeypatch pace.exercises._download")`.

- [ ] **Step 2: Write the failing tests** in `tests/test_exercises.py`

```python
CATALOG = {"PLANK": {"SIDE_PLANK": {"primaryMuscles": ["ABS"], "secondaryMuscles": []}},
           "LUNGE": {"DUMBBELL_REVERSE_LUNGE": {"primaryMuscles": ["QUADS"], "secondaryMuscles": ["GLUTES"]}}}
```

Fixtures: tmp `PACE_HOME`/`CACHE_DB` (as in `test_workout_cmd.py`); `downloads` patches `_download` to return `state["catalog"]`, count calls, and raise `state["err"]` when set.

- `test_catalog_is_downloaded_once`: two `load_catalog()` calls -> 1 download; `refresh=True` -> 2.
- `test_bad_response_is_network_error_and_not_cached`: keep the real `_download` (import it before the guard patches), patch `requests.get` to return status 200 with an HTML body, then JSON `{"x": 1}`; both raise `code == "network"`, and `Cache().stats()["entries"] == 0` after `load_catalog()`.
- `test_search`: `search(CATALOG, "reverse lunge")` and `search(CATALOG, "REVERSE_LUNGE")` give the one row `{"category": "LUNGE", "exercise": "DUMBBELL_REVERSE_LUNGE", "primary_muscles": ["QUADS"], "secondary_muscles": ["GLUTES"]}`; `search(CATALOG, category="plank")` gives the side plank; `search(CATALOG)` gives LUNGE then PLANK.
- `test_check_refreshes_once_for_a_new_exercise`: load the catalog, add `"PLANK": {"NEW_ONE": ...}` to the state, check a workout using it -> passes, 2 downloads.
- `test_check_refuses_unknown`: message `steps[0].exercise: unknown exercise 'PLANK/NOPE'`, hint contains `pace workout exercises`.
- `test_check_with_cached_copy_survives_network_failure`: load, set `err`, known exercise passes, unknown raises `bad_args`.
- `test_check_without_copy_or_network`: raises `code == "network"`.
- `test_no_exercise_no_download`: a running workout -> 0 downloads.
- `test_command_limits_and_filters`: `workout exercises --limit 1` -> 1 row and `truncated` true; `--search plank` -> 1 row, `truncated` false; `--category NOPE` -> `bad_args`; `--no-cache` downloads again.
- `test_login_drops_the_catalog`: load, run `auth login` with `init_api` patched to return an object (as in `test_auth_folder.py`), load again -> 2 downloads.

- [ ] **Step 3:** `.venv/bin/pytest tests/test_exercises.py -q` -> FAIL (no module `pace.exercises`).
- [ ] **Step 4: Implement**

- `pace/exercises.py` as in Interfaces. `load_catalog` runs `_download` through `asyncio.to_thread` inside `Cache.get_or_fetch`, adds hit/age to `tracker`, and closes the cache. Search: every whitespace word of the query (lowercased, `_` read as space) is a substring of `"<category> <exercise>"` normalised the same way.
- `pace/commands/workout.py`: command `exercises` with `--search`, `--category` (case-insensitive, unknown -> `bad_args` naming the categories), `--limit/-l` (default 50, min 1), `--no-cache`; `truncated` is true when more rows matched than the limit.
- `pace/commands/auth.py`: after a successful login, `writes.invalidate((exercises.CACHE_KEY,))`.
- `pace/commands/schema.py`: add after `workout calendar`:

```python
    {"name": "workout exercises",
     "help": "Garmin's strength exercise catalog (for workout DSL `exercise`); cached until the next `pace auth login`.",
     "keyed": "none", "args": [], "flags": ["--search", "--category", "--limit", "--no-cache"],
     "default_fields": [], "series": [], "ttl_s": exercises.TTL_S},
```

- `pace/skills/pace/reference.md`, in the command map after the `workout calendar` row:

```markdown
| workout | `pace workout exercises` | none | Which Garmin exercise name fits a strength step? (`--search <words>`, `--category`) |
```

- [ ] **Step 5:** `.venv/bin/pytest -q` -> PASS.
- [ ] **Step 6:** `git add pace/exercises.py pace/commands tests/test_exercises.py tests/conftest.py pace/skills/pace/reference.md && git commit -m "feat(workout): Garmin exercise catalog and workout exercises"`

---

### Task 3: Check on push; strength sessions are pushable

**Files:**
- Modify: `pace/commands/workout.py`, `pace/planpush.py`, `pace/sports.py`
- Test: `tests/test_workout_cmd.py`, `tests/test_planpush.py`, `tests/test_sports.py`

**Interfaces:**
- Consumes: `exercises.check_exercises(dsl)` from Task 2; `"strength"` in the DSL from Task 1.
- Produces: `PUSHABLE` includes `"strength"`; `UNTRACKED` is unchanged.

- [ ] **Step 1: Write the failing tests**

Both test files patch `pace.exercises._download` with a catalog holding only `PLANK/SIDE_PLANK`. `STR(name)` is `{"name": "S", "sport": "strength", "steps": [{"type": "interval", "exercise": name, "reps": 10}]}`.

`tests/test_workout_cmd.py`:
- `test_push_refuses_unknown_exercise`: for both a plain and a `--dry-run` push of `STR("PLANK/NOPE")`: error code `bad_args`, `fake_api["calls"] == []`.
- `test_push_strength`: `STR("PLANK/SIDE_PLANK")` -> ok, `upload_workout` payload `sportType.sportTypeKey == "strength_training"`.

`tests/test_planpush.py`:
- `test_push_strength_session`: `_s(sport="strength", workout=STR("PLANK/SIDE_PLANK"))` -> kinds `["upload", "schedule"]`, session status `pushed`.
- `test_unknown_exercise_keeps_the_old_workout`: push that session, `plan.set_session` its workout to `STR("PLANK/NOPE")`, `_push([sid])` raises `PaceError` with code `bad_args`; kinds are still `["upload", "schedule"]` and the session's `garmin` is unchanged.

`tests/test_sports.py`, in `test_groups_are_consistent`, replace the disjointness line with `assert set(PUSHABLE) & set(UNTRACKED) == {"strength"}`.

- [ ] **Step 2:** `.venv/bin/pytest tests/test_workout_cmd.py tests/test_planpush.py tests/test_sports.py -q` -> the new tests FAIL.
- [ ] **Step 3: Implement**

- `pace/sports.py`: add `"strength"` to `PUSHABLE`.
- `pace/commands/workout.py` `push`: the async work awaits `exercises.check_exercises(dsl)` before `run_write`, dry-run included.
- `pace/planpush.py` `_push_one`: `await exercises.check_exercises(s["workout"])` as the first statement of the `try`, so it precedes the delete of an old workout.

- [ ] **Step 4:** `.venv/bin/pytest -q` -> PASS.
- [ ] **Step 5:** `git add pace tests && git commit -m "feat(plan): push strength sessions, checking exercises first"`

---

### Task 4: Coach skill text

**Files:**
- Modify: `pace/skills/pace/SKILL.md`, `pace/skills/pace/reference.md`, `pace/skills/pace/coaching.md`

Approving this plan approves the wording below. Any other wording needs a new diff and a yes.

- [ ] **Step 1: `SKILL.md`** replace the line starting "Strength and mobility are text sessions" with:

```markdown
A strength session carries a workout (`reference.md`, Strength workouts) when any row of `pace device list --fields strengthWorkoutCapable` is true and the athlete has not asked for text; otherwise it is a text session (`sport` strength, no `workout`, exercises in `notes`). Mobility is a text session (`sport` mobility, no `workout`); cycling, swimming, walking and hiking may carry a workout.
```

Add after it:

```markdown
How the athlete likes workouts built (skip the last rest, rests ending on lap press, load category or kg) is in the profile key `preferences`: read it before writing a workout; when they state one, run `pace diary set preferences <text>` with the old and new ones (it replaces the value).
```

- [ ] **Step 2: `coaching.md`** in the strength "In practice" line, replace "as text sessions (`sport` strength)" with "(`sport` strength, as a workout or as text: see SKILL.md)".

- [ ] **Step 3: `reference.md`** add before `## Presentation tables`:

````markdown
### Strength workouts

`sport: "strength"`: each working, warmup or cooldown step names an `exercise` (`CATEGORY/EXERCISE`) and ends on exactly one of `reps`, `duration` or `open: true`; `weight` is optional: kg (`"32kg"`) or a load category (`light`, `moderate`, `heavy`, `very_heavy`). No `target` (an intensity range) and no `distance`; what Garmin calls a step's target is its end: `reps`, `duration`, or `open` (lap button).
Sets are a `repeat` block of exercise and rest steps.
A superset is one `repeat` block holding several exercises, with rest steps where the athlete rests.
Find names with `pace workout exercises --search <words>`.
Use the exact exercise when the catalog has it; otherwise the closest one, with the real name and cues in `note` (Copenhagen plank: `PLANK/SIDE_PLANK`, note "Copenhagen plank").
For one-sided moves use one step: `reps`, `duration` and `weight` are totals for both sides and the note gives the figure per side (3x8 per side with 10 kg in each hand: `repeat` 3, `reps` 16, `weight` "20kg", note "8/side, 10kg each hand").
Rest is timed at the top of the planned range (60-90 s: `90s`); the athlete can press lap to end it early.
Leave `weight` out for bodyweight.
A repeat block may set `"skip_last_rest": true`; a rest may end on the lap button (`"open": true`).

```json
{"name": "Strength demo", "sport": "strength", "steps": [
  {"repeat": 3, "steps": [
    {"type": "interval", "exercise": "BENCH_PRESS/BARBELL_BENCH_PRESS", "reps": 8, "note": "slow lowering"},
    {"type": "rest", "duration": "90s"}]}]}
```
````

- [ ] **Step 4:** `.venv/bin/pytest -q` -> PASS (`test_skill.py` checks ASCII and command spans).
- [ ] **Step 5:** Show the athlete `git diff pace/skills`, then `git add pace/skills && git commit -m "docs(coach): strength sessions as watch workouts"`
