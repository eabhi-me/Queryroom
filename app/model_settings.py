from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import rate_limit
from app.config import Settings
from app.llm import BUILTIN_URLS, ModelTarget, normalize_endpoint
from app.models import ModelConfiguration, User
from app.plans import FieldInfo, ObjectInfo, PolicyError, validate_plan
from app.security import admin_user, audit, db_session
from app.workflows import generation_failure, make_generator


router = APIRouter(prefix="/api/llm-settings")


class ModelInput(BaseModel):
    provider: Literal["environment", "openai", "gemini", "ollama", "compatible"]
    model: str | None = Field(None, max_length=200)
    base_url: str | None = Field(None, max_length=1000)
    api_key: SecretStr | None = Field(None, max_length=2000)
    clear_key: bool = False


def config_view(record: ModelConfiguration | None, settings: Settings):
    active = record.active_provider if record else "environment"
    profiles = record.profiles if record else {}
    effective_provider = active
    effective_model = profiles[active]["model"] if active in profiles else None
    if active == "environment":
        effective_provider = "openai" if settings.openai_api_key else "demo" if settings.enable_demo_seed else None
        effective_model = settings.llm_model if settings.openai_api_key else None
    return {
        "active_provider": active, "effective_provider": effective_provider, "effective_model": effective_model,
        "environment_openai_key": bool(settings.openai_api_key), "environment_model": settings.llm_model,
        "profiles": {
            name: {"model": profile["model"], "base_url": profile["base_url"], "has_key": bool(profile["key_secret"])}
            for name, profile in profiles.items()
        },
    }


def target_from_profile(provider, profile: dict, settings: Settings) -> ModelTarget:
    secret = profile["key_secret"]
    key = SecretStr(settings.cipher.decrypt(secret.encode()).decode()) if secret else None
    if provider == "openai" and key is None:
        key = settings.openai_api_key
    return ModelTarget(provider, profile["model"], key, profile["base_url"])


async def configured_target(db: AsyncSession, settings: Settings) -> ModelTarget | None:
    record = await db.get(ModelConfiguration, 1)
    if not record or record.active_provider == "environment":
        return None
    target = target_from_profile(record.active_provider, record.profiles[record.active_provider], settings)
    if target.provider in BUILTIN_URLS and not target.api_key:
        raise HTTPException(503, "Ask an administrator to configure the active model's API key.")
    return target


def build_profile(data: ModelInput, record: ModelConfiguration | None, settings: Settings) -> dict:
    provider = data.provider
    model = (data.model or "").strip()
    if not model or any(not char.isprintable() for char in model):
        raise HTTPException(422, "Enter the model ID supplied by the provider.")
    if provider in BUILTIN_URLS:
        if data.base_url:
            raise HTTPException(422, "Select OpenAI-compatible to use a custom API URL.")
        endpoint = BUILTIN_URLS[provider]
    else:
        try:
            endpoint = normalize_endpoint(data.base_url or "")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    existing = record.profiles.get(provider, {}) if record else {}
    key_secret = existing.get("key_secret")
    entered_key = data.api_key.get_secret_value().strip() if data.api_key else ""
    if data.clear_key:
        if entered_key:
            raise HTTPException(422, "Choose whether to replace or clear the saved key.")
        key_secret = None
    elif entered_key:
        if not entered_key.isascii() or not entered_key.isprintable() or any(char.isspace() for char in entered_key):
            raise HTTPException(422, "Enter an API key without spaces or control characters.")
        key_secret = settings.cipher.encrypt(entered_key.encode()).decode()
    elif key_secret and existing["base_url"] != endpoint:
        raise HTTPException(422, "Enter a new key or clear the saved key when changing the API URL.")
    if provider in BUILTIN_URLS and not key_secret and not (provider == "openai" and settings.openai_api_key):
        raise HTTPException(422, "Enter an API key for this provider.")
    return {"model": model, "base_url": endpoint, "key_secret": key_secret}


@router.get("")
async def get_settings(request: Request, _admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session)):
    return config_view(await db.get(ModelConfiguration, 1), request.app.state.settings)


@router.put("")
async def save_settings(
    data: ModelInput, request: Request, admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session),
):
    settings = request.app.state.settings
    record = await db.scalar(select(ModelConfiguration).where(ModelConfiguration.id == 1).with_for_update())
    if not record:
        record = ModelConfiguration(id=1, active_provider="environment", profiles={})
        db.add(record)
    if data.provider != "environment":
        profile = build_profile(data, record, settings)
        record.profiles = {**record.profiles, data.provider: profile}
    record.active_provider = data.provider
    audit(db, "model.settings_saved", admin.id)
    await db.commit()
    return config_view(record, settings)


@router.post("/test")
async def test_settings(
    data: ModelInput, request: Request, admin: User = Depends(admin_user), db: AsyncSession = Depends(db_session),
):
    await rate_limit(request, f"model-test:{admin.id}", 8, 60)
    settings = request.app.state.settings
    if data.provider == "environment":
        if not settings.openai_api_key:
            raise HTTPException(422, "Select and configure a live provider to test a model.")
        target = ModelTarget("openai", settings.llm_model, settings.openai_api_key, BUILTIN_URLS["openai"])
    else:
        record = await db.get(ModelConfiguration, 1)
        profile = build_profile(data, record, settings)
        target = target_from_profile(data.provider, profile, settings)
    catalog = {"inventory": ObjectInfo(fields={"id": FieldInfo(type="INTEGER", nullable=False)}, primary_key=["id"])}
    await db.rollback()
    try:
        result = await make_generator(settings, target).ainvoke({
            "question": "List the id field from the inventory table.",
            "engine": "postgresql", "write_enabled": False,
            "schema": {name: info.model_dump() for name, info in catalog.items()},
        })
        plan = result["proposal"].plan
        if plan is None:
            raise PolicyError("The model did not generate a query plan.")
        validate_plan(plan, catalog, "postgresql", False)
    except Exception as exc:
        status, message = generation_failure(exc, target.provider)
        raise HTTPException(status, message) from None
    return {"provider": target.provider, "model": target.model}
