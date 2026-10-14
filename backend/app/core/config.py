from functools import lru_cache
from pathlib import Path
from pydantic import Field

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = ""
    storage_backend: str = Field(default="local", pattern="^(local|s3)$")
    upload_translated_to_oss: bool = False
    s3_endpoint_url: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_bucket: str = "academic-translate-files"
    s3_region: str = "us-east-1"
    default_qwen_api_key: str = ""

    host: str = "0.0.0.0"
    port: int = 9010
    data_dir: Path = Path("./data")

    deepseek_api_key: str = "sk-08d6edbd8917497bb470a914c35f80a8"

    llm_provider: str = "deepseek"
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-flash"
    llm_max_tokens: int = 16384
    page_concurrency: int = Field(default=2, ge=1, le=3)
    page_prefetch: int = Field(default=4, ge=1, le=12)
    semantic_concurrency: int = Field(default=3, ge=1, le=6)
    llm_queue_timeout_seconds: float = Field(default=60, gt=0)
    llm_concurrency: int = Field(default=3, ge=1, le=12)
    llm_timeout_seconds: float = Field(default=120, gt=0)
    llm_request_budget_seconds: float = Field(default=150, gt=0)
    llm_max_retries: int = Field(default=1, ge=0, le=2)
    layout_only_uncertain: bool = True
    pdf_region_analysis: bool = True

    system_prompt: str = (
        "你是一位专业的学术论文翻译助手。请准确翻译学术内容，"
        "严格保留公式、数字、单位、引用编号、图表编号与专有名词，"
        "术语全文保持一致，不要擅自增删技术含义。"
    )

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def outputs_dir(self) -> Path:
        return self.data_dir / "outputs"

    @property
    def config_path(self) -> Path:
        return self.data_dir / "llm_config.json"


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)
    return settings
