"""Account/session/ownership storage. DATABASE_URL selects MySQL in deployment."""
import hashlib
import os
import secrets
import time
from functools import lru_cache
from sqlalchemy import (create_engine, MetaData, Table, Column, String, Integer, Text,
                        select, delete, update)
from fastapi import HTTPException, Request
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
configs = Table('personal_model_configs', metadata, Column('user_id', String(32), primary_key=True), Column('value', Text, nullable=False))
attempts = Table('login_attempts', metadata, Column('key', String(64), primary_key=True),
                 Column('count', Integer, nullable=False), Column('until', Integer, nullable=False))

@lru_cache(maxsize=1)
def engine():
    url = os.environ.get('DATABASE_URL') or get_settings().database_url
    if not url:
        path = get_settings().data_dir.resolve()/'accounts.sqlite3'
        url = 'sqlite:///' + str(path)
    result = create_engine(url, pool_pre_ping=True, hide_parameters=True,
                           connect_args={"connect_timeout": 10} if url.startswith("mysql") else {})
    metadata.create_all(result)
    return result


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 600000).hex()
    return salt + ':' + digest


def public_user(row):
    return {k: row[k] for k in ('id', 'username', 'display_name')}


def current_user(request: Request):
    if hasattr(request.state, 'user'):
        return request.state.user
    token = request.cookies.get('academic_session', '')
    digest = hashlib.sha256(token.encode()).hexdigest()
    with engine().begin() as db:
        row = db.execute(select(users).join(sessions, users.c.id == sessions.c.user_id)
                         .where(sessions.c.token == digest, sessions.c.expires > int(time.time()))).mappings().first()
    if not row:
        raise HTTPException(401, '请先登录')
    request.state.user = public_user(row)
    return request.state.user


def require_owner(user_id, doc_id):
    with engine().connect() as db:
        found = db.execute(select(owned.c.doc_id).where(owned.c.doc_id == doc_id, owned.c.user_id == user_id)).first()
    if not found:
        raise HTTPException(404, '文档不存在')


def document_access(request: Request):
    user = current_user(request)
    doc_id = request.path_params.get('doc_id')
    if doc_id:
        require_owner(user['id'], doc_id)
    return user


def term_snapshot(user_id):
    with engine().connect() as db:
        return list(db.execute(select(terms.c.term).where(terms.c.user_id == user_id)).scalars())


QWEN_URL = 'https://dashscope.aliyuncs.com/compatible-mode/v1'


def default_user_config():
    from app.models.schemas import LLMConfig
    return LLMConfig(provider='qwen', model='qwen-plus', base_url=QWEN_URL,
                     api_key=get_settings().default_qwen_api_key, vision_model='qwen-vl-max')


def user_config(user_id):
    from app.models.schemas import LLMConfig
    with engine().begin() as db:
        # Serialize initialization and saves per account on MySQL.
        db.execute(select(users.c.id).where(users.c.id == user_id).with_for_update()).first()
        value = db.execute(select(configs.c.value).where(configs.c.user_id == user_id)).scalar()
        if value:
            return LLMConfig.model_validate_json(value)
        cfg = default_user_config()
        db.execute(configs.insert().values(user_id=user_id, value=cfg.model_dump_json()))
        return cfg


def save_user_config(user_id, cfg):
    with engine().begin() as db:
        db.execute(select(users.c.id).where(users.c.id == user_id).with_for_update()).first()
        value = db.execute(select(configs.c.user_id).where(configs.c.user_id == user_id)).first()
        if value:
            db.execute(update(configs).where(configs.c.user_id == user_id).values(value=cfg.model_dump_json()))
        else:
            db.execute(configs.insert().values(user_id=user_id, value=cfg.model_dump_json()))
