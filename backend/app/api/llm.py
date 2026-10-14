from __future__ import annotations

from fastapi import APIRouter

from app.models.schemas import LLMConfig
from app.services.llm import LLMService

router = APIRouter(prefix="/api/llm", tags=["llm"])
service = LLMService()


def mask_config(config: LLMConfig) -> LLMConfig:
    masked = config.model_copy()
    for field in ("api_key", "translation_api_key", "vision_api_key"):
        if getattr(masked, field):
            setattr(masked, field, "****")
    return masked


@router.get("/preset/deepseek")
async def get_deepseek_preset() -> LLMConfig:
    return mask_config(service.deepseek_config())


@router.get("/config")
@router.get("/config/raw")
async def get_config() -> LLMConfig:
    return mask_config(service.load_config())


@router.put("/config")
async def save_config(config: LLMConfig) -> LLMConfig:
    current = service.load_config()
    if "****" in (config.api_key or ""):
        config.api_key = current.api_key
    if "****" in (config.translation_api_key or ""):
        config.translation_api_key = current.translation_api_key
    if "****" in (config.vision_api_key or ""):
        config.vision_api_key = current.vision_api_key
    return mask_config(service.save_config(config))


@router.post("/test")
async def test_connection(config: LLMConfig | None = None):
    if config and config.api_key and "****" in config.api_key:
        current = service.load_config()
        config.api_key = current.api_key
    if config and config.vision_api_key and "****" in config.vision_api_key:
        current = service.load_config()
        config.vision_api_key = current.vision_api_key
    return await service.test_connection(config)
