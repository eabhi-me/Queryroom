from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from contextlib import closing
from pathlib import Path

import uvicorn
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from dotenv import dotenv_values
from fastapi import Depends, HTTPException, Request, Response
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from app.config import Settings
from app.desktop_support import register_desktop_support
from app.main import create_app
from app.models import User
from app.security import create_session, db_session


HOST = "127.0.0.1"


class LaunchError(RuntimeError):
    """Startup errors whose messages are safe to show in the desktop dialog."""


def settings_file(path: Path) -> None:
    """Create initial settings without overwriting an existing configuration."""
    try:
        with path.open("x", encoding="utf-8") as config:
            config.write(
                "# SQLite is the local workspace. Switch to postgresql when you want to use DATABASE_URL.\n"
                "QUERYROOM_WORKSPACE=sqlite\n"
                "DATABASE_URL=\n"
                "REDIS_URL=\n"
                f"CREDENTIAL_KEYS={Fernet.generate_key().decode()}\n"
                "BOOTSTRAP_USERNAME=admin\n"
                f"BOOTSTRAP_PASSWORD={secrets.token_urlsafe(24)}\n"
                "ALLOW_INSECURE_TARGETS=false\n"
            )
    except FileExistsError:
        pass


def edit_configuration(path: Path, message: str) -> None:
    answer = ctypes.windll.user32.MessageBoxW(
        None, f"{message}\n\nOpen the settings file in Notepad?\n{path}",
        "Queryroom setup", 0x24,
    )
    if answer == 6:
        subprocess.Popen(["notepad.exe", os.fspath(path)])


def bundled_paths() -> tuple[Path, Path]:
    if getattr(sys, "frozen", False):
        root = Path(sys._MEIPASS)
        return root / "migrations", root / "web"
    root = Path(__file__).resolve().parents[1]
    return root / "migrations", root / "frontend" / "dist"


def migrate(migrations: Path, settings: Settings) -> None:
    config = Config()
    config.set_main_option("script_location", os.fspath(migrations).replace("%", "%%"))
    config.attributes["database_url"] = settings.database_url
    command.upgrade(config, "head")


def local_storage(settings: Settings, directory: Path, *, fallback: bool = False) -> Settings:
    sqlite = URL.create("sqlite+aiosqlite", database=os.fspath(directory.resolve() / "workspace.sqlite3"))
    return settings.model_copy(update={
        "database_url": str(sqlite),
        "desktop_storage": "fallback" if fallback else "local",
        "redis_url": None if fallback else settings.redis_url,
        "bootstrap_password": settings.bootstrap_password or SecretStr(secrets.token_urlsafe(24)),
    })


def workspace_settings(config: Path, migrations: Path, *, force_local: bool = False) -> Settings:
    options = dotenv_values(config)
    use_postgres = not force_local and (options.get("QUERYROOM_WORKSPACE") or "").strip().casefold() == "postgresql"
    # Choose a workspace from the desktop file. An inherited web server DATABASE_URL is not a desktop choice.
    settings = Settings(
        _env_file=config, database_url=options.get("DATABASE_URL") or "",
        redis_url=options.get("REDIS_URL") or None, cookie_secure=False, enable_demo_seed=False, desktop_storage=None,
    )
    try:
        settings.cipher
    except ValueError as exc:
        raise LaunchError("Queryroom could not read the workspace encryption key. Restore the original CREDENTIAL_KEYS in the desktop settings.") from exc
    if use_postgres and settings.database_url:
        try:
            database = make_url(settings.database_url)
        except (ArgumentError, ValueError):
            database = None
        if database is not None and database.password == "REPLACE_WITH_PASSWORD":
            settings = local_storage(settings, config.parent)
        elif database is None or database.drivername != "postgresql+psycopg" or not database.database:
            settings = local_storage(settings, config.parent, fallback=True)
        else:
            if "connect_timeout" not in database.query:
                database = database.update_query_dict({"connect_timeout": "5"})
            settings.database_url = database.render_as_string(hide_password=False)
            try:
                migrate(migrations, settings)
            except OperationalError:
                settings = local_storage(settings, config.parent, fallback=True)
            else:
                return settings
    else:
        settings = local_storage(settings, config.parent, fallback=use_postgres)
    migrate(migrations, settings)
    return settings


def make_server(settings: Settings, assets: Path, port: int, local_token: str | None, data_dir: Path) -> uvicorn.Server:
    app = create_app(settings, optional_redis=True)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[HOST])
    if local_token:
        @app.post("/api/desktop/session", status_code=204)
        async def sign_in_local(request: Request, response: Response, db: AsyncSession = Depends(db_session)):
            nonlocal local_token
            supplied = request.headers.get("x-desktop-launch", "")
            if local_token is None or not secrets.compare_digest(supplied.encode(), local_token.encode()):
                raise HTTPException(403, "A desktop launch token is required.")
            local_token = None
            user = await db.scalar(select(User).where(
                User.username == settings.bootstrap_username, User.is_admin.is_(True),
            ))
            if user is None:
                raise HTTPException(403, "The local administrator account is unavailable.")
            await create_session(request, response, db, user)

    package_dir = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
    register_desktop_support(app, data_dir, package_dir)
    app.mount("/", StaticFiles(directory=assets, html=True), name="desktop")
    return uvicorn.Server(uvicorn.Config(
        app, host=HOST, port=port, http="h11", ws="none", access_log=False, log_config=None,
    ))


def run_server(server: uvicorn.Server, listener: socket.socket) -> None:
    # Psycopg's async driver needs the selector loop on Windows.
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(server.serve(sockets=[listener]))


def show_desktop(
    server: uvicorn.Server, listener: socket.socket, data_dir: Path, local_token: str | None,
    *, check: bool = False, browser: bool = False,
) -> None:
    worker = threading.Thread(target=run_server, args=(server, listener), daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 35
        while not server.started and worker.is_alive() and time.monotonic() < deadline:
            time.sleep(0.1)
        if not server.started:
            raise LaunchError("The local Queryroom server could not start. The startup log is in the desktop data folder.")
        origin = f"http://{HOST}:{listener.getsockname()[1]}"
        url = f"{origin}/#desktop-session={local_token}" if local_token else origin
        if not browser:
            try:
                open_webview(url, data_dir, local_token is not None, check=check)
                return
            except Exception:
                if check:
                    raise
        if not webbrowser.open(url):
            raise LaunchError("Windows could not open the default browser for Queryroom.")
        ctypes.windll.user32.MessageBoxW(
            None, "Queryroom is running in your browser. Choose OK when you’re finished to stop it.",
            "Queryroom", 0x40,
        )
    finally:
        server.should_exit = True
        worker.join(timeout=10)


def open_webview(url: str, data_dir: Path, local: bool, *, check: bool) -> None:
    import webview
    from webview.menu import Menu, MenuAction

    window = webview.create_window(
        "Queryroom" + (" — Local workspace" if local else ""), url,
        width=1280, height=840, min_size=(760, 520), hidden=check,
    )
    rendered = threading.Event()

    def check_workspace() -> None:
        try:
            if not window.events.loaded.wait(15):
                return
            selector = ".page-heading h1" if local else ".signin h1, .page-heading h1"
            for _ in range(40):
                if window.evaluate_js(f"Boolean(document.querySelector({json.dumps(selector)}))"):
                    rendered.set()
                    return
                time.sleep(0.2)
        finally:
            window.destroy()

    webview.start(
        check_workspace if check else None, gui="edgechromium",
        private_mode=False, storage_path=os.fspath(data_dir / "webview"),
        menu=[Menu("Settings", [MenuAction("Edit desktop settings", lambda: subprocess.Popen([
            "notepad.exe", os.fspath(data_dir / ".env"),
        ]))])],
    )
    if check and not rendered.is_set():
        raise LaunchError("WebView2 did not render the Queryroom workspace.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Queryroom Desktop")
    parser.add_argument("--configure", action="store_true", help="Open the desktop settings")
    parser.add_argument("--local", action="store_true", help="Open the local SQLite workspace for this launch")
    diagnostic = parser.add_mutually_exclusive_group()
    diagnostic.add_argument("--headless", action="store_true", help="Run only the local API and UI server")
    diagnostic.add_argument("--check-desktop", action="store_true", help="Verify the UI in a hidden WebView2 window")
    diagnostic.add_argument("--browser", action="store_true", help="Open Queryroom in your default browser")
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ["LOCALAPPDATA"]) / "Queryroom")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("the port must be between 1 and 65535")

    logging.disable(logging.CRITICAL)
    diagnostic_only = args.headless or args.check_desktop
    config = args.data_dir / ".env"
    stage = "settings"
    try:
        args.data_dir.mkdir(parents=True, exist_ok=True)
        settings_file(config)
        if args.configure:
            if not diagnostic_only:
                edit_configuration(
                    config,
                    "Set QUERYROOM_WORKSPACE=postgresql and DATABASE_URL when you want a PostgreSQL workspace. "
                    "Save and reopen Queryroom to apply the settings.",
                )
            return 2 if diagnostic_only else 0
        migrations, assets = bundled_paths()
        with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as listener:
            stage = "port"
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind((HOST, args.port))
            stage = "database"
            settings = workspace_settings(config, migrations, force_local=args.local)
            stage = "desktop"
            local_token = secrets.token_urlsafe(32) if settings.desktop_storage and not args.headless else None
            server = make_server(settings, assets, args.port, local_token, args.data_dir)
            if args.headless:
                run_server(server, listener)
                if not server.started:
                    raise LaunchError("The local Queryroom server could not start.")
            else:
                show_desktop(server, listener, args.data_dir, local_token, check=args.check_desktop, browser=args.browser)
        return 0
    except Exception as error:
        messages = {
            "settings": "Check that Queryroom can read and write its desktop data folder.",
            "port": f"Queryroom needs local port {args.port}. Close the other instance or choose another port.",
            "database": "Queryroom could not open its workspace. Check the desktop data folder and startup log.",
            "desktop": "Queryroom could not open its window. Use Start-Browser.cmd to try the browser view.",
        }
        message = str(error) if isinstance(error, LaunchError) else messages[stage]
        detail = type(error).__name__
        if isinstance(error, ModuleNotFoundError) and error.name:
            detail += f" ({error.name})"
        try:
            (args.data_dir / "startup-error.txt").write_text(
                f"{stage}: {detail}\n{message}\n", encoding="utf-8",
            )
        except OSError:
            pass
        if not diagnostic_only:
            ctypes.windll.user32.MessageBoxW(
                None, f"{message}\n\nStartup log: {args.data_dir / 'startup-error.txt'}",
                "Queryroom could not start", 0x10,
            )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
