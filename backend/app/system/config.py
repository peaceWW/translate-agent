from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.system.yaml_config import BACKEND_DIR, current_profile, settings_values_from_yaml


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings):
        return (init_settings, env_settings) if current_profile() == "local" else (init_settings,)

    config_dir: Path = BACKEND_DIR

    # Production defaults to SSO and fails closed until OIDC is configured.
    # AUTH_MODE selects the registered authentication provider.
    auth_mode: str = Field(default="sso", pattern="^[a-z][a-z0-9_]*$")
    # Comma-separated local usernames or user ids. Empty means no in-app admin.
    admin_usernames: str = ""
    ssl_cert_file: str = ""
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
    # STORAGE_BACKEND and MODEL_PROVIDER select registered implementations.
    storage_backend: str = Field(default="local", pattern="^[a-z][a-z0-9_]*$")
    model_provider: str = Field(default="openai_compat", pattern="^[a-z][a-z0-9_]*$")
    upload_translated_to_oss: bool = False
    s3_endpoint_url: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_bucket: str = "academic-translate-files"
    s3_region: str = "us-east-1"

    host: str = "0.0.0.0"
    port: int = Field(default=9010, ge=1, le=65535)
    # Deployed (uat/prd) profiles normally listen on loopback behind a proxy.
    # Single-machine installs may bind any address directly; opt in explicitly.
    allow_remote_bind: bool = False
    data_dir: Path = Path("./data")
    frontend_dist: Path | None = None
    cjk_sans_regular: str = ""
    cjk_sans_bold: str = ""
    cjk_serif_regular: str = ""
    cjk_serif_bold: str = ""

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

    # Unified model connection. Runtime reads these fields from the config file.
    llm_provider: str = "deepseek"
    llm_model: str = "DeepSeek-V4.1-Flash-1017"
    llm_api_key: str = ""
    llm_base_url: str = "http://192.168.21.199:8008/v1"
    llm_max_tokens: int = Field(default=16384, ge=1)
    llm_translation_mode: str = Field(default="auto", pattern="^(auto|text|vision)$")
    llm_body_font: str = Field(default="yahei", pattern="^(yahei|simsun)$")
    llm_vision_scale: float = Field(default=2.0, gt=0)
    log_project_name: str = "AcademicTranslate"
    log_dir: str = ""
    backend_log: str = ""
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_file_enabled: bool = True
    log_max_bytes: int = Field(default=10 * 1024 * 1024, ge=1024)
    log_backup_count: int = Field(default=5, ge=1, le=50)

    system_prompt: str = (
        "你是一位专业的学术论文翻译助手。请准确翻译学术内容，"
        "严格保留公式、数字、单位、引用编号、图表编号与专有名词，"
        "术语全文保持一致，不要擅自增删技术含义。"
    )

    def config_path(self, value: str | Path) -> Path:
        return (self.config_dir / value).resolve()

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def outputs_dir(self) -> Path:
        return self.data_dir / "outputs"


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
    values = settings_values_from_yaml()
    # Resolve file locations once from the YAML's directory.
    for field in ("frontend_dist", "system_prompt"):
        if not values.get(field):
            values.pop(field, None)
    settings = Settings(**values)
    settings.data_dir = settings.config_path(settings.data_dir)
    return settings
