"""Account identity, password handling and public roles."""
import hashlib
import secrets
from app.system.db.database import engine
from app.system.auth.repository import AccountRepository


def repository():
    return AccountRepository(engine)


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 600000).hex()
    return salt + ':' + digest


def admin_identities():
    from app.system.config import get_settings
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
