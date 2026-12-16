"""`pace mywhoosh ...`: the plugin's command group."""

import getpass
import os
import sys
from datetime import date
from importlib import resources

import typer

from pace.envelope import PaceError, Result, run
from pace.plugins import Plugin
from pace.writes import DRY_RUN_OPT, run_call
from pace_mywhoosh import auth, push

app = typer.Typer(help="MyWhoosh: login, token status, push plan sessions (unofficial API).",
                  rich_markup_mode=None)


def _prompt_email() -> str:
    sys.stderr.write("MyWhoosh email: ")
    sys.stderr.flush()
    return sys.stdin.readline().strip()


@app.command("login")
def login() -> None:
    """Log in to MyWhoosh (asks for email and password; run by the user, never the coach)."""
    async def work() -> Result:
        email = os.environ.get("MYWHOOSH_EMAIL") or _prompt_email()
        password = os.environ.get("MYWHOOSH_PASSWORD") or getpass.getpass("MyWhoosh password: ")
        if not email or not password:
            raise PaceError("bad_args", "email and password are both required")
        return Result(auth.login(email, password))

    run("mywhoosh login", {}, work)


@app.command("status")
def status() -> None:
    """Show whether the MyWhoosh token is valid and when it ends (no network)."""
    async def work() -> Result:
        return Result(auth.status())

    run("mywhoosh status", {}, work)


@app.command("logout")
def logout(dry_run: bool = DRY_RUN_OPT) -> None:
    """Delete the stored MyWhoosh token (the device id stays). --dry-run shows what would go."""
    async def work() -> Result:
        async def call() -> dict:
            return auth.logout(dry_run=False)

        return await run_call(call, resource="session", action="logout", payload=auth.logout(dry_run=True),
                              dry_run=dry_run)

    run("mywhoosh logout", {"dry_run": dry_run}, work)


PUSH_HELP = ("Upload plan sessions to MyWhoosh as custom workouts and put them on its calendar; unchanged pushed "
             "sessions are skipped unless the MyWhoosh FTP changed. --dry-run reads player data (FTP), credits "
             "and the workout list, and writes nothing.")
UNPUSH_HELP = ("Delete sessions' MyWhoosh calendar entries and workouts and mark them planned. --dry-run reads "
               "the workout list and writes nothing.")


@app.command("push", help=PUSH_HELP)
def push_cmd(ids: list[int] = typer.Argument(..., metavar="ID..."),
             force: bool = typer.Option(False, "--force", help="Re-push sessions already pushed and unchanged."),
             dry_run: bool = DRY_RUN_OPT) -> None:
    async def work() -> Result:
        return Result(await push.push_sessions(ids, dry_run=dry_run, force=force, today=date.today()))

    run("mywhoosh push", {"ids": ids, "force": force, "dry_run": dry_run}, work)


@app.command("unpush", help=UNPUSH_HELP)
def unpush_cmd(ids: list[int] = typer.Argument(..., metavar="ID..."), dry_run: bool = DRY_RUN_OPT) -> None:
    async def work() -> Result:
        return Result(await push.unpush_sessions(ids, dry_run=dry_run, today=date.today()))

    run("mywhoosh unpush", {"ids": ids, "dry_run": dry_run}, work)


plugin = Plugin(
    app=app,
    commands=[
        {"name": "mywhoosh login", "help": "Log in to MyWhoosh (asks for email and password; run by the user, "
                                           "never the coach).", "write": False, "human_only": True},
        {"name": "mywhoosh status", "help": "Show whether the MyWhoosh token is valid and when it ends "
                                            "(no network).", "write": False},
        {"name": "mywhoosh logout", "help": "Delete the stored MyWhoosh token (the device id stays). "
                                            "--dry-run shows what would go.", "write": False, "local_write": True},
        {"name": "mywhoosh push", "help": PUSH_HELP, "write": True},
        {"name": "mywhoosh unpush", "help": UNPUSH_HELP, "write": True},
    ],
    notes=resources.files("pace_mywhoosh") / "notes.md",
)
