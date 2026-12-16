import pytest
import requests
from mywhoosh_fakes import resp

from pace.envelope import PaceError
from pace_mywhoosh import http as mw, login_hint

URL = "https://example.test/api/x"
TOKEN = "tok-secret-123"


def _err(http_fake, answer, **kw) -> PaceError:
    http_fake.routes.clear()
    http_fake.route("POST", URL, answer)
    with pytest.raises(PaceError) as e:
        mw.call("POST", URL, token=TOKEN, what="MyWhoosh test", **kw)
    return e.value


def test_send_non_json_and_missing_data(http) -> None:
    e = _err(http, resp(200, text="<html>nope</html>"))
    assert (e.code, "MyWhoosh test" in e.message) == ("internal", True)
    assert _err(http, resp(500, text="boom")).code == "network"
    assert _err(http, resp(429)).code == "rate_limited"
    e = _err(http, resp(400, json={"message": "bad workout"}))
    assert e.code == "rejected" and "bad workout" in e.message
    assert _err(http, requests.ConnectionError("down")).code == "network"
    e = _err(http, resp(401))
    assert e.code == "auth_required" and e.hint == login_hint()
    for err in (e, _err(http, resp(400, json={"message": "x"})), _err(http, resp(500))):
        assert TOKEN not in err.message and TOKEN not in (err.hint or "")


def test_call_returns_json_none_and_sends_bearer(http) -> None:
    http.route("GET", URL, resp(200, json={"data": 1}))
    assert http.calls == []
    assert http_call() == {"data": 1}
    assert http.calls[0][2]["headers"] == {"Authorization": f"Bearer {TOKEN}"}
    http.routes.clear()
    http.route("GET", URL, resp(200))
    assert http_call() is None


def http_call():
    return mw.call("GET", URL, token=TOKEN, what="MyWhoosh test")


def test_login_401_is_rejected(http) -> None:
    http.route("POST", URL, resp(401))
    with pytest.raises(PaceError) as e:
        mw.call("POST", URL, token=None, what="MyWhoosh login", login=True)
    assert e.value.code == "rejected"


def test_fetch_error_hides_url(http) -> None:
    url = "https://bucket.test/file.fit?X-Amz-Signature=abc123"
    http.route("GET", "https://bucket.test/", requests.ConnectionError(f"failed to reach {url}"))
    with pytest.raises(PaceError) as e:
        mw.fetch(url, what="MyWhoosh FIT download")
    assert e.value.code == "network"
    assert url not in e.value.message and "X-Amz-Signature" not in e.value.message
    assert url not in (e.value.hint or "")
    for status, code in ((500, "network"), (403, "not_found"), (404, "not_found")):
        http.routes.clear()
        http.route("GET", "https://bucket.test/", resp(status))
        with pytest.raises(PaceError) as e:
            mw.fetch(url, what="MyWhoosh FIT download")
        assert e.value.code == code
        assert "X-Amz-Signature" not in e.value.message and "Authorization" not in http.calls[-1][2].get("headers", {})


def test_fetch_returns_bytes(http) -> None:
    http.route("GET", "https://bucket.test/", resp(200, text="abc"))
    assert mw.fetch("https://bucket.test/f", what="x") == b"abc"
