import json
import tempfile
import unittest
from pathlib import Path
from sqlalchemy import create_engine, select, func
from app.core.config import Settings
from app.services.database import metadata, users, owned, terms, sessions
from app.services.schema_migrations import upgrade
from scripts.reset_for_sso import reset

class ResetTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.data=self.root/'data';self.data.mkdir()
        (self.data/'docs'/'paper').mkdir(parents=True)
        (self.data/'docs'/'paper'/'source.pdf').write_bytes(b'private-paper')
        (self.data/'documents.json').write_text('[{"doc_id":"paper","status":"completed"}]')
        self.db=create_engine('sqlite:///'+str(self.root/'test.sqlite'))
        upgrade(self.db,metadata)
        with self.db.begin() as c:
            c.execute(users.insert().values(id='old',username='old',display_name='old',password='hash'))
            c.execute(owned.insert().values(doc_id='paper',user_id='old'))
            c.execute(terms.insert().values(id='term',user_id='old',term='private'))
        self.settings=Settings(auth_mode='sso',data_dir=self.data)
        self.addCleanup(self.temp.cleanup);self.addCleanup(self.db.dispose)

    def test_offline_reset_backs_up_then_clears_known_assets_and_accounts(self):
        backup=self.root/'backup'
        result=reset(self.db,self.settings,backup,self.db.url.database,True)
        self.assertTrue(result['applied'])
        self.assertFalse((self.data/'docs').exists())
        self.assertEqual(json.loads((self.data/'documents.json').read_text()),[])
        snapshot=json.loads((backup/'database.json').read_text())
        self.assertEqual(snapshot['users'][0]['id'],'old')
        self.assertTrue((backup/'data.tar.gz').exists())
        self.assertFalse(any(result['after'].values()))

    def test_dry_run_wrong_database_and_nested_backup_never_delete(self):
        self.assertFalse(reset(self.db,self.settings,self.root/'backup',self.db.url.database)['applied'])
        with self.assertRaises(ValueError):reset(self.db,self.settings,self.root/'backup','other',True)
        with self.assertRaises(ValueError):reset(self.db,self.settings,self.data/'backup',self.db.url.database,True)
        self.assertTrue((self.data/'docs'/'paper'/'source.pdf').exists())

    def test_running_task_refuses_and_preserves_users(self):
        (self.data/'documents.json').write_text('[{"doc_id":"paper","status":"translating"}]')
        with self.assertRaises(ValueError):reset(self.db,self.settings,self.root/'backup',self.db.url.database,True)
        with self.db.connect() as c:self.assertEqual(c.execute(select(func.count()).select_from(users)).scalar(),1)
