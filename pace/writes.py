"""Shared runner for every write: dry-run, call, report (Garmin writes also invalidate the cache)."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import typer

from pace.api import safe_call
from pace.cache import Cache
from pace.envelope import PaceError, Result, log

#: Shared by every write command, so it lives with the runner rather than in one of them.
DRY_RUN_OPT = typer.Option(False, "--dry-run", help="Show the exact payload; send nothing.")


@dataclass(frozen=True)
class WriteSpec:
    resource: str
    action: str
    method: str
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = field(default_factory=dict)
    payload: Any = None
    echo: Any = None
    invalidate: tuple[str, ...] = ()
    id_of: Callable[[Any], Any] | None = None


def invalidate(prefixes: tuple[str, ...]) -> None:
    """Drop cache rows under each prefix after a write.

    The write already landed on Garmin, so a cache failure must never report it as
    `ok: false` -- a stale local row is the lesser evil, and it is logged.
    """
    if not prefixes:
        return
    try:
        cache = Cache()
        try:
            for prefix in prefixes:
                log(f"invalidate {prefix}* -> {cache.invalidate(prefix)} rows")
        finally:
            cache.close()
    except Exception as exc:  # noqa: BLE001 -- see above; never fatal
        log(f"invalidate failed: {exc}")


async def run_call(call: Callable[[], Awaitable[Any]], *, resource: str, action: str, payload: Any,
                   echo: Any = None, id_of: Callable[[Any], Any] | None = None, dry_run: bool) -> Result:
    """Run one write: dry-run shows the payload and never awaits `call`; otherwise await it.

    `call` raises `PaceError` on failure; its response feeds `id_of` (None when absent). The write has landed by
    then, so an `id_of` error is logged and gives a null id instead of failing the call.
    """
    if dry_run:
        return Result({"dry_run": True, "payload": payload})
    resp = await call()
    ident = None
    if id_of is not None and resp is not None:
        try:
            ident = id_of(resp)
        except Exception as exc:  # noqa: BLE001 -- the write landed; never report it as failed
            log(f"{resource} {action}: id not read from the response: {type(exc).__name__}: {exc}")
    return Result({"action": action, "resource": resource, "id": ident, "echo": echo})


async def run_write(spec: WriteSpec, *, dry_run: bool) -> Result:
    async def call() -> Any:
        ok, resp, err = await safe_call(spec.method, *spec.args, **spec.kwargs)
        if not ok:
            assert err is not None
            raise PaceError.from_api(err)
        invalidate(spec.invalidate)
        return resp

    return await run_call(call, resource=spec.resource, action=spec.action, payload=spec.payload,
                          echo=spec.echo, id_of=spec.id_of, dry_run=dry_run)
