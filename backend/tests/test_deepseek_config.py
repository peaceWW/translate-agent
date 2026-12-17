import unittest
from unittest.mock import patch
from sqlalchemy import create_engine
from app.api.llm import mask_config
from app.services.database import metadata, global_config
from app.services.schema_migrations import upgrade, initialize_global_config
from app.services.llm import LLMService


class SharedConfigTests(unittest.TestCase):
    def test_migration_preserves_changes_and_frozen_snapshot(self):
        engine = create_engine('sqlite://')
        upgrade(engine, metadata)
        with patch('app.services.accounts.engine', return_value=engine):
            service = LLMService()
            frozen = service.load_config()
            self.assertEqual(frozen.base_url, 'http://192.168.21.199:8008/v1')
            changed = frozen.model_copy(update={'model': 'changed', 'api_key': 'private'})
            with engine.begin() as db:
                db.execute(global_config.update().values(value=changed.model_dump_json()))
            initialize_global_config(engine, metadata)
            upgrade(engine, metadata)
            current = service.load_config()
            self.assertEqual(current.translation_model, 'changed')
            self.assertEqual(current.vision_model, 'changed')
            self.assertNotIn('private', mask_config(current).model_dump_json())
            self.assertEqual(frozen.model, 'DeepSeek-V4.1-Flash-1017')
