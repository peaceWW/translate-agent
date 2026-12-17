"""Compatibility facade for account persistence; HTTP authentication lives in api.auth."""
import hashlib
import secrets
from app.services.database import engine, metadata, users, sessions, owned, terms, attempts, files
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


def global_model_config():
    from app.models.schemas import LLMConfig
    cfg = LLMConfig.model_validate_json(repository().model_config())
    if not {'model', 'base_url'} <= cfg.model_fields_set or not cfg.model.strip() or not cfg.base_url.strip():
        raise ValueError('Missing global model or endpoint')
    for prefix in ('translation_', 'vision_'):
        for field in ('model', 'base_url', 'api_key'):
            setattr(cfg, prefix + field, getattr(cfg, field))
    cfg.protected_terms = []
    return cfg
