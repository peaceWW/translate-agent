from typing import Literal

from pydantic import BaseModel, Field


class LLMConfig(BaseModel):
    protected_terms: list[str] = Field(default_factory=list)
    provider: str = "deepseek"
    model: str = "DeepSeek-V4.1-Flash-1017"
    api_key: str = ""
    base_url: str = "http://192.168.21.199:8008/v1"
    max_tokens: int = 16384
    system_prompt: str = (
        "你是一位专业的学术论文翻译助手。请准确翻译学术内容，"
        "严格保留公式、数字、单位、引用编号、图表编号与专有名词。"
    )
    # Dedicated translation model — faster, translation-optimized.
    # Falls back to the main model if not configured.
    translation_model: str = ""          # e.g. "qwen-mt-plus"
    translation_base_url: str = ""       # e.g. "https://dashscope.aliyuncs.com/compatible-mode/v1"
    translation_api_key: str = ""        # separate API key if needed
    # Vision / multimodal model for page-level visual translation.
    # Falls back to the main model if not configured.
    vision_model: str = ""               # e.g. "qwen-vl-max", "gpt-4o"
    vision_base_url: str = ""
    vision_api_key: str = ""
    body_font: str = Field(default="yahei", pattern="^(yahei|simsun)$")
    translation_mode: Literal["auto", "text", "vision"] = "auto"
    vision_scale: float = 2.0            # page render DPI multiplier

    def effective_translation_config(self) -> "LLMConfig":
        """Return a config suitable for translation calls.

        If a dedicated translation model is configured, return a copy
        pointing to it; otherwise fall back to the main model.
        """
        if self.translation_model:
            return self.model_copy(update={
                "provider": f"translation-{self.provider}",
                "model": self.translation_model,
                "base_url": self.translation_base_url or self.base_url,
                "api_key": self.translation_api_key or self.api_key,
            })
        return self

    def effective_vision_config(self) -> "LLMConfig":
        """Return a config suitable for multimodal / vision translation calls."""
        if self.vision_model:
            return self.model_copy(update={
                "provider": f"vision-{self.provider}",
                "model": self.vision_model,
                "base_url": self.vision_base_url or self.base_url,
                "api_key": self.vision_api_key or self.api_key,
            })
        return self

    def has_vision_model(self) -> bool:
        """True when a dedicated vision model is configured or the main model looks multimodal."""
        if self.translation_mode != "auto":
            return self.translation_mode == "vision"
        name = (self.vision_model or self.model or "").lower()
        markers = ("deepseek-flash", "vl", "vision", "gpt-4o", "gpt-4.1", "gemini", "claude-3", "claude-4", "qwen2.5-vl")
        return bool(self.vision_model) or any(m in name for m in markers)
