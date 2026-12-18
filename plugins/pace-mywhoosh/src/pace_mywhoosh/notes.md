# mywhoosh

MyWhoosh is the indoor destination.
This plugin pushes cycling sessions to MyWhoosh, copies MyWhoosh rides to Garmin Connect, and keeps the MyWhoosh FTP and weight in line with pace.
It uses MyWhoosh's unofficial API, so a call can fail without warning.

## Rules

- Every write below needs a dry run shown and an explicit yes first. These notes never relax that.
- `pace mywhoosh login` is `human_only`. Never run it. When a command returns `auth_required`, give the athlete the hint (it names the command and the folder) and go on without MyWhoosh for the session.
- `pace mywhoosh sync` (its dry run too), `push` and `unpush` poll MyWhoosh and can take minutes: give each a 10-minute timeout.
- Only cycling sessions with a workout can be pushed. An open step (lap button) is refused: offer to give it a duration.

## Planning a ride

- Ask whether the ride is indoor or outdoor. Outdoor goes to the watch or bike computer with `pace plan push`. Indoor goes to MyWhoosh with `pace mywhoosh push ID... --dry-run`, then the same without `--dry-run` on the yes.
- `pushed_to` in `plan show` and `plan status` says where a session is: `garmin`, `mywhoosh` or null.
- Push only the next few days. MyWhoosh has a small number of free workout slots (10); the dry run shows how many are free (`free_slots`). When none is free, offer to unpush a session or wait for `sync` to free the ones already ridden.
- A stale session (changed after the push) is re-pushed to where it already is: `pace mywhoosh push ID` for a MyWhoosh one.
- `pace mywhoosh unpush ID... --dry-run`, then on the yes without it, removes the workout and the calendar entry. Past sessions are refused.
- After a push or unpush, record it in the diary as for a Garmin push.

## Moving a ride

When the weather changes the plan, the session moves between destinations.
A move is an unpush where the session is, then a push to the other one.
- Run both dry runs (`pace plan unpush ID --dry-run` and `pace mywhoosh push ID --dry-run`, or `pace mywhoosh unpush ID --dry-run` and `pace plan push ID --dry-run`). The push dry run carries `moves_from` and does not refuse the session.
- Show them as one move and ask one yes. Then unpush, then push. A real push refuses a session on the other destination, so the order matters.
- If the push fails after the unpush, the session is `planned` and on neither destination. Say so and offer to retry.

## Session start

Every session, before the coach's `pace plan status`, so a ride done on MyWhoosh is on Garmin for the activity review:
1. `pace mywhoosh status`. Warn when `renew_soon` is true (the login ends in under 3 days) and ask the athlete to log in again; when it is not logged in, ask for the login and skip the rest. In both cases relay the `hint` from `status` as it is: it names the folder to run the login from.
2. `pace mywhoosh sync --dry-run`. Ask only when a ride has outcome `would_upload` (missing from Garmin); otherwise say nothing about the sync and go on. The sync also runs the `cleanup` (it deletes used workouts from MyWhoosh), so show those rides and the `cleanup` together and ask one yes for both; then run `pace mywhoosh sync` and go on.
A `failed` or `unsyncable` ride: name it once, with its error, and go on. A top-level `error` or a failed command: as in Rules (relay the hint on `auth_required`), and go on without MyWhoosh.
On a no, or in an unattended run, go on without the sync: a planned ride listed as `would_upload` or `failed` is then not `missed`; say it was ridden on MyWhoosh and is not on Garmin yet. A declined sync is not offered again in the same session.

## Check-in

When the plugin is loaded, run this at the check-in:
1. `pace mywhoosh profile show`: MyWhoosh FTP and weight against pace's, each with `in_sync`, and `repush`. Show `pace.weight_date` next to the weight, so an old weigh-in can be rejected.

Show the profile drift and the `repush` sessions together, with what the Session start dry run left for later (`would_skip` rides, `cleanup`) when no sync was asked there.
The watts of a `repush` session stay as planned; only MyWhoosh's stored fractions change.
Ask one yes for all of it, then run in this order:
1. `pace mywhoosh profile set --ftp W --weight KG` with the values `profile show` displayed (leave out an option that was in sync), never the no-option form: a weigh-in landing in between must not be written unseen. The drift shown by `profile show` is its preview, so there is no second dry run after the yes. It returns the `repush` list again. Run it only with the MyWhoosh app closed (not riding): it writes the whole player record back, and an app write in between would be reverted. An `internal` error saying MyWhoosh changed the values back means the app is open: ask the athlete to close it, then run it again.
2. `pace mywhoosh sync`, only when the Session start dry run left `would_skip` rides or `cleanup` and no sync was asked there (`--since DATE` to look further back than the default window).
3. Then re-push the `repush` ids with `pace mywhoosh push ID...`. No `--force` is needed.

Sync reports per ride `uploaded`, `noop` (Garmin has it already), `failed` or `unsyncable`, plus `cleanup` and `warnings`.
A top-level `error` with `auth_required` means the login ended and the rides not reached were left untouched: pass on the hint.
A `failed` ride is tried again at the next sync. Tell the athlete about an `unsyncable` one once.
`profile set` is the only command that writes the MyWhoosh profile.
A ride that is `unsyncable` can be tried again with `pace mywhoosh sync --since DATE` (its start inside the window); tell the athlete first.

## Plugin gone

If the plugin is not installed (or fails to load) and sessions still point to MyWhoosh, `pace plan unpush ID --forget` clears them locally.
Run it only on the athlete's explicit decision, after saying that the MyWhoosh workout and calendar entry stay behind.
