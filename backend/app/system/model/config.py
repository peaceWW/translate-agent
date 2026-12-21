"""Load and persist the unified model configuration from the YAML file."""
from __future__ import annotations

from threading import Lock

from app.system import config as app_config
from app.system.yaml_config import save_llm_yaml
from app.system.model.schema import LLMConfig

KEY_FIELDS = ("api_key", "translation_api_key", "vision_api_key")
_config_lock = Lock()


def load_model_config() -> LLMConfig:
    settings = app_config.get_settings()
    cfg = LLMConfig(
        provider=settings.llm_provider,
        model=settings.llm_model,
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        max_tokens=settings.llm_max_tokens,
        system_prompt=settings.system_prompt,
        translation_mode=settings.llm_translation_mode,
        body_font=settings.llm_body_font,
        vision_scale=settings.llm_vision_scale,
    )
    if not cfg.model.strip() or not cfg.base_url.strip():
        raise ValueError("Missing global model or endpoint")
    for prefix in ("translation_", "vision_"):
        for field in ("model", "base_url", "api_key"):
            setattr(cfg, prefix + field, getattr(cfg, field))
    cfg.protected_terms = []
    return cfg


def save_model_config(payload) -> LLMConfig:
    with _config_lock:
        current = load_model_config()
        incoming = payload if isinstance(payload, LLMConfig) else LLMConfig.model_validate(payload)
        updates = incoming.model_dump()
        for field in KEY_FIELDS:
            value = str(updates.get(field) or "")
            if not value or value == "****":
                updates[field] = getattr(current, field)
        saved = LLMConfig.model_validate(updates)
        if not saved.model.strip() or not saved.base_url.strip():
            raise ValueError("Missing global model or endpoint")
        save_llm_yaml({
            "provider": saved.provider,
            "model": saved.model,
            "api_key": saved.api_key,
            "base_url": saved.base_url,
            "max_tokens": saved.max_tokens,
            "translation_mode": saved.translation_mode,
            "body_font": saved.body_font,
            "vision_scale": saved.vision_scale,
            "system_prompt": saved.system_prompt,
        })
        app_config.get_settings.cache_clear()
        return load_model_config()
