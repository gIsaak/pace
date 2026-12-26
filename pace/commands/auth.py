"""Auth commands: status, login (interactive, human-only), logout."""

import os
from pathlib import Path

import typer

from pace import auth as auth_mod
from pace import config, exercises, plugins
from pace.initfolder import default_data_note, skills_current
from pace.envelope import Result, run
from pace.writes import invalidate

app = typer.Typer(no_args_is_help=True, help="Authentication and token management.")


@app.command("status")
def status() -> None:
    """Whether cached Garmin tokens exist."""
    async def work() -> Result:
        s = auth_mod.auth_status()
        folder = config.FOLDER
        return Result({"logged_in": bool(s["authenticated"]), "token_store": str(s["token_path"]),
                       "oauth2_expires_at": s["oauth2_expires_at"],
                       "folder": str(folder) if folder else None,
                       "skills_current": skills_current(folder) if folder else None,
                       "pace_home": str(config.PACE_HOME),
                       "plugins": sorted(plugins.LOADED)})

    run("auth status", {}, work)


@app.command("login")
def login() -> None:
    """Interactive login with MFA. Meant to be run by a human in a terminal, not by an agent."""
    if config.FOLDER:
        typer.echo(f"Athlete folder: {config.FOLDER} (login stored at {config.TOKEN_STORE})")
        if note := default_data_note(config.FOLDER, Path.home(), os.environ):
            typer.echo(f"{note} Do that before you log in here: once this folder has a login, --adopt refuses.")
    else:
        typer.echo(f"Not inside an athlete folder: the login goes to {config.TOKEN_STORE} (pace init DIR creates a folder).")
    client = auth_mod.init_api()
    if client is None:
        typer.echo("Login failed.", err=True)
        raise typer.Exit(1)
    invalidate((exercises.CACHE_KEY,))  # the next use downloads Garmin's current exercise list
    typer.echo("Logged in. Tokens stored at " + str(config.TOKEN_STORE))


@app.command("logout")
def logout() -> None:
    """Delete cached tokens."""
    async def work() -> Result:
        return Result({"removed": auth_mod.logout()})

    run("auth logout", {}, work)
