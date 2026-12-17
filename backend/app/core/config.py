from functools import lru_cache
from pathlib import Path
from pydantic import Field, model_validator
from urllib.parse import urlsplit

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # dev 分支仅用于本地启动测试：默认本地账号登录，跳过单点登录。
    # 生产（main）默认 sso 并在未配置 OIDC 时拒绝启动；部署不得使用 dev 分支，
    # 合并 dev 回 main 前必须把本默认值恢复为 "sso"。
    auth_mode: str = Field(default="local", pattern="^(sso|local)$")
    oidc_issuer_uri: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    app_public_url: str = ""
    oidc_session_seconds: int = Field(default=300, ge=30, le=300)
    portal_login_url: str = ""
    portal_allowed_origin: str = "https://192.168.21.121:5050"

    @model_validator(mode='after')
    def validate_portal_login(self):
        if self.portal_login_url:
            portal_login_url(self)
        return self

    database_url: str = ""
    storage_backend: str = Field(default="local", pattern="^(local|s3)$")
    upload_translated_to_oss: bool = False
    s3_endpoint_url: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_bucket: str = "academic-translate-files"
    s3_region: str = "us-east-1"

    host: str = "0.0.0.0"
    port: int = 9010
    data_dir: Path = Path("./data")

    deepseek_api_key: str = "sk-08d6edbd8917497bb470a914c35f80a8"

    llm_provider: str = "deepseek"
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-flash"
    llm_max_tokens: int = 16384
    # Throughput budget: page preparation is LLM-bound, so page/LLM concurrency
    # dominate wall time. Measured runs saturated at ~2 in-flight requests with
    # the old defaults (page 2 / llm 3); 4 pages × ~2 serial calls each keeps
    # the 6-request LLM budget busy without unbounded API pressure.
    snapshot_max_pending: int = Field(default=32, ge=1, le=1024)
    page_concurrency: int = Field(default=4, ge=1, le=8)
    page_prefetch: int = Field(default=8, ge=1, le=24)
    semantic_concurrency: int = Field(default=4, ge=1, le=8)
    llm_queue_timeout_seconds: float = Field(default=60, gt=0)
    llm_concurrency: int = Field(default=6, ge=1, le=16)
    # Local geometry and style rules suffice for routine pages.
    layout_llm_enabled: bool = False
    # Send the rendered page image to the layout annotator. Text-only annotation
    # (bbox/font/bold/align payload) is ~2-3x faster; enable if ambiguous pages
    # need visual confirmation of hierarchy.
    layout_annotate_images: bool = False
    llm_timeout_seconds: float = Field(default=120, gt=0)
    llm_request_budget_seconds: float = Field(default=150, gt=0)
    llm_max_retries: int = Field(default=1, ge=0, le=2)
    # Circuit breaker: after this many consecutive transport-level failures
    # (timeout / API error / queue timeout) reject new requests instantly for
    # the cooldown window, so an endpoint outage fails the run in seconds
    # instead of burning the full request budget on every page.
    llm_failure_threshold: int = Field(default=6, ge=1, le=20)
    llm_failure_cooldown_seconds: float = Field(default=120, gt=0, le=600)
    # Availability probing: one tiny chat request used by /api/llm/health and
    # the pre-flight check before each run. Results are cached so polling the
    # UI never hammers the endpoint; a down endpoint is re-checked sooner.
    llm_probe_timeout_seconds: float = Field(default=15, gt=0, le=60)
    llm_health_ttl_seconds: float = Field(default=60, gt=0, le=600)
    llm_health_failure_ttl_seconds: float = Field(default=15, gt=0, le=120)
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


def portal_login_url(settings):
    # Deployment-controlled origin allowlist. Request parameters never select the destination.
    target, origin = urlsplit(settings.portal_login_url), urlsplit(settings.portal_allowed_origin)
    if (origin.scheme != 'https' or not origin.hostname or origin.username or origin.password
        or origin.path or origin.query or origin.fragment
        or target.scheme != 'https' or target.netloc != origin.netloc
        or target.username or target.password or target.path != '/signin'
        or target.query != 'reauth=1' or target.fragment
        or any(ord(c) <= 32 for c in settings.portal_login_url+settings.portal_allowed_origin)
        or chr(92) in settings.portal_login_url+settings.portal_allowed_origin):
        raise ValueError('PORTAL_LOGIN_URL must be the allowed HTTPS portal /signin?reauth=1')
    return settings.portal_login_url


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    return settings
