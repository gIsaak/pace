import json

import click
from typer.main import get_command
from typer.testing import CliRunner

from pace.cli import app
from pace.commands.schema import build_schema

runner = CliRunner()

EXEMPT = {"schema", "auth login"}  # login is human-only; schema describes itself


def _walk(cmd: click.Command, prefix: str = "") -> set[str]:
    if isinstance(cmd, click.Group):
        out = set()
        for name, sub in cmd.commands.items():
            out |= _walk(sub, f"{prefix}{name} ".strip() + " ")
        return out
    return {prefix.strip()}


def test_every_cli_command_is_in_schema() -> None:
    cli_cmds = _walk(get_command(app)) - EXEMPT
    schema_cmds = {c["name"] for c in build_schema(None)["commands"]}
    assert cli_cmds <= schema_cmds, cli_cmds - schema_cmds
    assert schema_cmds <= cli_cmds | EXEMPT, schema_cmds - cli_cmds


def test_schema_command_output_and_group_filter() -> None:
    res = runner.invoke(app, ["schema"])
    doc = json.loads(res.stdout)
    assert res.exit_code == 0 and doc["ok"] and doc["data"]["version"] == "2.0.0"
    assert doc["data"]["units"]["distance"] == "m"
    assert "bad_args" in doc["data"]["error_codes"]
    res = runner.invoke(app, ["schema", "wellness"])
    names = [c["name"] for c in json.loads(res.stdout)["data"]["commands"]]
    assert names and all(n.startswith("wellness ") for n in names)


def test_limits_exit_codes_and_notes_are_declared() -> None:
    """An agent plans a fan-out from these, so they must track the code, not literals."""
    from pace.factory import MAX_DAYS
    from pace.ratelimit import CONCURRENCY, limiter

    doc = build_schema(None)
    assert doc["limits"] == {"calls_per_minute": limiter.per_minute, "min_interval_s": 2,
                             "concurrency": CONCURRENCY, "max_days": MAX_DAYS,
                             "cold_cache_seconds_per_day": 6}
    assert doc["exit_codes"]["130"] == "aborted by user"
    assert "--help" in doc["global_flags"]
    assert any("default_fields" in n for n in doc["notes"])
    assert "-1/-2" in doc["units"]["sentinels"]


def test_dated_entries_expose_range_flags() -> None:
    sleep = next(c for c in build_schema(None)["commands"] if c["name"] == "wellness sleep")
    assert sleep["keyed"] == "date" and {"--from", "--to", "--days"} <= set(sleep["flags"])
    solar = next(c for c in build_schema(None)["commands"] if c["name"] == "device solar")
    assert solar["keyed"] == "id+date" and solar["args"] == ["DEVICE_ID"]


def test_unknown_group_is_bad_args() -> None:
    res = runner.invoke(app, ["schema", "nope"])
    assert res.exit_code == 2 and json.loads(res.stdout)["error"]["code"] == "bad_args"


def test_writes_and_dsl_in_schema() -> None:
    data = build_schema(None)
    assert data["workout_dsl"]["example"]["name"]
    assert set(data["writes"]) == {"dry_run", "result", "invalidation", "idempotency", "confirm"}
    assert "not idempotent" in data["writes"]["idempotency"]
    assert {"update", "link", "unlink"} <= set(data["writes"]["result"]["action"].split(" | "))
    assert {"activity_gear", "activity_effort", "hr_zones"} <= set(data["writes"]["result"]["resource"].split(" | "))
    assert "zones push --dry-run makes one live read" in data["writes"]["dry_run"]
    assert "link" in data["writes"]["idempotency"]
    assert "plan push skips unchanged pushed sessions" in data["writes"]["idempotency"]
    assert "results[].steps[]" in data["writes"]["result"]["batch"]
    assert "link" in data["groups"]["gear"] and "effort" in data["groups"]["activity"]
    writes = {c["name"] for c in data["commands"] if c.get("write")}
    assert writes == {"workout push", "workout schedule", "workout delete", "log weight add", "log weight delete",
                      "log hydration", "log bp add", "log bp delete", "activity effort", "activity upload",
                      "gear link", "gear unlink", "plan push", "plan unpush", "zones push", "requests apply"}
    assert "requests apply --dry-run makes its validation reads" in data["writes"]["dry_run"]
    assert "requests-applied.jsonl" in data["writes"]["idempotency"]
    for c in data["commands"]:
        if c.get("write"):
            assert "--dry-run" in c["flags"], c["name"]
    assert {"workout", "log"} <= set(data["groups"])


def test_required_flags_are_declared() -> None:
    """A required option is indistinguishable from an optional one in a flat flag list,
    so an agent needs it spelled out."""
    entries = {c["name"]: c for c in build_schema(None)["commands"]}
    assert entries["log weight delete"]["required_flags"] == ["--date"]
    assert entries["log bp delete"]["required_flags"] == ["--date"]
    assert entries["activity export-range"]["required_flags"] == ["--from"]
    for name, entry in entries.items():
        for flag in entry.get("required_flags", []):
            assert flag in entry["flags"], name
    assert any("required_flags" in n for n in build_schema(None)["notes"])


def test_retry_hints_warn_about_non_idempotent_writes() -> None:
    """`network` and `rate_limited` both say "retry once", which is only safe for reads."""
    from pace.envelope import HINTS
    for code in ("network", "rate_limited"):
        assert "verify with the matching read" in HINTS[code], code


def test_diary_in_schema() -> None:
    data = build_schema(None)
    entries = {c["name"]: c for c in data["commands"]}
    names = {"diary show", "diary set", "diary unset", "diary add", "diary remove", "diary set-due", "diary resolve"}
    assert names <= set(entries)
    for name in names:
        assert "write" not in entries[name], name
        assert bool(entries[name].get("local_write")) is (name != "diary show"), name
    assert entries["diary add"]["required_flags"] == ["--kind"]
    assert "Garmin" in data["writes"]["confirm"]
    assert data["diary"]["kinds"][-1] == "decision"
    assert "dashboard.url" in data["diary"]["profile_keys"]
    from pace import diary
    assert data["diary"]["checkin_weight_days_range"] == list(diary.WEIGHT_DAYS_RANGE) == [0, 90]
    assert data["diary"]["settings_keys"] == list(diary.SETTINGS_KEYS)
    assert data["diary"]["units_values"] == ["metric", "imperial"]
    assert data["diary"]["checkin_gear_default"] is False
    assert "diary" in data["groups"]
    res = runner.invoke(app, ["schema", "diary"])
    assert res.exit_code == 0
    assert {c["name"].split(" ")[0] for c in json.loads(res.stdout)["data"]["commands"]} == {"diary"}


def test_plan_in_schema() -> None:
    from pace.plan import (INTENSITIES, MODIFIED_TOLERANCE, PHASES, SESSION_FIELDS, SETTABLE_STATUSES, STATUSES,
                           WORKOUT_PREFIX)
    from pace.sports import PUSHABLE, SESSION_SPORTS, UNTRACKED
    data = build_schema(None)
    entries = {c["name"]: c for c in data["commands"]}
    names = {"plan new", "plan show", "plan meta", "plan block add", "plan block set", "plan block remove",
             "plan add", "plan set", "plan remove"}
    assert names <= set(entries)
    for name in names:
        assert "write" not in entries[name], name
        assert bool(entries[name].get("local_write")) is (name != "plan show"), name
    assert entries["plan new"]["required_flags"] == ["--name"]
    assert entries["plan block add"]["required_flags"] == ["--name", "--phase", "--start", "--end"]
    for entry in entries.values():
        for flag in entry.get("required_flags", []):
            assert flag in entry["flags"], entry["name"]
    assert "plan" in data["groups"]
    plan = data["plan"]
    assert plan["path"] == "$PACE_HOME/plan.json"
    assert plan["sports"] == SESSION_SPORTS and plan["pushable"] == PUSHABLE and plan["untracked"] == UNTRACKED
    assert plan["intensities"] == INTENSITIES and plan["statuses"] == STATUSES
    assert plan["settable_statuses"] == SETTABLE_STATUSES
    assert plan["derived_statuses"] == ["done", "modified", "missed", "unconfirmed", "rest"]
    assert plan["phases"] == PHASES and plan["session_fields"] == SESSION_FIELDS
    assert plan["modified_tolerance"] == MODIFIED_TOLERANCE and plan["workout_name_prefix"] == WORKOUT_PREFIX
    res = runner.invoke(app, ["schema", "plan"])
    assert res.exit_code == 0
    assert {c["name"].split(" ")[0] for c in json.loads(res.stdout)["data"]["commands"]} == {"plan"}


def test_load_is_week_keyed_and_noted() -> None:
    doc = build_schema("load")
    (entry,) = doc["commands"]
    assert entry["name"] == "load" and entry["keyed"] == "week"
    assert "--from" not in entry["flags"] and {"--weeks", "--weeks-ahead", "--sport"} <= set(entry["flags"])
    assert any("keyed week" in n for n in doc["notes"])


def test_chart_help_names_every_kind() -> None:
    from pace.charts import KINDS
    from pace.cli import app as cli_app

    (entry,) = build_schema("chart")["commands"]
    assert all(kind in entry["help"] for kind in KINDS)
    assert "14" in entry["help"] and "90" in entry["help"] and "56" in entry["help"]
    chart_help = next(c.help for c in cli_app.registered_commands if c.name == "chart")
    assert all(kind in chart_help for kind in KINDS)
    assert all(kind in build_schema(None)["groups"]["chart"] for kind in KINDS)


def test_zones_in_schema() -> None:
    from pace import fit, zones
    data = build_schema(None)
    entries = {c["name"]: c for c in data["commands"]}
    names = {"zones show", "zones estimate", "zones analyze", "zones test-workout", "zones add", "zones accept",
             "zones remove"}
    assert names <= set(entries)
    writes = {"zones estimate", "zones analyze", "zones add", "zones accept", "zones remove"}
    for name in names:
        assert "write" not in entries[name], name
        assert bool(entries[name].get("local_write")) is (name in writes), name
    assert entries["zones push"]["write"] is True and entries["zones push"]["flags"] == ["--dry-run", "--sport", "--only"]
    assert "local_write" not in entries["zones push"]
    assert entries["zones add"]["required_flags"] == ["--source"]
    assert entries["zones analyze"]["required_flags"] == ["--test"]
    assert "--save" in entries["zones analyze"]["help"] and "also stores a field-test record" in entries["zones analyze"]["help"]
    assert "--laps" in entries["zones analyze"]["flags"] and "race" in entries["zones analyze"]["help"]
    assert "--save also stores a full record" in entries["zones estimate"]["help"]
    assert "10-minute" in entries["zones estimate"]["help"]
    assert {"--weeks", "--max-calls", "--include-wrist", "--retry-h4", "--save", "--no-cache"} <= set(entries["zones estimate"]["flags"])
    assert "zones" in data["groups"] and "zones" in data["writes"]["confirm"]
    z = data["zones"]
    assert z["analyze_tests"] == [*z["tests"], "race"]
    assert z["rule"] == "lt-5z-v1" and z["lab_valid_days"] == 183 and z["sources"] == ["estimate", "field_test", "lab"]
    assert z["max_calls"]["default"] == 40 and "hard cap" in z["max_calls"]["rule"]
    assert z["due"]["estimate_every_days"] == zones.ESTIMATE_EVERY_DAYS and z["due"]["field_test_every_days"] == 84
    assert z["no_rr_reasons"] == list(fit.NO_RR_REASONS) and "fit_unreadable" in z["no_rr_reasons"]
    res = runner.invoke(app, ["schema", "zones"])
    assert res.exit_code == 0
    assert {c["name"].split(" ")[0] for c in json.loads(res.stdout)["data"]["commands"]} == {"zones"}


def test_every_and_span_flags_in_schema() -> None:
    cmds = {c["name"]: c for c in build_schema(None)["commands"]}
    assert "--every" in cmds["wellness sleep"]["flags"] and "--every" in cmds["training fitness-age"]["flags"]
    rp = cmds["training race-predictions"]
    assert rp["keyed"] == "date" and {"--from", "--to", "--days"} <= set(rp["flags"]) and "--every" not in rp["flags"]
    lt = cmds["training lactate-threshold"]
    assert lt["keyed"] == "date" and set(lt["flags"]) == {"--from", "--to", "--days", "--raw", "--no-cache"}
    assert "--rows" in cmds["load"]["flags"]


def test_exportable_flags_and_export_block() -> None:
    doc = build_schema(None)
    cmds = {c["name"]: c for c in doc["commands"]}
    assert all(isinstance(c["exportable"], bool) for c in cmds.values())
    assert cmds["training fitness-age"]["exportable"] and cmds["load"]["exportable"]
    assert not cmds["gear link"]["exportable"] and not cmds["diary show"]["exportable"]
    assert not any(c["exportable"] for c in cmds.values() if c.get("write") or c.get("local_write"))
    assert doc["export"]["max_calls_default"] == 60 and "--no-cache" in doc["export"]["refused_flags"]


def test_exportable_static_names_exist() -> None:
    from pace.commands.schema import EXPORTABLE_STATIC
    assert EXPORTABLE_STATIC <= {c["name"] for c in build_schema(None)["commands"]}


def test_zones_sport_in_schema() -> None:
    data = build_schema(None)
    entries = {c["name"]: c for c in data["commands"]}
    for name in ("zones show", "zones estimate", "zones analyze", "zones test-workout", "zones add", "zones accept",
                 "zones remove"):
        assert "--sport" in entries[name]["flags"] and "--sport cycling" in entries[name]["help"], name
    assert {"--lt1-power", "--lt2-power", "--w-prime"} <= set(entries["zones add"]["flags"])
    z = data["zones"]
    assert z["sports"] == ["running", "cycling"] and z["path"] == "$PACE_HOME/zones.json"
    assert z["cycling"]["path"] == "$PACE_HOME/zones-cycling.json" and z["cycling"]["power_rule"] == "coggan-7z-v1"
    assert z["cycling"]["tests"] == ["drift", "cp"] and z["cycling"]["analyze_tests"] == ["drift", "cp", "race"]
    assert z["cycling"]["lt1_proxy_fraction"] == 0.70


def test_activity_upload_entry() -> None:
    data = build_schema(None)
    entry = {c["name"]: c for c in data["commands"]}["activity upload"]
    assert entry["write"] is True and entry["args"] == ["FILE"]
    assert entry["flags"] == ["--name", "--type", "--dry-run"]
    result = data["writes"]["result"]
    assert "activity" in result["resource"].split(" | ") and "noop" in result["action"]
    assert "activity upload" in data["writes"]["dry_run"] and "activity upload" in data["writes"]["idempotency"]


def test_writes_texts_cover_plugins() -> None:
    writes = build_schema(None)["writes"]
    assert "plugin" in writes["confirm"] and "plugin" in writes["dry_run"]
