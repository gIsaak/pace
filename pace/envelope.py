"""JSON envelope: the only thing pace ever writes to stdout."""

import asyncio
import contextlib
import json
import shlex
import sys
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import Any, NoReturn, TextIO

import typer

from pace import config
from pace.api import ApiError
from pace.folder import adopt_target

EXIT_CODES: dict[str, int] = {"bad_args": 2, "auth_required": 3, "rate_limited": 4}

HINTS: dict[str, str] = {
    "bad_args": "Check `pace schema` for accepted arguments.",
    "auth_required": "Ask the user to run `pace auth login` (interactive MFA). Do not run it yourself.",
    "rate_limited": "Wait 60 s and retry once; then stop and tell the user."
                    " For writes, verify with the matching read before retrying.",
    "not_found": "The id or date does not exist on Garmin Connect.",
    "endpoint_unavailable": "Feature not enabled for this account or device; do not retry.",
    "rejected": "Garmin refused the write; the message gives its reason. Fix the input or the data on"
                " Garmin Connect, then retry. Do not retry unchanged.",
    "network": "Transient. Retry once after a few seconds."
               " For writes, verify with the matching read before retrying.",
    "deferred": "The call or time budget of `pace export` or `pace requests apply` ran out, or Garmin throttled"
                " or did not answer earlier in the run; nothing was sent to Garmin. The next run continues.",
    "internal": "Unexpected. Re-run with --verbose for cache/fetch logs and report the message.",
}

VERBOSE = False


def set_verbose(flag: bool) -> None:
    global VERBOSE
    VERBOSE = flag


def log(msg: str) -> None:
    if VERBOSE:
        print(msg, file=sys.stderr)


class PaceError(Exception):
    def __init__(self, code: str, message: str, http: int | None = None, hint: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http = http
        self.hint = hint or HINTS.get(code)
        if code == "auth_required" and not hint and config.FOLDER:
            self.hint = (f"Ask the user to run `cd {shlex.quote(str(config.FOLDER))} && pace auth login`"
                         " in their own terminal (interactive MFA). Do not run it yourself.")

    @classmethod
    def from_api(cls, err: ApiError) -> "PaceError":
        return cls(err.code, err.message, err.http)


@dataclass
class Result:
    data: Any
    cache: dict[str, Any] | None = None
    shape: dict[str, Any] | None = None
    truncated: bool = False


def exit_code(code: str) -> int:
    return EXIT_CODES.get(code, 1)


def ok(command: str, args: dict[str, Any], result: Result) -> dict[str, Any]:
    return {
        "ok": True,
        "command": command,
        "args": args,
        "cache": result.cache,
        "shape": result.shape,
        "truncated": result.truncated,
        "data": result.data,
    }


def error(command: str, err: PaceError) -> dict[str, Any]:
    return {
        "ok": False,
        "command": command,
        "error": {"code": err.code, "http": err.http, "message": err.message, "hint": err.hint},
    }


#: The stdout the envelope goes to while a plugin callback runs with `sys.stdout` sent to stderr; None otherwise.
_REAL_STDOUT: TextIO | None = None
#: Envelopes written by this process, so a plugin's guard can tell whether its command already answered.
EMITTED = 0


def emit(doc: dict[str, Any]) -> None:
    global EMITTED
    out = _REAL_STDOUT if _REAL_STDOUT is not None else sys.stdout
    out.write(json.dumps(doc, separators=(",", ":"), default=str))
    out.write("\n")
    EMITTED += 1


@contextlib.contextmanager
def stdout_to_stderr() -> Iterator[None]:
    """Send everything printed to stderr while `emit` keeps writing to the stdout in place on entry. The stdout is
    read on entry, not import, so it follows typer's CliRunner, which swaps `sys.stdout` per invoke. Reentrant."""
    global _REAL_STDOUT
    if _REAL_STDOUT is not None:
        yield
        return
    _REAL_STDOUT = sys.stdout
    try:
        with contextlib.redirect_stdout(sys.stderr):
            yield
    finally:
        _REAL_STDOUT = None


def fail(command: str, err: PaceError) -> NoReturn:
    emit(error(command, err))
    raise typer.Exit(exit_code(err.code))


def refuse_half_adopted(command: str) -> None:
    """Fail when the data directory in use (the folder's .pace, or ~/.pace outside one) holds the journal of an
    unfinished adopt: part of the data is on the other side, and a login or diary written now would clash with it
    when the rest moves. The CLI calls it before every command but init and schema."""
    if (target := adopt_target(config.PACE_HOME)) is None:
        return
    fail(command, PaceError("bad_args", f"An adopt into the athlete folder {target} did not finish, so its data and "
                                        f"login are only partly there: run `pace init {shlex.quote(str(target))} "
                                        "--adopt` to move the rest.",
                            hint="Ask the user to run that in their own terminal. Do not run it yourself."))


def run(command: str, args: dict[str, Any], work: Callable[[], Awaitable[Result]]) -> None:
    try:
        result = asyncio.run(work())
    except PaceError as err:
        fail(command, err)
    except Exception as exc:  # noqa: BLE001 -- every failure must still produce JSON
        fail(command, PaceError("internal", f"{type(exc).__name__}: {exc}"))
    emit(ok(command, args, result))
