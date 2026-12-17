"""Stage shared settings without advancing the running application's schema version."""
from sqlalchemy import create_engine, select
from app.core.config import get_settings
from app.services.database import metadata, global_config
from app.services.schema_migrations import initialize_global_config, versions
from app.models.schemas import LLMConfig


def main():
    engine = create_engine(get_settings().database_url, hide_parameters=True)
    with engine.connect() as db:
        if max(db.execute(select(versions.c.version)).scalars()) not in (3, 4):
            raise RuntimeError('Expected schema v3 or v4')
    initialize_global_config(engine, metadata)
    with engine.connect() as db:
        cfg = LLMConfig.model_validate_json(db.execute(
            select(global_config.c.value).where(global_config.c.id == 1)).scalar_one())
        print(cfg.model, cfg.base_url, 'key configured:', bool(cfg.api_key))


if __name__ == '__main__':
    main()
