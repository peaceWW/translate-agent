"""Load environment-specific YAML configuration into process settings."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

import yaml

PROFILES = ("local", "uat", "prd")
BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_NAME = "application.defaults.yml"
YAML_FIELDS = {
    ("app", "auth_mode"): "auth_mode",
    ("app", "model_provider"): "model_provider",
    ("app", "storage_backend"): "storage_backend",
    ("app", "admin_usernames"): "admin_usernames",
    ("server", "host"): "host",
    ("server", "port"): "port",
    ("server", "allow_remote_bind"): "allow_remote_bind",
    ("server", "data_dir"): "data_dir",
    ("server", "frontend_dist"): "frontend_dist",
    ("log", "dir"): "log_dir",
    ("log", "project_name"): "log_project_name",
    ("log", "backend_log"): "backend_log",
    ("log", "level"): "log_level",
    ("log", "file_enabled"): "log_file_enabled",
    ("log", "max_bytes"): "log_max_bytes",
    ("log", "backup_count"): "log_backup_count",
    ("oidc", "issuer_uri"): "oidc_issuer_uri",
    ("oidc", "client_id"): "oidc_client_id",
    ("oidc", "client_secret"): "oidc_client_secret",
    ("oidc", "app_public_url"): "app_public_url",
    ("oidc", "session_seconds"): "oidc_session_seconds",
    ("oidc", "portal_login_url"): "portal_login_url",
    ("oidc", "portal_allowed_origin"): "portal_allowed_origin",
    ("oidc", "ssl_cert_file"): "ssl_cert_file",
    ("database", "url"): "database_url",
    ("s3", "endpoint_url"): "S3_ENDPOINT_URL",
    ("s3", "access_key"): "S3_ACCESS_KEY",
    ("s3", "secret_key"): "S3_SECRET_KEY",
    ("s3", "bucket"): "S3_BUCKET",
    ("s3", "region"): "S3_REGION",
    ("s3", "upload_translated_to_oss"): "upload_translated_to_oss",
    ("llm", "provider"): "llm_provider",
    ("llm", "model"): "llm_model",
    ("llm", "api_key"): "llm_api_key",
    ("llm", "base_url"): "llm_base_url",
    ("llm", "max_tokens"): "llm_max_tokens",
    ("llm", "translation_mode"): "llm_translation_mode",
    ("llm", "body_font"): "llm_body_font",
    ("llm", "vision_scale"): "llm_vision_scale",
    ("llm", "system_prompt"): "system_prompt",
    ("llm", "timeout_seconds"): "llm_timeout_seconds",
    ("llm", "request_budget_seconds"): "llm_request_budget_seconds",
    ("llm", "max_retries"): "llm_max_retries",
    ("llm", "concurrency"): "llm_concurrency",
    ("llm", "queue_timeout_seconds"): "llm_queue_timeout_seconds",
    ("llm", "failure_threshold"): "llm_failure_threshold",
    ("llm", "failure_cooldown_seconds"): "llm_failure_cooldown_seconds",
    ("llm", "probe_timeout_seconds"): "llm_probe_timeout_seconds",
    ("llm", "health_ttl_seconds"): "llm_health_ttl_seconds",
    ("llm", "health_failure_ttl_seconds"): "llm_health_failure_ttl_seconds",
    ("runtime", "snapshot_max_pending"): "snapshot_max_pending",
    ("runtime", "page_concurrency"): "page_concurrency",
    ("runtime", "page_prefetch"): "page_prefetch",
    ("runtime", "semantic_concurrency"): "semantic_concurrency",
    ("pdf", "region_analysis"): "pdf_region_analysis",
    ("pdf", "layout_llm_enabled"): "layout_llm_enabled",
    ("pdf", "layout_only_uncertain"): "layout_only_uncertain",
    ("pdf", "layout_annotate_images"): "layout_annotate_images",
    ("fonts", "cjk_sans_regular"): "cjk_sans_regular",
    ("fonts", "cjk_sans_bold"): "cjk_sans_bold",
    ("fonts", "cjk_serif_regular"): "cjk_serif_regular",
    ("fonts", "cjk_serif_bold"): "cjk_serif_bold",
}
LLM_YAML_FIELDS = {
    "provider": "provider",
    "model": "model",
    "api_key": "api_key",
    "base_url": "base_url",
    "max_tokens": "max_tokens",
    "translation_mode": "translation_mode",
    "body_font": "body_font",
    "vision_scale": "vision_scale",
    "system_prompt": "system_prompt",
}

def current_profile() -> str:
    raw = (os.environ.get("APP_PROFILE") or "local").strip().lower()
    if raw not in PROFILES:
        raise ValueError("APP_PROFILE 必须是 local、uat 或 prd")
    return raw


def env_overrides_allowed() -> bool:
    """Local development lets ``HOST``/``PORT``/``DATABASE_URL`` override the YAML.

    The packaged single-machine service sets ``APP_CONFIG_STRICT=1`` so a login
    shell variable (tcsh always exports ``HOST``) cannot silently change the
    listening address.
    """
    return os.environ.get("APP_CONFIG_STRICT", "").strip().lower() not in {"1", "true", "yes", "on"}


def writable_config_file_path() -> Path:
    profile = current_profile()
    override = os.environ.get("APP_CONFIG_FILE", "").strip() if profile == "local" else ""
    if override:
        path = Path(override)
        if path.resolve() != (BACKEND_DIR / DEFAULT_CONFIG_NAME).resolve():
            return path
    return BACKEND_DIR / f"application-{profile}.yml"


def config_file_path() -> Path:
    target = writable_config_file_path()
    if target.is_file():
        return target
    default = BACKEND_DIR / DEFAULT_CONFIG_NAME
    if target == BACKEND_DIR / "application-local.yml" and default.is_file():
        return default
    raise FileNotFoundError(f"缺少配置文件: {target}")


def load_yaml_file(path: Path) -> dict[str, Any]:
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        raise ValueError(f"YAML 格式错误: {path}") from None
    if not isinstance(loaded, dict):
        raise ValueError(f"配置文件必须是 YAML 映射: {path}")
    return loaded


def settings_values_from_yaml() -> dict[str, Any]:
    path = config_file_path().resolve()
    payload = load_yaml_file(path)
    profile = current_profile()
    if payload.get("profile", profile) != profile:
        raise ValueError(f"YAML 的 profile 与所选环境不一致: {path}")
    values: dict[str, Any] = {}
    for (section, key), field in YAML_FIELDS.items():
        section_values = payload.get(section, {})
        if not isinstance(section_values, dict):
            raise ValueError(f"配置段 {section} 必须是 YAML 映射: {path}")
        if key in section_values and section_values[key] is not None:
            values[field] = section_values[key]
    if profile == "local" and env_overrides_allowed():
        # Keep explicitly supplied developer/CI overrides. Deployed profiles use YAML.
        for field in tuple(values):
            if field.upper() in os.environ:
                del values[field]
    values["config_dir"] = path.parent
    return values


def _updated_section_yaml(text: str, section: str, updates: dict[str, Any]) -> str:
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    model = next((value for key, value in root.value if key.value == section), None)
    if model is None:
        return text.rstrip() + "\n\n" + yaml.safe_dump({section: updates}, allow_unicode=True)
    if model.flow_style:
        values = yaml.safe_load(text)[section]
        values.update(updates)
        rendered = yaml.safe_dump(values, allow_unicode=True, default_flow_style=True, width=999999).strip()
        return text[:model.start_mark.index] + rendered + text[model.end_mark.index:]

    pending = updates.copy()
    edits = []
    for key, value in model.value:
        if key.value not in pending:
            continue
        start, end = value.start_mark.index, value.end_mark.index
        rendered = json.dumps(pending.pop(key.value), ensure_ascii=False)
        if start == end and text[start - 1] == ":":
            rendered = " " + rendered
        if end != start and value.end_mark.column == 0:
            rendered += "\n"
        edits.append((start, end, rendered))
    if pending:
        end = model.end_mark.index
        padding = "" if text[end - 1] == "\n" else "\n"
        indent = " " * model.start_mark.column
        lines = "".join(f"{indent}{key}: {json.dumps(value, ensure_ascii=False)}\n"
                        for key, value in pending.items())
        edits.append((end, end, padding + lines))
    for start, end, rendered in reversed(edits):
        text = text[:start] + rendered + text[end:]
    return text


def _replace_file(target: Path, text: str) -> Path:
    # Replace within the configuration directory so a failed write keeps the old file.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(text)
            stream.close()
            temporary.chmod(target.stat().st_mode & 0o777 if target.is_file() else 0o600)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    return target


def save_llm_yaml(values: dict[str, Any], path: Path | None = None) -> Path:
    target = path or writable_config_file_path()
    source = target if target.is_file() else config_file_path()
    updates = {field: values[field] for field in LLM_YAML_FIELDS if field in values}
    return _replace_file(target, _updated_section_yaml(source.read_text(encoding="utf-8"), "llm", updates))


def save_config_section(section: str, values: dict[str, Any], path: Path | None = None) -> Path:
    """Persist a top-level YAML section while keeping comments and layout.

    Used by the single-machine installer to write fonts, port and data paths.
    """
    target = path or writable_config_file_path()
    source = target if target.is_file() else config_file_path()
    return _replace_file(target, _updated_section_yaml(source.read_text(encoding="utf-8"), section, values))
