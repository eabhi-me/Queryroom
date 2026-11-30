import asyncio
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, UUID4, ValidationError

from app.security import admin_user, current_user


FEEDBACK_RECIPIENT = "0testmailnoreply@gmail.com"


class Feedback(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=3, max_length=2000)


class InstallConsent(BaseModel):
    enabled: bool


class SharingState(BaseModel):
    enabled: bool = False
    install_id: UUID4 | None = None
    recorded: bool = False


def support_endpoint(package_dir: Path) -> str | None:
    raw = os.getenv("QUERYROOM_SUPPORT_URL")
    if not raw:
        try:
            raw = (package_dir / "support-url.txt").read_text(encoding="utf-8")
        except OSError:
            return None
    address = raw.strip().rstrip("/")
    if any(char.isspace() for char in address):
        return None
    try:
        url = urlsplit(address)
        if url.port is not None and not 1 <= url.port <= 65535:
            return None
    except ValueError:
        return None
    same_machine = url.hostname in {"127.0.0.1", "localhost", "::1"}
    if (not url.hostname or url.username or url.password or url.query or url.fragment or
            not (url.scheme == "https" or (url.scheme == "http" and same_machine))):
        return None
    return address


def register_desktop_support(app: FastAPI, data_dir: Path, package_dir: Path) -> None:
    endpoint = support_endpoint(package_dir)
    preferences = data_dir / "install-sharing.json"
    try:
        state = SharingState.model_validate_json(preferences.read_bytes())
    except (OSError, ValidationError):
        state = SharingState()
    lock = asyncio.Lock()
    router = APIRouter(prefix="/api/desktop/support")

    def save(new_state: SharingState) -> None:
        temporary = preferences.with_suffix(".tmp")
        temporary.write_text(new_state.model_dump_json(), encoding="utf-8")
        temporary.replace(preferences)

    def status():
        return {"configured": endpoint is not None, "enabled": state.enabled, "recorded": state.recorded}

    async def send(path: str, payload: dict) -> bool:
        if endpoint is None:
            return False
        try:
            async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
                response = await client.post(f"{endpoint}/v1/{path}", json=payload)
        except httpx.HTTPError:
            return False
        return response.status_code == 204

    async def report_install() -> None:
        async with lock:
            if endpoint and state.enabled and state.install_id and not state.recorded:
                if await send("installs", {"id": str(state.install_id)}):
                    updated = state.model_copy(update={"recorded": True})
                    save(updated)
                    state.recorded = True

    @router.get("")
    async def get_support(_user=Depends(current_user)):
        return status()

    @router.put("/install-sharing")
    async def set_consent(data: InstallConsent, _admin=Depends(admin_user)):
        nonlocal state
        if data.enabled and endpoint is None:
            raise HTTPException(503, "Install reporting is not configured for this build.")
        async with lock:
            updated = state.model_copy(update={
                "enabled": data.enabled,
                "install_id": state.install_id or (uuid4() if data.enabled else None),
            })
            try:
                save(updated)
            except OSError as exc:
                raise HTTPException(503, "Queryroom could not save the sharing preference.") from exc
            state = updated
        with suppress(OSError):
            await report_install()
        return status()

    @router.post("/feedback", status_code=204)
    async def send_feedback(data: Feedback, _user=Depends(current_user)):
        if not await send("feedback", {"message": data.message}):
            raise HTTPException(502, f"Feedback could not be sent. You can email {FEEDBACK_RECIPIENT}.")

    original_lifespan = app.router.lifespan_context

    async def retry_install():
        with suppress(OSError):
            await report_install()

    @asynccontextmanager
    async def lifespan(application):
        async with original_lifespan(application):
            report = asyncio.create_task(retry_install()) if state.enabled and not state.recorded and endpoint else None
            try:
                yield
            finally:
                if report:
                    report.cancel()
                    with suppress(asyncio.CancelledError):
                        await report

    app.router.lifespan_context = lifespan
    app.include_router(router)
