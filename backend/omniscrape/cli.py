"""`omniscrape <command>`: one entry point for every process in the system."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(add_completion=False, no_args_is_help=True, help="OMNISCRAPE services and tools.")
BACKEND = Path(__file__).resolve().parent.parent


@app.command()
def api(host: str = "127.0.0.1", port: int = 8000, reload: bool = False) -> None:
    """Serve the REST and WebSocket API."""
    import uvicorn

    from omniscrape.logging import configure_logging

    configure_logging("api")
    uvicorn.run(
        "omniscrape.api.app:app",
        host=host,
        port=port,
        reload=reload,
        proxy_headers=True,
        forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"),
        log_level="warning",
        access_log=False,
    )


@app.command()
def worker(
    slots: Annotated[
        int | None, typer.Option(help="Bots to run at the same time. Defaults to OMNI_WORKER_SLOTS.")
    ] = None,
) -> None:
    """Run bots, planning and exports."""
    from omniscrape.logging import configure_logging
    from omniscrape.worker.main import run_worker

    configure_logging("worker")
    run_worker(slots)


@app.command()
def scheduler() -> None:
    """Keep jobs moving, wake idle bots and recover from crashes."""
    from omniscrape.db.session import dispose_engine
    from omniscrape.logging import configure_logging
    from omniscrape.orchestration.redis import close_redis, get_redis
    from omniscrape.orchestration.scheduler import Scheduler

    configure_logging("scheduler")

    async def main() -> None:
        try:
            await Scheduler(get_redis()).run()
        finally:
            await close_redis()
            await dispose_engine()

    asyncio.run(main())


@app.command()
def migrate(revision: str = "head") -> None:
    """Bring the database schema up to date."""
    from alembic import command
    from alembic.config import Config

    config = Config(str(BACKEND / "alembic.ini"))
    command.upgrade(config, revision)
    typer.echo("Database is up to date")


@app.command("check-sources")
def check_sources(
    only: str = typer.Option("", help="Ids from the catalog, separated by commas, such as wsj,coingecko"),
    identity: str = typer.Option("", help="Your name and email address. SEC EDGAR asks for it"),
) -> None:
    """Read every source that has a preset once, for real, and show what came back."""
    from omniscrape.sources.check import check_all

    good, bad = asyncio.run(check_all([part.strip() for part in only.split(",") if part.strip()], identity))
    raise typer.Exit(0 if good and not bad else 1)


@app.command()
def dev(port: int = 8000) -> None:
    """Run API, worker and scheduler together for local development. Ctrl+C stops all of them."""
    commands = [["api", "--port", str(port), "--reload"], ["worker"], ["scheduler"]]
    processes = [subprocess.Popen([sys.executable, "-m", "omniscrape.cli", *command]) for command in commands]  # noqa: S603
    stopping = False

    def stop(*_: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    typer.echo(f"API on http://localhost:{port}, docs at /api/docs")
    try:
        while not stopping:
            for command, process in zip(commands, processes, strict=True):
                if process.poll() is not None:
                    typer.echo(
                        f"{command[0]} ended with code {process.returncode}, stopping the others", err=True
                    )
                    stopping = True
            time.sleep(0.3)
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()


Password = Annotated[
    str, typer.Option(prompt=True, confirmation_prompt=True, hide_input=True, help="Asked for when left out")
]


def _checked(password: str) -> str:
    if len(password) < 10:
        raise typer.BadParameter("Use at least 10 characters for the password")
    return password


@app.command("create-user")
def create_user(email: str, admin: bool = False, password: Password = "") -> None:
    """Add an account from the command line, for when registration is closed."""
    from sqlalchemy import exists, select

    from omniscrape.db.models import User
    from omniscrape.db.session import dispose_engine, session_scope
    from omniscrape.enums import UserRole
    from omniscrape.security.passwords import hash_password

    address = email.strip().lower()
    _checked(password)

    async def main() -> bool:
        try:
            async with session_scope() as session:
                if await session.scalar(select(exists().where(User.email == address))):
                    return False
                session.add(
                    User(
                        email=address,
                        password_hash=await hash_password(password),
                        display_name=address.split("@")[0],
                        role=UserRole.ADMIN if admin else UserRole.MEMBER,
                    )
                )
            return True
        finally:
            await dispose_engine()

    if not asyncio.run(main()):
        typer.echo(f"{address} already has an account. Use reset-password for a new password.", err=True)
        raise typer.Exit(1)
    typer.echo(f"Created {address}")


@app.command("reset-password")
def reset_password(email: str, password: Password = "") -> None:
    """Give an account a new password and sign it out everywhere."""
    from sqlalchemy import select

    from omniscrape.db.models import User
    from omniscrape.db.session import dispose_engine, session_scope
    from omniscrape.security.passwords import hash_password

    address = email.strip().lower()
    _checked(password)

    async def main() -> list[str] | None:
        """None when it worked, else the addresses that do have an account."""
        try:
            async with session_scope() as session:
                user = await session.scalar(select(User).where(User.email == address))
                if user is None:
                    return list(await session.scalars(select(User.email).order_by(User.created_at).limit(20)))
                user.password_hash = await hash_password(password)
                user.token_version += 1
            return None
        finally:
            await dispose_engine()

    known = asyncio.run(main())
    if known is not None:
        typer.echo(f"No account for {address}. Accounts here: {', '.join(known) or 'none yet'}", err=True)
        raise typer.Exit(1)
    typer.echo(f"{address} has a new password")


if __name__ == "__main__":
    app()
