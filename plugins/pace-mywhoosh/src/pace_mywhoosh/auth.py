"""Login, the stored token and its status. Only the token and the device id are kept; never the password."""

import base64
import contextlib
import json
import os
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pace import plugins
from pace.envelope import PaceError
from pace_mywhoosh import NAME, http, login_command, login_hint

LOGIN_URL = "https://services.mywhoosh.com/http-service/api/login"
RENEW_SOON_DAYS = 3
_SKEW = 60  # a token that ends within a minute counts as expired


@dataclass(frozen=True)
class Session:
    token: str
    expires_at: int
    whoosh_id: str


def _secrets() -> Path:
    return plugins.secrets_dir(NAME)


def _write_secret(path: Path, text: str) -> None:
    """Write `text` to `path` with mode 0600 from the start (temp file, then rename)."""
    tmp = path.with_name(path.name + ".tmp")
    if tmp.is_symlink():
        raise PaceError("internal", f"refusing to write through a symlink: {tmp}")
    tmp.unlink(missing_ok=True)  # a stale temp file from a crashed write
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    tmp.chmod(0o600)
    tmp.replace(path)


def device_id() -> str:
    path = _secrets() / "device-id"
    with contextlib.suppress(OSError):
        if existing := path.read_text(encoding="utf-8").strip():
            return existing
    new = str(uuid.uuid4())
    _write_secret(path, new)
    return new


def _jwt_claims(token: str) -> dict[str, Any]:
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        raise PaceError("internal", "MyWhoosh login failed: the token is not a JWT") from None
    if not isinstance(claims, dict):
        raise PaceError("internal", "MyWhoosh login failed: the token claims are not an object")
    return claims


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def login(email: str, password: str) -> dict:
    body = {"Username": email, "Password": password, "Platform": "Android", "Action": 1001,
            "CorrelationId": str(uuid.uuid4()), "DeviceId": device_id(), "Authorization": ""}
    answer = http.call("POST", LOGIN_URL, token=None, json=body,
                       what="MyWhoosh login", login=True)
    if not isinstance(answer, dict):
        raise PaceError("internal", "MyWhoosh login failed: unexpected answer")
    if answer.get("Success") is not True:
        login_type = answer.get("LoginType")
        if login_type == 6:
            raise PaceError("auth_required", "MyWhoosh login needs this device approved",
                            hint=('Ask the user to approve the MyWhoosh email about the new "Android device",'
                                  f" then to run {login_command()} again in their own terminal."
                                  " Do not run it yourself."))
        if login_type == 4:
            raise PaceError("auth_required", "MyWhoosh says the account is already logged in on another device",
                            hint=("Ask the user to close the MyWhoosh app, wait a few minutes, then run"
                                  f" {login_command()} again in their own terminal. Do not run it yourself."))
        msg = answer.get("Message")
        reason = msg[:200] if isinstance(msg, str) and msg.strip() else "no reason given"
        raise PaceError("rejected", f"MyWhoosh login failed: {reason}",
                        hint="Check the email and password, then ask the user to run the login again.")
    token = answer.get("AccessToken")
    if not isinstance(token, str) or not token:
        raise PaceError("internal", "MyWhoosh login failed: the answer has no AccessToken")
    claims = _jwt_claims(token)
    exp, user_id = claims.get("exp"), claims.get("userId")
    if not isinstance(exp, int) or isinstance(exp, bool) or not isinstance(user_id, str) or not user_id:
        raise PaceError("internal", "MyWhoosh login failed: the token lacks exp or userId")
    _write_secret(_secrets() / "session.json",
                  json.dumps({"token": token, "exp": exp, "whoosh_id": user_id}))
    return {"expires_at": _iso(exp), "days_left": round((exp - time.time()) / 86400, 2)}


def _load() -> Session | None:
    try:
        raw = json.loads((_secrets() / "session.json").read_text(encoding="utf-8"))
        return Session(token=raw["token"], expires_at=int(raw["exp"]), whoosh_id=raw["whoosh_id"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def session() -> Session:
    s = _load()
    if s is None or s.expires_at <= time.time() + _SKEW:
        raise PaceError("auth_required", "MyWhoosh login is missing or expired", hint=login_hint())
    return s


def status() -> dict:
    s = _load()
    if s is None:
        return {"logged_in": False, "expires_at": None, "days_left": None, "renew_soon": False,
                "hint": login_hint()}
    days_left = (s.expires_at - time.time()) / 86400
    logged_in = s.expires_at > time.time() + _SKEW
    renew_soon = days_left < RENEW_SOON_DAYS
    return {"logged_in": logged_in, "expires_at": _iso(s.expires_at), "days_left": round(max(days_left, 0.0), 2),
            "renew_soon": renew_soon, "hint": login_hint() if renew_soon or not logged_in else None}


def logout(*, dry_run: bool) -> dict:
    path = _secrets() / "session.json"
    present = path.exists()
    if present and not dry_run:
        path.unlink()
    return {"removed": present and not dry_run, "would_remove": present and dry_run}
