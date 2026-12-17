"""Database schema and engine. Runtime upgrades are versioned by migrations."""
import os
from functools import lru_cache
from threading import RLock
from sqlalchemy import create_engine, MetaData, Table, Column, String, Integer, Text, BigInteger, UniqueConstraint
from app.core.config import get_settings

metadata = MetaData()
users = Table('users', metadata, Column('id', String(32), primary_key=True),
              Column('username', String(64), unique=True, nullable=False),
              Column('display_name', String(80), nullable=False), Column('password', String(256), nullable=False))
sessions = Table('sessions', metadata, Column('token', String(64), primary_key=True),
                 Column('user_id', String(32), nullable=False, index=True), Column('expires', Integer, nullable=False))
owned = Table('document_owners', metadata, Column('doc_id', String(32), primary_key=True),
              Column('user_id', String(32), nullable=False, index=True))
terms = Table('personal_terms', metadata, Column('id', String(32), primary_key=True),
              Column('user_id', String(32), nullable=False, index=True), Column('term', String(200), nullable=False))
global_config = Table('global_model_config', metadata, Column('id', Integer, primary_key=True, autoincrement=False),
                      Column('value', Text, nullable=False))
# Legacy table retained only for offline account cleanup.
configs = Table('personal_model_configs', metadata, Column('user_id', String(32), primary_key=True), Column('value', Text, nullable=False))
attempts = Table('login_attempts', metadata, Column('key', String(64), primary_key=True),
                 Column('count', Integer, nullable=False), Column('until', Integer, nullable=False))

files = Table('user_files', metadata,
    Column('id', String(32), primary_key=True),
    Column('doc_id', String(32), nullable=False, index=True),
    Column('user_id', String(32), nullable=False, index=True),
    Column('kind', String(16), nullable=False),
    Column('filename', String(255), nullable=False),
    Column('endpoint', String(255), nullable=False),
    Column('bucket', String(63), nullable=False),
    Column('object_key', String(512), nullable=False),
    Column('size_bytes', BigInteger, nullable=False),
    Column('sha256', String(64), nullable=False),
    Column('status', String(16), nullable=False),
    Column('created_at', String(40), nullable=False),
    UniqueConstraint('doc_id', 'kind', name='uq_user_files_doc_kind'))


# Identity mapping preserves the existing local primary key/ownership boundary.
oidc_identities = Table('oidc_identities', metadata,
    Column('identity_key', String(64), primary_key=True),
    Column('issuer', String(512), nullable=False), Column('subject', String(255), nullable=False),
    Column('user_id', String(32), nullable=False, unique=True))
oidc_sessions = Table('oidc_sessions', metadata,
    Column('token', String(64), primary_key=True), Column('issuer', String(512), nullable=False),
    Column('subject', String(255), nullable=False), Column('sid', String(255), nullable=False),
    Column('expires', Integer, nullable=False))
oidc_transactions = Table('oidc_transactions', metadata,
    Column('state', String(64), primary_key=True), Column('browser', String(64), nullable=False),
    Column('nonce', String(64), nullable=False), Column('verifier', String(128), nullable=False),
    Column('return_to', String(512), nullable=False), Column('expires', Integer, nullable=False))
oidc_replays = Table('oidc_replays', metadata,
    Column('jti', String(64), primary_key=True), Column('expires', Integer, nullable=False))
oidc_logout_transactions = Table('oidc_logout_transactions', metadata,
    Column('state', String(64), primary_key=True), Column('browser', String(64), nullable=False),
    Column('operation_id', String(24), nullable=False), Column('expires', Integer, nullable=False))
_initialization_lock = RLock()


@lru_cache(maxsize=1)
def _engine():
    url = os.environ.get('DATABASE_URL') or get_settings().database_url
    if not url:
        path = get_settings().data_dir.resolve()/'accounts.sqlite3'
        path.parent.mkdir(parents=True, exist_ok=True)
        url = 'sqlite:///' + str(path)
    result = create_engine(url, pool_pre_ping=True, hide_parameters=True,
                           connect_args={"connect_timeout": 10} if url.startswith("mysql") else {})
    from app.services.schema_migrations import upgrade
    upgrade(result, metadata)
    return result


def engine():
    with _initialization_lock:
        return _engine()
