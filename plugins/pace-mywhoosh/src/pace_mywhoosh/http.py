"""The only network access of the plugin: one `send`, which tests replace, and the error mapping on top of it."""

import time
from typing import Any

import requests

from pace.envelope import PaceError
from pace_mywhoosh import login_hint

TIMEOUT = 30
_sleep = time.sleep

_REJECTED_HINT = "MyWhoosh refused the request; the message gives its reason. Fix the input, do not retry unchanged."
_NOT_FOUND_HINT = "The item does not exist on MyWhoosh (or its link expired)."
_NETWORK_HINT = ("Transient. Retry once after a few seconds. For writes, verify with the matching read before"
                 " retrying.")
_RATE_HINT = "Wait 60 s and retry once; then stop and tell the user. For writes, verify with the matching read."


def send(method: str, url: str, **kw: Any) -> requests.Response:
    return requests.request(method, url, timeout=TIMEOUT, **kw)


def _message(resp: requests.Response) -> str | None:
    try:
        body = resp.json()
    except ValueError:
        return None
    msg = body.get("message") if isinstance(body, dict) else None
    return msg[:300] if isinstance(msg, str) and msg.strip() else None


def call(method: str, url: str, *, token: str | None, json: Any = None, params: dict | None = None, what: str,
         login: bool = False) -> Any:
    """One MyWhoosh API call; the parsed JSON (None for an empty body) or a `PaceError` naming `what`."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    kw: dict[str, Any] = {"headers": headers}
    if json is not None:
        kw["json"] = json
    if params is not None:
        kw["params"] = params
    try:
        resp = send(method, url, **kw)
    except requests.RequestException as exc:
        raise PaceError("network", f"{what} failed: {type(exc).__name__}", hint=_NETWORK_HINT) from None
    status = resp.status_code
    if status == 401:
        if login:
            raise PaceError("rejected", f"{what} failed: MyWhoosh refused the email or password", http=401,
                            hint="Check the email and password, then ask the user to run the login again.")
        raise PaceError("auth_required", f"{what} failed: the MyWhoosh login is missing or expired", http=401,
                        hint=login_hint())
    if status == 429:
        raise PaceError("rate_limited", f"{what} failed: HTTP 429", http=429, hint=_RATE_HINT)
    if status >= 500:
        raise PaceError("network", f"{what} failed: HTTP {status}", http=status, hint=_NETWORK_HINT)
    if status >= 400:
        raise PaceError("rejected", f"{what} failed: {_message(resp) or f'HTTP {status}'}", http=status,
                        hint=_REJECTED_HINT)
    if not resp.content or not resp.content.strip():
        return None
    try:
        return resp.json()
    except ValueError:
        raise PaceError("internal", f"{what} failed: the answer is not JSON", http=status) from None


def fetch(url: str, *, what: str) -> bytes:
    """GET a presigned URL with no auth header. Errors never carry the URL (it holds a signature)."""
    try:
        resp = send("GET", url)
    except Exception as exc:  # noqa: BLE001 -- the text of a requests error names the URL
        raise PaceError("network", f"{what} failed: {type(exc).__name__}", hint=_NETWORK_HINT) from None
    if resp.status_code >= 300 or resp.status_code < 200:
        code = "not_found" if resp.status_code in (403, 404) else "network"
        raise PaceError(code, f"{what} failed: HTTP {resp.status_code}", http=resp.status_code,
                        hint=_NOT_FOUND_HINT if code == "not_found" else _NETWORK_HINT)
    return resp.content
