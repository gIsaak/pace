"""Drift tests: the coaching skill must match `pace schema` as built."""

import json
import os
import re
from pathlib import Path

from pace.commands.schema import build_schema
from pace.diary import PROFILE_KEYS, WEIGHT_DAYS_DEFAULT
from pace.workout import build_workout

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "pace" / "skills" / "pace"
SKILL = SKILL_DIR / "SKILL.md"
REF = SKILL_DIR / "reference.md"
COACHING = SKILL_DIR / "coaching.md"
DASHBOARD = SKILL_DIR / "dashboard.md"
FILES = (SKILL, REF, COACHING, DASHBOARD)
DASH = ROOT / "pace" / "skills" / "dash" / "SKILL.md"
DASH_TOOLS = ["Bash(pace diary show *)", "Bash(pace diary set checkin.weight_days *)",
              "Bash(pace diary set checkin.gear *)", "Bash(pace diary set units *)",
              "Bash(pace requests apply *)", "Bash(pace export *)", "Bash(jq -c *)",
              "Read", "Artifact", "ArtifactData"]

DESCRIPTION = (
    "Use when the user talks about their running, cycling or other training, their Garmin data (runs, rides, sleep, "
    "resting HR, weight, recovery), a training plan, thresholds or zones, how a workout went, or wants "
    "coaching, a check-in, a chart, or a workout on their watch. Drives the `pace` CLI and keeps the "
    "athlete diary, training plan and zones."
)

# Spans that are not schema commands: `pace schema` describes itself, login is human-only.
ALLOWED = {"schema": set(), "auth login": set()}
FLAG_RE = re.compile(r"--[a-z][a-z0-9-]*")
SPAN_RE = re.compile(r"`(pace [^`\n]*)`")


def _schema() -> dict:
    return build_schema(None)


def _commands() -> dict[str, dict]:
    return {c["name"]: c for c in _schema()["commands"]}


def _section(text: str, heading: str) -> str:
    start = text.index(f"\n{heading}\n")
    rest = text[start + len(heading) + 2:]
    end = re.search(r"^## ", rest, re.MULTILINE)
    return rest[: end.start()] if end else rest


def _spans(text: str) -> list[str]:
    """Inline `pace ...` spans plus `pace ...` lines inside fenced or indented code blocks."""
    spans = SPAN_RE.findall(text)
    in_fence = False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        stripped = line.strip()
        if (in_fence or line.startswith("    ")) and stripped.startswith("pace "):
            spans.append(stripped)
    return spans


def _head(span: str) -> list[str]:
    """Tokens after `pace`, up to a bare `--` (end of options): what follows is free text."""
    tokens = span.split()[1:]
    return tokens[: tokens.index("--")] if "--" in tokens else tokens


def _resolve(span: str, names: set[str]) -> str | None:
    tokens = _head(span)
    for n in range(len(tokens), 0, -1):
        cand = " ".join(tokens[:n])
        if cand in names or cand in ALLOWED:
            return cand
    return None


def _mentions(text: str, name: str) -> bool:
    return re.search(r"`pace " + re.escape(name) + r"(?=[ `])", text) is not None


def test_files_exist_ascii_frontmatter() -> None:
    for p in (*FILES, DASH):
        text = p.read_text(encoding="utf-8")
        assert text.isascii(), f"{p.name} has non-ASCII: {[c for c in text if not c.isascii()][:5]}"
    skill = SKILL.read_text()
    assert skill.startswith(f"---\nname: pace\ndescription: {DESCRIPTION}\n---\n")


def test_every_group_and_command_in_reference() -> None:
    ref = REF.read_text()
    for group in _schema()["groups"]:
        assert f"| {group} |" in ref or _mentions(ref, group), group
    for name in _commands():
        assert _mentions(ref, name), name


def _span_errors(span: str, cmds: dict[str, dict]) -> list[str]:
    """Problems with one span: unknown command, or a flag the resolved command does not take.

    Only the command's own `flags` (plus --help) count: `global_flags` describes the root and the
    shaping flags, which every command that takes them already lists.
    """
    tokens = span.split()
    groups = {n.split()[0] for n in cmds}
    if len(tokens) == 3 and tokens[1] in groups and tokens[2] == "--help":
        return []
    name = _resolve(span, set(cmds))
    if name is None:
        return [f"unknown command in `{span}`"]
    allowed = (ALLOWED[name] if name in ALLOWED else set(cmds[name]["flags"])) | {"--help"}
    return [f"{flag} not a flag of `pace {name}` in `{span}`"
            for flag in FLAG_RE.findall(" ".join(_head(span))) if flag not in allowed]


def test_pace_spans_resolve() -> None:
    cmds = _commands()
    assert not (ALLOWED.keys() & cmds.keys()), "allowlisted command now in the schema: drop it from ALLOWED"
    bad = [f"{p.parent.name}/{p.name}: {e}" for p in (*FILES, DASH) for span in _spans(p.read_text()) for e in _span_errors(span, cmds)]
    assert not bad, "\n".join(bad)


def test_span_checker_catches_drift() -> None:
    cmds = _commands()
    names = set(cmds)
    assert _resolve("pace diary set-due 4 --clear", names) == "diary set-due"
    assert _resolve("pace diary set checkin.last now", names) == "diary set"
    assert _resolve("pace plan block add --name x", names) == "plan block add"
    assert _resolve("pace diary renamed", names) is None
    assert _resolve("pace -- diary set", names) is None
    must_fail = ["pace diary show --from x", "pace diary show --sinse x", "pace plan status --fields all",
                 "pace diary renamed", "pace zones push --force"]
    for span in must_fail:
        assert _span_errors(span, cmds), span
    must_pass = ["pace diary show --since x --kind feedback", "pace diary add --kind note -- --from text",
                 "pace plan --help", "pace zones push --dry-run", "pace activity list --days 7 --fields all"]
    for span in must_pass:
        assert not _span_errors(span, cmds), span


def test_writes_section_complete() -> None:
    writes = _section(SKILL.read_text(), "## Writes")
    missing = [n for n, c in _commands().items()
               if not c.get("plugin") and (c.get("write") or c.get("local_write")) and not _mentions(writes, n)]
    assert not missing, missing


def test_skill_mentions_plugins() -> None:
    skill = SKILL.read_text()
    before = skill.split("\n## Presenting data\n", 1)[0]
    for phrase in ('`"plugin"`', "`pace schema <name>`", "human_only", "never relax", "the loaded extensions"):
        assert phrase in before, phrase
    first = next(ln for ln in _section(skill, "## Writes").splitlines() if ln.strip())
    assert "plugin" in first


def test_auth_required_rules_scoped() -> None:
    """Garmin's auth_required stops the session; a plugin's only drops that plugin, and the session goes on."""
    skill = SKILL.read_text()
    [start_rule] = [ln for ln in _section(skill, "## Session start").splitlines() if "auth_required" in ln]
    [error_rule] = [ln for ln in _section(skill, "## Data access").splitlines() if ln.startswith("- `auth_required`")]
    assert "Garmin" in start_rule and "Garmin" in error_rule
    [plugin_rule] = [ln for ln in skill.splitlines() if "plugin command's `auth_required`" in ln]
    assert "carry on without that plugin" in plugin_rule


def test_session_start_spans() -> None:
    skill = SKILL.read_text()
    start = _section(skill, "## Session start")
    for cmd in ("pace auth status", "pace diary show", "pace plan status"):
        assert f"`{cmd}" in start or f"    {cmd}" in start, cmd
    assert "pace diary set checkin.last now" in _section(skill, "## Full check-in")


def test_constants_match() -> None:
    skill = SKILL.read_text()
    intake = _section(skill, "## Intake")
    line = next(ln for ln in intake.splitlines() if ln.startswith("Profile keys:"))
    listed = re.findall(r"`([a-z_.]+)`", line)
    assert listed == [k for k in PROFILE_KEYS if k not in ("checkin.last", "dashboard.url")]
    defaults = re.findall(r"`checkin\.weight_days`[^\n]*?default (\d+)", skill)
    assert defaults and {int(d) for d in defaults} == {WEIGHT_DAYS_DEFAULT}
    assert _schema()["diary"]["checkin_weight_days_default"] == WEIGHT_DAYS_DEFAULT


GRADES = ("strong", "moderate", "weak/expert opinion")


def _coaching_sections() -> list[tuple[str, str]]:
    text = COACHING.read_text()
    parts = re.split(r"^## (.+)$", text, flags=re.MULTILINE)
    return list(zip(parts[1::2], parts[2::2], strict=True))


def test_coaching_sections() -> None:
    sections = _coaching_sections()
    titles = [t for t, _ in sections]
    assert "Thresholds and zones" in titles and len(sections) >= 10, titles
    for title, body in sections:
        lines = body.splitlines()
        evidence = [ln for ln in lines if ln.startswith("Evidence: ")]
        assert evidence, f"{title}: no Evidence line"
        for ln in evidence:
            assert any(g in ln for g in GRADES), f"{title}: {ln}"
        heads = [i for i, ln in enumerate(lines) if ln.startswith("Sources:")]
        assert heads, f"{title}: no Sources"
        for i in heads:
            if lines[i] == "Sources: none verified":
                continue
            assert lines[i] == "Sources:", f"{title}: {lines[i]}"
            items = []
            for ln in lines[i + 1:]:
                if not ln.startswith("- "):
                    break
                items.append(ln)
            assert items, f"{title}: empty Sources list"
            for ln in items:
                assert re.search(r"https://\S+", ln), f"{title}: no DOI/URL: {ln}"
                assert ln.endswith(("(full text)", "(abstract)")), f"{title}: no marker: {ln}"


def test_skill_md_size() -> None:
    assert len(SKILL.read_text().splitlines()) <= 250


def test_settings_rules() -> None:
    skill = SKILL.read_text()
    flat = " ".join(skill.split())
    assert "0 means never ask" in flat
    start = _section(skill, "## Session start")
    assert "`checkin.gear`" in start and "pace activity gear" in start
    assert "measurementSystem" in _section(skill, "## Settings")
    assert "untrusted" in " ".join(_section(skill, "## Settings").split())
    assert "never gaps" in " ".join(_section(skill, "## Intake").split())
    writes = " ".join(_section(skill, "## Writes").split())
    assert "pace gear link" in writes and "naming the shoe" in writes
    dash = (SKILL.parent / "dashboard.md").read_text()
    assert "data/settings-pending" in dash and "data/settings-current" in dash
    assert "deletes" in dash


def test_dashboard_uses_export() -> None:
    dash = DASHBOARD.read_text()
    assert "pace export" in dash and "pace load --export" not in dash
    assert "## Add a view" in dash and "bolted on" not in dash
    assert "dash.loader" in dash and "pace export --check" in dash


def test_requests_flow() -> None:
    dash = DASHBOARD.read_text()
    flow = " ".join(_section(dash, "## Requests").split())
    assert "data/requests/pending" in flow and "pace requests apply" in flow and "pinned" in flow
    assert "pace requests apply" in " ".join(_section(dash, "## Unattended runs").split())
    skill = SKILL.read_text()
    writes = " ".join(_section(skill, "## Writes").split())
    assert "`pace requests apply`" in writes and "press" in writes
    assert "dashboard.md, Requests" in " ".join(_section(skill, "## Session start").split())


def _frontmatter(text: str) -> dict[str, str | list[str]]:
    """Flat YAML frontmatter: `key: value` lines and `key:` followed by `  - item` lines."""
    assert text.startswith("---\n"), "no frontmatter"
    head = text[4:text.index("\n---\n")]
    fm: dict[str, str | list[str]] = {}
    key = ""
    for line in head.splitlines():
        if line.startswith("  - "):
            items = fm[key]
            assert isinstance(items, list), f"{key}: list item under a scalar"
            items.append(line[4:])
        else:
            key, _, value = line.partition(":")
            fm[key] = value.strip() or []
    return fm


def _body_lines(text: str) -> list[str]:
    """The lines after the closing `---` of the frontmatter (one sentence per line)."""
    return text.split("\n---\n", 1)[1].splitlines()


def _line_with(lines: list[str], *words: str) -> str:
    """The first line holding every word; fails the test when there is none."""
    hit = next((ln for ln in lines if all(w in ln for w in words)), None)
    assert hit is not None, f"no line with {words}"
    return hit


def test_dash_frontmatter() -> None:
    fm = _frontmatter(DASH.read_text())
    assert fm["name"] == "dash"
    assert fm["context"] == "fork" and fm["background"] == "false" and fm["model"] == "haiku"
    assert fm["allowed-tools"] == DASH_TOOLS
    assert "disable-model-invocation" not in fm
    assert "/dash" in fm["description"]
    assert ": " not in fm["description"] and " #" not in fm["description"], "breaks YAML"


def test_dash_tools_resolve() -> None:
    names = set(_commands())
    for tool in DASH_TOOLS:
        if tool.startswith("Bash(pace "):
            assert _resolve(tool[5:-3], names), tool


def test_dash_flow() -> None:
    text = DASH.read_text()
    lines = _body_lines(text)
    flat = " ".join(" ".join(lines).split())
    for heading in ("## Requests", "## Settings", "## Refresh"):
        assert heading in DASHBOARD.read_text() and f"dashboard.md, {heading[3:]}" in flat, heading
    apply_at = lines.index(_line_with(lines, "pace requests apply -"))
    assert apply_at < lines.index(_line_with(lines, "pace export"))
    deletes = _line_with(lines, "delete", "`applied`")
    assert "`refused`" in deletes and "`failed`" in deletes and "no `id`" in deletes
    conflict = _line_with(lines, "conflict", "settings-pending")
    assert "drop it" in conflict and "3 tries" in conflict
    assert "skip" in _line_with(lines, "export fails")
    assert "Generated" in _line_with(lines, "jq -c")
    assert "5-minute timeout" in _line_with(lines, "pace requests apply -")
    assert "whole dashboard" in _line_with(lines, "Artifact `delete`", "`path`")
    assert "keep `settings-pending`" in _line_with(lines, "`pace diary set` call fails")
    assert "letters, digits, spaces and `. : + _ -`" in _line_with(lines, "`shoe.set`", "`weight.add`")
    for phrase in ("pinned", "nothing pending go on to step 4", "this file wins", "verbatim", "page check",
                   "never ask", "auth_required", "0-90", "single-quoted", "never Read the bundle",
                   "Do not read `../pace/SKILL.md`"):
        assert phrase in flat, phrase
    assert len(text.splitlines()) <= 70


def test_frontmatter_parser() -> None:
    fm = _frontmatter("---\nname: x\nallowed-tools:\n  - Read\n  - Bash(pace export *)\nmodel: haiku\n---\nbody\n")
    assert fm == {"name": "x", "allowed-tools": ["Read", "Bash(pace export *)"], "model": "haiku"}


def test_dash_documented() -> None:
    readme = " ".join((ROOT / "README.md").read_text().split())
    assert "/dash" in readme and "/loop" in readme and "optional" in readme
    assert "/dash" in " ".join(_section(DASHBOARD.read_text(), "## Unattended runs").split())
    assert "pace requests apply -" in _section(DASHBOARD.read_text(), "## Requests")
    assert "`delete` without `path` deletes the whole dashboard" in _section(DASHBOARD.read_text(), "## Refresh")


def test_readme_gets_a_new_person_started():
    text = (ROOT / "README.md").read_text()
    for phrase in ("uv tool install --python 3.14 git+https://github.com/gIsaak/pace", "pace init ~/training",
                   "pace init ~/training --adopt", "uv tool upgrade pace-cli", "Linux, macOS or WSL", "GARMINTOKENS"):
        assert phrase in text, phrase


def test_repo_skills_link_to_the_package():
    link = ROOT / ".claude" / "skills"
    assert link.is_symlink() and os.readlink(link) == "../pace/skills"
    assert (link / "pace" / "SKILL.md").is_file() and (link / "dash" / "SKILL.md").is_file()


def test_template_starts_the_coach_except_for_dash():
    text = (ROOT / "pace" / "templates" / "athlete-claude.md").read_text()
    assert "invoke the `pace` skill and follow its Session start" in text and "`/dash`" in text


# Device brand names as whole words: a bare "polar" matches "polarized", "venu" matches "venue".
ATHLETE_FACTS = re.compile(r"(?i)\b(forerunner|fenix|epix|vivoactive|venu|instinct|enduro|coros|polar|suunto)\b|"
                           r"this athlete|their ramp|2026-09-09")
REPO = "https://github.com/gIsaak/pace/blob/master/"


def test_skills_hold_no_athlete_facts():
    for f in sorted((ROOT / "pace" / "skills").rglob("*.md")):
        # A source line may name a device in a study title or a manual URL; that is a citation, not an athlete fact.
        hits = [ln for ln in f.read_text().splitlines()
                if ATHLETE_FACTS.search(ln) and not (ln.startswith("- ") and "https://" in ln)]
        assert not hits, (f.name, hits)


def test_athlete_facts_pattern():
    for text in ("a Forerunner 55", "Polar H10 strap", "on this athlete", "their ramp", "2026-09-09 ramp"):
        assert ATHLETE_FACTS.search(text), text
    for text in ("polarized and pyramidal", "the race venue", "instinctive", "Endurance score"):
        assert not ATHLETE_FACTS.search(text), text


def test_skills_need_no_repo_files():
    for f in sorted((ROOT / "pace" / "skills").rglob("*.md")):
        for ln in f.read_text().splitlines():
            assert "CONTRACT.md" not in ln.replace(REPO + "docs/CONTRACT.md", ""), (f.name, ln)
            assert "docs/superpowers" not in ln.replace(REPO + "docs/superpowers", ""), (f.name, ln)


def test_repo_links_point_at_files():
    for f in sorted((ROOT / "pace" / "skills").rglob("*.md")):
        for url in re.findall(re.escape(REPO) + r"(\S+)", f.read_text()):
            path = url.split("#")[0].rstrip(".,;)`")
            assert (ROOT / path).is_file(), (f.name, path)


def test_session_start_is_folder_aware():
    lines = SKILL.read_text().splitlines()
    assert _line_with(lines, "cd <folder> && pace auth login")
    assert _line_with(lines, "skills_current", "pace init", "next session")
    assert _line_with(lines, "`folder` is null", "athlete folder")
    assert _line_with(lines, "--adopt", "never")
    assert _line_with(lines, "pace init", "`notes`")
    assert _line_with(lines, "did not finish", "message", "pace init <folder> --adopt", "stop")


def test_every_login_instruction_names_the_folder():
    # every skill line telling the user to run `pace auth login` also names the folder or the error's hint
    for f in sorted((ROOT / "pace" / "skills").rglob("*.md")):
        for ln in f.read_text().splitlines():
            if "auth login" in ln and "run" in ln:
                assert "<folder>" in ln or "hint" in ln, (f.name, ln)


def test_intake_asks_for_devices():
    assert _line_with(SKILL.read_text().splitlines(), "pace device list", "devices", "chest strap")


def test_dashboard_bundle_path_comes_from_export():
    text = DASHBOARD.read_text()
    assert "${PACE_HOME" not in text and "$HOME/.pace" not in text


def test_lt1_test_choice_follows_the_methods_doc():
    # zones methods doc 9a and 14.8: with a strap and alpha1 usable, F3 first, then one F1 at the ramp's LT1 HR;
    # with no strap, or alpha1 marked unreliable, F1 alone
    for f in (SKILL, COACHING):
        text = f.read_text()
        _line_with(text.splitlines(), "F3", "first", "F1", "at the ramp's LT1 HR", "no chest strap",
                   "marked unreliable", "alone", "evidence grade")
        assert "offer F1 or" not in text, f.name


def test_session_start_asks_about_the_folder_before_login_and_intake():
    # folder null + empty diary (a repo session after --adopt, a new user outside a folder): the folder question
    # replaces the login message, which would otherwise log into the default store; Intake comes after both
    lines = _section(SKILL.read_text(), "## Session start").splitlines()
    folder = lines.index(_line_with(lines, "`folder` is null", "diary is empty", "athlete folder"))
    login = lines.index(_line_with(lines, "cd <folder> && pace auth login"))
    intake = lines.index(_line_with(lines, "Empty data is normal", "Intake"))
    assert folder < login < intake, (folder, login, intake)
    assert "in place of the login message" in lines[folder]


def test_skill_mentions_push_destinations():
    text = SKILL.read_text()
    assert "pushed_to" in text and "moves_from" in text
    assert len(text.splitlines()) <= 250
    assert "pace mywhoosh" not in text


def test_plugin_session_start_steps_run_before_plan_status() -> None:
    # a ride synced by a plugin must be on Garmin before the activity review reads `plan status`
    lines = _section(SKILL.read_text(), "## Session start").splitlines()
    plugin = lines.index(_line_with(lines, "each loaded plugin's Session start steps"))
    status = next(i for i, ln in enumerate(lines) if "pace plan status --from" in ln)
    assert plugin < status, (plugin, status)
    # without Garmin tokens the login message comes first: a plugin's sync would only hit Garmin's auth_required
    assert "unless `pace auth status` says no tokens" in lines[plugin]


def test_missed_ride_prefers_plugin_sync_over_upload() -> None:
    [rule] = [ln for ln in _section(SKILL.read_text(), "## Full check-in").splitlines()
              if "rode it indoors" in ln]
    assert rule.index("use its sync") < rule.index("pace activity upload")


def test_stale_rule_repushes_where_it_is() -> None:
    text = SKILL.read_text()
    [rule] = [ln for ln in text.splitlines() if ln.startswith("A changed pushed session becomes `stale`")]
    assert "pushed_to" in rule and "pace plan push ID" in rule and "plugin" in rule
    assert len(text.splitlines()) <= 250 and "pace mywhoosh" not in text


def test_reference_plan_remove_and_unpush_wording() -> None:
    rows = {ln.split("|")[2].strip(): ln for ln in REF.read_text().splitlines() if ln.startswith("| plan |")}
    assert "any pushed session" in rows["`pace plan remove`"]
    assert "--forget" in rows["`pace plan unpush`"] and "plugin" in rows["`pace plan unpush`"]


def test_reference_workout_examples_build() -> None:
    blocks = [json.loads(b) for b in re.findall(r"```json\n(.*?)\n```", REF.read_text(), re.DOTALL)]
    workouts = [b for b in blocks if "steps" in b]
    assert {w["sport"] for w in workouts} >= {"running", "strength"}
    for w in workouts:
        build_workout(w)

