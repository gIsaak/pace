# Pace

Machine-first CLI for Garmin Connect, built to be driven by an LLM coach.
Every invocation prints exactly one compact JSON envelope on stdout; humans are not the audience.

## Getting started

You need [uv](https://docs.astral.sh/uv/) and [Claude Code](https://claude.com/claude-code) installed.
Pace runs on Linux, macOS or WSL only, not native Windows.
It needs Python 3.14, which uv fetches for you.

```bash
uv tool install --python 3.14 git+https://github.com/gIsaak/pace
pace init ~/training
cd ~/training
pace auth login
claude
```

`pace init` makes `~/training` your athlete folder.
It holds your data (`.pace/`), your Garmin login (`.pace/garmin`), the coach skills (`.claude/skills/`) and a `CLAUDE.md` that starts the coach.
If an older pace left data in `~/.pace` or a login in `~/.garminconnect`, `pace init` says so: see [Adopting existing data](#adopting-existing-data) before you log in.
`pace auth login` asks for your Garmin email, password and MFA code.
Run it yourself; the coach never does.
When `claude` starts in the folder, say hi and the coach runs your intake.

One folder holds one athlete.
Commands find the folder by walking up from the current directory, so run `pace` and `claude` from inside it.
Outside any athlete folder, pace uses `~/.pace` and `~/.garminconnect`.

Plugins add command groups; see [docs/PLUGINS.md](docs/PLUGINS.md).

### Upgrading

```bash
uv tool upgrade pace-cli
```

When you next start the coach in your folder, it offers to run `pace init` to refresh the copied skills.
`pace init` replaces the `pace` and `dash` skills when they differ from the installed version and leaves your other skills and your `CLAUDE.md` alone.
If `.claude` or `.claude/skills` is a symlink, `pace init` replaces the link with a real directory, so the skills and settings it pointed to are no longer in the folder (the target itself is untouched); the result lists such links in `replaced_links`.

### Moving to a new machine

Copy the whole folder, install pace there, and run `pace auth login` again if `pace auth status` says you are logged out.
The login in `.pace/garmin` is git-ignored by the folder's `.pace/.gitignore`, as are the cache and lock files.

### Adopting existing data

If you used pace before athlete folders, `~/.pace` and `~/.garminconnect` hold your data.
Move it into a folder:

```bash
pace init ~/training --adopt
```

Stop any `/loop` session and other pace processes first.
The check for a running pace process is best effort.
`--adopt` refuses to run when `PACE_HOME` or `GARMINTOKENS` is set, when there is nothing to move, or when the folder already holds data.
If a move fails half way, fix the cause the error names and run the same command again: it moves the rest.
Until then, pace refuses to run other commands in the folder, and outside athlete folders.

## Authenticate (human step)

```bash
pace auth login      # interactive email/password + MFA
pace auth status     # {"ok":true,...,"data":{"logged_in":true,...}}
```

Inside an athlete folder the login lives in `.pace/garmin`.
Outside one it lives in `~/.garminconnect`.
`GARMINTOKENS` overrides that path when set.
`pace auth login` prints which folder it logs in for.
`pace auth status` reports the `folder`, whether the folder's skills are current (`skills_current`) and the data directory in use (`pace_home`).

An agent must never run `pace auth login`; it asks the user to.

## Discover

```bash
pace schema              # every command, flag, unit, exit code
pace schema wellness     # one group
pace <group> --help      # Typer help still works
```

## Use

```bash
pace wellness sleep --days 7
pace wellness hr --to yesterday --bucket 1h
pace activity list --days 14 --type running
pace activity details <activity-id>
pace training readiness
pace workout push plan.json --dry-run
pace workout push plan.json
pace workout schedule <id> +1d
pace log weight add 66.3
pace log hydration 500
pace activity effort <activity-id> --rpe 6 --feel strong
pace activity upload ride.fit --dry-run
pace activity upload ride.fit
pace activity gear <activity-id>
pace gear link <activity-id> <gear-uuid>
pace gear unlink <activity-id> <gear-uuid>
pace diary show
pace diary add --kind feedback --ref activity:<id> "felt heavy, legs tired"
pace plan add sessions.json
pace plan show --from 2026-11-20 --to 2026-11-30
pace plan set 3 --duration 50m --distance 10km
pace plan status --past 7 --ahead 0
pace zones show
pace zones estimate --max-calls 40
pace zones analyze <activity-id> --test drift
pace zones analyze <activity-id> --test race --laps 3-3 --save
pace zones add --source lab --lt1-hr 140 --lt2-hr 165 --lt2-pace 4:10
pace zones accept <record-id> --only lt2
pace zones estimate --sport cycling          # critical power, HR-power line, drift (rides with power)
pace zones analyze <activity-id> --sport cycling --test cp --save
pace zones push --dry-run
pace zones push --sport cycling --dry-run     # HR floors into the CYCLING entry, CP as FTP with the power floors
pace load --weeks 8 --weeks-ahead 4
pace load --sport cycling --weeks 8          # hours, kJ and time below LT1, LT1 to CP, above CP
pace export
pace requests apply requests.json --dry-run
pace chart volume --metric hours
pace chart plan --past 14 --ahead 14
pace chart recovery --past 28
pace chart sleep --past 14
pace chart weight --past 60
pace chart intensity --past 56 --ahead 14
pace chart activity <activity-id>
pace chart intensity --sport cycling
pace chart power                             # best power by duration with the critical-power model
pace wellness sleep-range --days 14
pace workout calendar --ahead 14
```

To review which shoes are on many activities, avoid one `activity gear` call per activity (the rate limit is 10 calls a minute).
Run `pace gear list`, then `pace gear activities <uuid>` once per shoe, then `pace activity list` for the range: an activity in no shoe's list has no gear.
To change shoes, `gear link` the new one first, then `gear unlink` the old one.

Writes to Garmin require explicit user confirmation in the coaching skill; the CLI itself has no `--yes`.
The one exception is `pace requests apply`, where the athlete's press on the dashboard page is the confirmation.
A cold `pace zones estimate` takes up to about 4 minutes (the 40-call cap at 10 calls a minute); use a 10-minute shell timeout.
A cold `pace export` with the default recipe took a little over 4 minutes (its time budget is 8); use a 10-minute shell timeout there too.
`pace cache clear` does not clear `$PACE_HOME/fit/` (derived FIT data for the zones methods).
The diary, the plan and the zones records are local files under `$PACE_HOME` (the athlete folder's `.pace`, else `~/.pace`), not Garmin data; the confirmation rule covers Garmin writes only (`zones push` is the one zones command that writes to Garmin), and the coaching skill decides when to ask about local writes.

`pace chart` writes PNG charts (1200 x 675 px) to `$PACE_HOME/charts/` unless `--out` names a `.png` path; the envelope returns the path.
Output contract: `docs/CONTRACT.md`.

## Claude Code skills

The skills live in `pace/skills/` and ship in the wheel.
This repo's `.claude/skills` is a symlink to `../pace/skills`, so the skills load in Claude Code sessions started here.
`pace init` copies them into athlete folders; it never links them.
The `pace` skill loads when you talk about training or your Garmin data.

`/dash` is optional.
It applies the dashboard page's pending requests and settings and refreshes the dashboard, without a coach session.
It runs on Haiku in its own context and asks nothing, so it also works from a phone through Remote Control.
`/loop 1h /dash` (any interval) runs it on a schedule while the session stays open and the computer awake.
Each run costs a Haiku run, a short reply turn on the session's model and about 14 Garmin calls, even when nothing changed.
That reply turn reads the whole session on the session's model, so for a long loop start a fresh session on a small model (`claude --model haiku`) and run the loop there.

The coach lives in `pace/skills/pace/`: `SKILL.md` (always loaded) plus `reference.md`, `coaching.md` and `dashboard.md`, read when needed.
`/dash` lives in `pace/skills/dash/` and follows `dashboard.md`.
`tests/test_skill.py` keeps every `pace ...` command and flag in both in sync with `pace schema`.

## Cache and config

The data directory is the athlete folder's `.pace`, else `~/.pace`; `PACE_HOME` overrides it.
Responses are cached in `cache.db` there.
TTL for today's data is short (5 min wellness, 1 h training); yesterday 1 day; older 7 days.
`config.toml` in the same directory:

```toml
[cache_ttl_overrides]
"wellness.sleep" = 60
```

An override applies to today's TTL of one registry command (`<group>.<name>`); yesterday and older days keep their fixed 1-day / 7-day TTLs.
`profile show` is hand-written and its 7-day TTL is fixed, not overridable.

## Development

Install for development with uv:

```bash
uv sync
```

To put the working tree's `pace` on PATH, use a user-wide editable install pinned to the lock file:

```bash
uv export --format requirements-txt --no-hashes --no-emit-project > /tmp/pace-constraints.txt
uv tool install --python 3.14 --editable . -c /tmp/pace-constraints.txt
```

Without `--python 3.14` uv may pick a newer interpreter that some locked wheels do not support yet.

```bash
.venv/bin/python -m pytest -q
.venv/bin/python scripts/record_fixtures.py     # refresh tests/fixtures (needs login)
```

`scripts/record_fixtures.py` needs a Garmin login, so run it from inside an athlete folder or with `GARMINTOKENS` set.

`scripts/garmin_api_reference.py` is the upstream interactive demo, kept as a reference for method names and payload shapes.
It is not part of the dependency set: running it needs `readchar` installed by hand (`.venv/bin/pip install readchar`).
