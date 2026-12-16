# pace-mywhoosh

A pace plugin for MyWhoosh, the indoor cycling app.
It does three things:

- pushes cycling sessions from the plan to MyWhoosh as custom workouts, with a calendar entry on the session's day;
- copies MyWhoosh rides to Garmin Connect, and frees the workout slot of each ride that is done;
- keeps the MyWhoosh FTP and weight in line with pace.

The plan records where each pushed session is (`pushed_to` in `pace plan show`), so a session is never on Garmin and MyWhoosh at once.

## Install

Install it together with pace, as `docs/PLUGINS.md` shows for a first-party plugin:

```bash
uv tool install --python 3.14 git+https://github.com/gIsaak/pace \
  --with "pace-mywhoosh @ git+https://github.com/gIsaak/pace#subdirectory=plugins/pace-mywhoosh"
```

To develop, run `uv sync --all-packages` from the repo root.

## Setup

Log in from the athlete folder, in your own terminal (it asks for a password):

```bash
cd <athlete folder> && pace mywhoosh login
```

Set `MYWHOOSH_EMAIL` and `MYWHOOSH_PASSWORD` to skip the prompts.
The first login from a new folder makes MyWhoosh send an email to approve a new "Android device".
Approve it, then run the login again.
If MyWhoosh says you are already logged in, close the MyWhoosh app, wait a few minutes and try again.

The token lasts about 15 days and is never renewed by itself.
`pace mywhoosh status` shows the days left and sets `renew_soon` when under 3 remain.
The token and a random device id are kept in `.pace/plugins/mywhoosh/secrets/` in the athlete folder, next to a `.gitignore` of `*`.

## Commands

| Command | What it does |
|---|---|
| `pace mywhoosh login` | Log in (human only). |
| `pace mywhoosh status` | Token state and expiry. No network call. |
| `pace mywhoosh logout [--dry-run]` | Delete the stored token. The device id stays. |
| `pace mywhoosh push ID... [--dry-run] [--force]` | Push sessions. A stale session, or one whose FTP changed, is re-pushed. |
| `pace mywhoosh unpush ID... [--dry-run]` | Remove the workout and calendar entry. |
| `pace mywhoosh sync [--since DATE] [--dry-run]` | Copy new rides to Garmin, then free used workout slots. |
| `pace mywhoosh profile show` | MyWhoosh FTP and weight against pace's, and the sessions to re-push. |
| `pace mywhoosh profile set [--ftp W] [--weight KG] [--dry-run]` | Write FTP and weight to MyWhoosh. |

Every write has `--dry-run`, which sends nothing.
Watts in a pushed workout are the planned watts: they are converted to a share of the MyWhoosh FTP at push time, so after an FTP change the sessions in `repush` are pushed again.
Moving a session between Garmin and MyWhoosh is an unpush plus a push; the push dry run shows `moves_from`.
`pace plan unpush ID --forget` clears a session whose plugin is gone, and leaves the MyWhoosh workout behind.

The coach reads `notes.md` through `pace schema mywhoosh`.

## Limits

- MyWhoosh has no public API. This plugin uses the app's own, which can change or stop working without notice.
- A free account holds 10 custom workouts. A pushed session uses a slot until its ride is synced or its day has passed.
- MyWhoosh cannot target heart rate or pace: such steps become free-ride steps with an on-screen message. An open step (lap button) is refused.
- Rides are uploaded to Garmin as they are, with no repair of the FIT file.
- Only `profile set` writes the MyWhoosh profile.

## Attribution

The API calls were worked out with reference to [derbauer97/mywhoosh-mcp](https://github.com/derbauer97/mywhoosh-mcp) (MIT, Copyright (c) 2026 derbauer97). A file that ports code from it carries its notice at the top; GPL and AGPL projects are never copied.
