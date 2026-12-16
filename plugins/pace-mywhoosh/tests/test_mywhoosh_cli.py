import getpass
import json
import sys
import time
from pathlib import Path

from mywhoosh_fakes import jwt, resp
from typer.testing import CliRunner

import pace.cli
from pace_mywhoosh import auth, cli
from pace_mywhoosh.cli import plugin

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))
from plugin_fakes import FakeEP, attached  # noqa: E402


def _one(stdout: str) -> dict:
    lines = [ln for ln in stdout.splitlines() if ln.strip()]
    assert len(lines) == 1, stdout
    return json.loads(lines[0])


def test_schema_lists_mywhoosh_commands() -> None:
    with attached(FakeEP("mywhoosh", lambda: plugin)):
        out = _one(CliRunner().invoke(pace.cli.app, ["schema", "mywhoosh"]).stdout)
    block = out["data"]["plugins"]["mywhoosh"]
    by_name = {c["name"]: c for c in out["data"]["commands"]}
    assert set(by_name) == {c["name"] for c in plugin.commands}
    for declared in plugin.commands:
        got = by_name[declared["name"]]
        assert got["plugin"] == "mywhoosh" and got["exportable"] is False
        for key in ("write", "local_write", "human_only"):
            assert got[key] == declared.get(key, False)
    assert block["notes"] == (Path(cli.__file__).parent / "notes.md").read_text(encoding="utf-8")
    assert by_name["mywhoosh login"]["human_only"] is True


def _ok(http) -> None:
    http.route("POST", auth.LOGIN_URL, resp(200, json={"Success": True, "AccessToken": jwt(int(time.time()) + 86400 * 15)}))


def test_login_prompts_on_stderr(monkeypatch, http) -> None:
    _ok(http)
    monkeypatch.delenv("MYWHOOSH_EMAIL", raising=False)
    monkeypatch.delenv("MYWHOOSH_PASSWORD", raising=False)
    monkeypatch.setattr(cli, "_prompt_email", lambda: (sys.stderr.write("email? "), "a@b.test")[1])
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": (sys.stderr.write(prompt), "pw")[1])
    with attached(FakeEP("mywhoosh", lambda: plugin)):
        result = CliRunner().invoke(pace.cli.app, ["mywhoosh", "login"])
    env = _one(result.stdout)
    assert env["ok"] is True and env["data"]["days_left"] > 14
    assert "email?" in result.stderr and "password" in result.stderr.lower()
    assert "pw" not in result.stdout and "a@b.test" not in result.stdout
    assert http.calls[0][2]["json"]["Username"] == "a@b.test"


def test_login_from_env_does_not_prompt(monkeypatch, http) -> None:
    _ok(http)
    monkeypatch.setenv("MYWHOOSH_EMAIL", "e@x.test")
    monkeypatch.setenv("MYWHOOSH_PASSWORD", "envpw")

    def boom(*_a, **_k):
        raise AssertionError("prompted")

    monkeypatch.setattr(cli, "_prompt_email", boom)
    monkeypatch.setattr(getpass, "getpass", boom)
    with attached(FakeEP("mywhoosh", lambda: plugin)):
        env = _one(CliRunner().invoke(pace.cli.app, ["mywhoosh", "login"]).stdout)
    assert env["ok"] is True
    assert http.calls[0][2]["json"]["Password"] == "envpw"


def test_status_and_logout_commands(http) -> None:
    _ok(http)
    auth.login("a@b.test", "pw")
    with attached(FakeEP("mywhoosh", lambda: plugin)):
        r = CliRunner()
        assert _one(r.invoke(pace.cli.app, ["mywhoosh", "status"]).stdout)["data"]["logged_in"] is True
        dry = _one(r.invoke(pace.cli.app, ["mywhoosh", "logout", "--dry-run"]).stdout)
        assert dry["data"]["dry_run"] is True and auth.status()["logged_in"]
        done = _one(r.invoke(pace.cli.app, ["mywhoosh", "logout"]).stdout)
        assert done["ok"] is True and not auth.status()["logged_in"]
