"""Compatibility facade for account persistence; HTTP authentication lives in api.auth."""
import hashlib
import secrets
from app.core.config import get_settings
from app.services.database import engine, metadata, users, sessions, owned, terms, configs, attempts, files
from app.services.account_repository import AccountRepository


def repository():
    return AccountRepository(engine)


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 600000).hex()
    return salt + ':' + digest


def public_user(row):
    return {k: row[k] for k in ('id', 'username', 'display_name')}


def term_snapshot(user_id):
    return repository().term_snapshot(user_id)


QWEN_URL = 'https://dashscope.aliyuncs.com/compatible-mode/v1'


def default_user_config():
    from app.models.schemas import LLMConfig
    return LLMConfig(provider='qwen', model='qwen-plus', base_url=QWEN_URL,
                     api_key=get_settings().default_qwen_api_key, vision_model='qwen-vl-max')


def user_config(user_id):
    from app.models.schemas import LLMConfig
    value = repository().get_or_create_model_config(user_id, lambda: default_user_config().model_dump_json())
    return LLMConfig.model_validate_json(value)


def save_user_config(user_id, cfg):
    repository().save_model_config(user_id, cfg.model_dump_json())
