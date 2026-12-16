import json
import os
import shlex
import stat
import time

import pytest
from mywhoosh_fakes import jwt, resp

from pace import config
from pace.envelope import PaceError
from pace_mywhoosh import auth, data_dir, login_hint

LOGIN = auth.LOGIN_URL
PASSWORD = "hunter2-pw"


def _ok(http, days: float = 15.0, user_id: str = "u1") -> int:
    exp = int(time.time() + days * 86400)
    http.route("POST", LOGIN, resp(200, json={"Success": True, "LoginType": 1, "AccessToken": jwt(exp, user_id),
                                              "WhooshId": "w"}))
    return exp


def _login(http, **answer):
    http.route("POST", LOGIN, resp(200, json={"Success": False, **answer}))
    with pytest.raises(PaceError) as e:
        auth.login("a@b.test", PASSWORD)
    return e.value


def test_device_id_created_once_and_kept() -> None:
    first = auth.device_id()
    assert auth.device_id() == first
    path = data_dir() / "secrets" / "device-id"
    assert path.read_text().strip() == first
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_login_success_stores_token_not_password(http) -> None:
    exp = _ok(http)
    out = auth.login("a@b.test", PASSWORD)
    assert 14.9 < out["days_left"] <= 15 and out["expires_at"].endswith("Z")
    body = http.calls[0][2]["json"]
    assert body["Username"] == "a@b.test" and body["Platform"] == "Android" and body["Action"] == 1001
    assert body["DeviceId"] == auth.device_id() and body["Authorization"] == "" and body["CorrelationId"]
    path = data_dir() / "secrets" / "session.json"
    stored = json.loads(path.read_text())
    assert stored["exp"] == exp and stored["whoosh_id"] == "u1" and stored["token"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not [f for f in data_dir().rglob("*") if f.is_file() and PASSWORD in f.read_text(errors="ignore")]
    assert auth.session().whoosh_id == "u1"


def test_login_device_trust_needs_email_approval(http) -> None:
    e = _login(http, LoginType=6, Message="Device trust verification required.")
    assert e.code == "auth_required"
    assert 'approve the MyWhoosh email' in e.hint and '"Android device"' in e.hint and "pace mywhoosh login" in e.hint
    assert PASSWORD not in e.message + e.hint


def test_login_already_logged_in(http) -> None:
    e = _login(http, LoginType=4, Message="already logged in")
    assert e.code == "auth_required" and "close the MyWhoosh app, wait a few minutes" in e.hint


def test_login_wrong_password_is_rejected(http) -> None:
    e = _login(http, LoginType=2, Message="Invalid credentials")
    assert e.code == "rejected" and PASSWORD not in e.message
    http.routes.clear()
    http.route("POST", LOGIN, resp(401))
    with pytest.raises(PaceError) as e2:
        auth.login("a@b.test", PASSWORD)
    assert e2.value.code == "rejected" and PASSWORD not in e2.value.message


def test_login_success_without_valid_token_is_internal(http) -> None:
    http.route("POST", LOGIN, resp(200, json={"Success": True, "AccessToken": "not-a-jwt"}))
    with pytest.raises(PaceError) as e:
        auth.login("a@b.test", PASSWORD)
    assert e.value.code == "internal" and "not-a-jwt" not in e.value.message


def test_session_missing_or_expired_is_auth_required(http) -> None:
    with pytest.raises(PaceError) as e:
        auth.session()
    assert e.value.code == "auth_required" and e.value.hint == login_hint()
    _ok(http, days=-1)
    auth.login("a@b.test", PASSWORD)
    with pytest.raises(PaceError):
        auth.session()
    http.routes.clear()
    http.route("POST", LOGIN, resp(200, json={"Success": True, "AccessToken": jwt(int(time.time()) + 30)}))
    auth.login("a@b.test", PASSWORD)  # inside the 60 s margin
    with pytest.raises(PaceError):
        auth.session()


def test_login_hint_names_folder(monkeypatch, tmp_path) -> None:
    assert login_hint() == ("Ask the user to run `pace mywhoosh login` in their own terminal."
                            " Do not run it yourself.")
    folder = tmp_path / "my folder"
    monkeypatch.setattr(config, "FOLDER", folder)
    assert login_hint().startswith(f"Ask the user to run `cd {shlex.quote(str(folder))} && pace mywhoosh login`")


def test_status_renew_soon(http) -> None:
    assert auth.status() == {"logged_in": False, "expires_at": None, "days_left": None, "renew_soon": False,
                             "hint": auth.login_hint()}
    _ok(http, days=2)
    auth.login("a@b.test", PASSWORD)
    n = len(http.calls)
    s = auth.status()
    assert s["logged_in"] and s["renew_soon"] is True and 1.9 < s["days_left"] <= 2
    http.routes.clear()
    _ok(http, days=10)
    auth.login("a@b.test", PASSWORD)
    n = len(http.calls)
    assert auth.status()["renew_soon"] is False
    assert len(http.calls) == n


def test_logout_keeps_device_id(http) -> None:
    _ok(http)
    auth.login("a@b.test", PASSWORD)
    dev = auth.device_id()
    assert auth.logout(dry_run=True)["would_remove"] is True
    assert auth.status()["logged_in"]
    assert auth.logout(dry_run=False)["removed"] is True
    assert not auth.status()["logged_in"] and auth.device_id() == dev
    assert auth.logout(dry_run=False)["removed"] is False


def test_data_dir_is_git_ignored() -> None:
    assert (data_dir() / ".gitignore").read_text() == "*\n"
    assert data_dir() == data_dir()


def test_status_login_hint(http) -> None:
    assert auth.status()["hint"] == auth.login_hint()
    _ok(http, days=2)
    auth.login("a@b.test", PASSWORD)
    assert auth.status()["hint"] == auth.login_hint()
    http.routes.clear()
    _ok(http, days=10)
    auth.login("a@b.test", PASSWORD)
    assert auth.status()["hint"] is None


def test_renew_soon_is_under_three_days(http, monkeypatch) -> None:
    _ok(http, days=10)
    auth.login("a@b.test", PASSWORD)
    exp = auth._load().expires_at
    monkeypatch.setattr(auth.time, "time", lambda: exp - 3 * 86400)
    assert auth.status()["renew_soon"] is False
    monkeypatch.setattr(auth.time, "time", lambda: exp - 3 * 86400 + 60)
    assert auth.status()["renew_soon"] is True


def test_write_secret_refuses_a_symlinked_temp_file(tmp_path) -> None:
    target = tmp_path / "victim"
    target.write_text("keep")
    path = tmp_path / "secret"
    path.with_name("secret.tmp").symlink_to(target)
    with pytest.raises(PaceError) as e:
        auth._write_secret(path, "token")
    assert e.value.code == "internal" and target.read_text() == "keep" and not path.exists()


def test_write_secret_replaces_a_stale_temp_file(tmp_path) -> None:
    path = tmp_path / "secret"
    stale = path.with_name("secret.tmp")
    stale.write_text("old")
    stale.chmod(0o644)
    auth._write_secret(path, "token")
    assert path.read_text() == "token" and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not stale.exists()


def test_write_secret_opens_exclusive_and_no_follow(tmp_path, monkeypatch) -> None:
    flags = []
    real = os.open
    monkeypatch.setattr(os, "open", lambda p, f, *a: flags.append(f) or real(p, f, *a))
    auth._write_secret(tmp_path / "secret", "token")
    want = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
    assert flags and flags[0] & want == want and not flags[0] & os.O_TRUNC


def test_data_dir_gitignore_refuses_a_symlink(tmp_path) -> None:
    target = tmp_path / "victim"
    target.write_text("keep")
    ignore = data_dir() / ".gitignore"
    ignore.unlink()
    ignore.symlink_to(target)
    with pytest.raises(PaceError) as e:
        data_dir()
    assert e.value.code == "internal" and target.read_text() == "keep"
