"""Ordered, idempotent schema upgrades for new and pre-versioned databases."""
from sqlalchemy import MetaData, Table, Column, Integer, String, select, inspect

versions = Table('schema_versions', MetaData(), Column('version', Integer, primary_key=True),
                 Column('description', String(200), nullable=False))
LATEST_VERSION = 4


def upgrade(engine, metadata):
    # Deployment runs one writer. Version is recorded only after all DDL succeeds.
    versions.metadata.create_all(engine)
    with engine.connect() as db:
        applied = set(db.execute(select(versions.c.version)).scalars())
    if any(v > LATEST_VERSION for v in applied):
        raise RuntimeError('数据库版本比当前程序新，请勿使用旧版本写入')
    if 1 not in applied:
        metadata.create_all(engine)
        inspector = inspect(engine)
        for table in metadata.sorted_tables:
            actual = {c['name'] for c in inspector.get_columns(table.name)}
            if not set(table.columns.keys()).issubset(actual):
                raise RuntimeError(f'旧数据库表 {table.name} 缺少列，不能自动标记迁移成功')
        with engine.begin() as db:
            db.execute(versions.insert().values(version=1, description='baseline accounts and object metadata'))

    if 2 not in applied:
        # Additive, retryable DDL for both SQLite and MySQL. Never delete accounts
        # during startup: destructive reset is an explicit offline operation.
        for name in ('oidc_identities', 'oidc_sessions', 'oidc_transactions', 'oidc_replays'):
            metadata.tables[name].create(engine, checkfirst=True)
        with engine.begin() as db:
            db.execute(versions.insert().values(version=2, description='OIDC identities, sessions and single-use transactions'))

    if 3 not in applied:
        metadata.tables['oidc_logout_transactions'].create(engine, checkfirst=True)
        with engine.begin() as db:
            db.execute(versions.insert().values(version=3, description='Browser-bound single-use OIDC logout transactions'))

    if 4 not in applied:
        initialize_global_config(engine, metadata)
        with engine.begin() as db:
            db.execute(versions.insert().values(version=4, description='Shared model configuration'))


def initialize_global_config(engine, metadata):
    # Can be staged before deployment while v3 workers still use the previous schema.
    from app.system.model.schema import LLMConfig
    table = metadata.tables['global_model_config']
    table.create(engine, checkfirst=True)
    with engine.begin() as db:
        if db.execute(select(table.c.id).where(table.c.id == 1)).first() is None:
            db.execute(table.insert().values(id=1, value=LLMConfig().model_dump_json()))
