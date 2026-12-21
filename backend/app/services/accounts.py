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


def admin_identities():
    from app.core.config import get_settings
    raw = get_settings().admin_usernames
    return {item.strip().lower() for item in raw.split(',') if item.strip()}


def is_admin(row):
    names = admin_identities()
    if not names or not row:
        return False
    return row.get('username', '').lower() in names or row.get('id', '').lower() in names


def public_user(row):
    user = {k: row[k] for k in ('id', 'username', 'display_name')}
    user['role'] = 'admin' if is_admin(row) else 'user'
    return user


def save_global_model_config(payload):
    from app.models.schemas import LLMConfig
    current = global_model_config()
    incoming = payload if isinstance(payload, LLMConfig) else LLMConfig.model_validate(payload)
    updates = incoming.model_dump()
    for field in ('api_key', 'translation_api_key', 'vision_api_key'):
        value = str(updates.get(field) or '')
        if not value or value == '****':
            updates[field] = getattr(current, field)
    saved = LLMConfig.model_validate(updates)
    if not saved.model.strip() or not saved.base_url.strip():
        raise ValueError('Missing global model or endpoint')
    repository().save_model_config(saved.model_dump_json())
    return global_model_config()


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
