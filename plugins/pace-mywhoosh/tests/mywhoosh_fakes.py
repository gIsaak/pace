"""Fakes for the MyWhoosh plugin tests: a routed HTTP layer, response builders and an unsigned JWT."""

import base64
import json
from collections.abc import Callable
from typing import Any

import requests


def resp(status: int = 200, json: Any = None, text: str | None = None) -> requests.Response:
    """A `requests.Response` with a JSON body (`json`), a text body (`text`) or none."""
    import json as _json

    r = requests.Response()
    r.status_code = status
    if json is not None:
        r._content = _json.dumps(json).encode()
        r.headers["Content-Type"] = "application/json"
    elif text is not None:
        r._content = text.encode()
        r.headers["Content-Type"] = "text/html"
    else:
        r._content = b""
    return r


def jwt(exp: int, user_id: str = "u1") -> str:
    """An unsigned JWT with `exp` and `userId` claims."""
    def part(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part({'exp': exp, 'userId': user_id})}."


class FakeHttp:
    """Stands in for `pace_mywhoosh.http.send`: answers from routes (method + URL prefix, longest prefix wins),
    records every call, and raises on a call nobody routed."""

    def __init__(self) -> None:
        self.routes: list[tuple[str, str, Any]] = []
        self.calls: list[tuple[str, str, dict]] = []

    def route(self, method: str, url: str, response: requests.Response | Callable[..., Any]) -> None:
        self.routes.append((method.upper(), url, response))

    def __call__(self, method: str, url: str, **kw: Any) -> requests.Response:
        self.calls.append((method.upper(), url, kw))
        matches = [r for r in self.routes if r[0] == method.upper() and url.startswith(r[1])]
        if not matches:
            raise AssertionError(f"unrouted HTTP call: {method} {url}")
        answer = max(matches, key=lambda r: len(r[1]))[2]
        if callable(answer):
            answer = answer(method, url, **kw)
        if isinstance(answer, BaseException):
            raise answer
        return answer
