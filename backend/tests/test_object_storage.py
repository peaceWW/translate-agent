import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from botocore.exceptions import ClientError
from sqlalchemy import create_engine, select
from app.core.config import Settings
from app.services import accounts
from app.services.object_storage import ObjectFiles
from scripts.migrate_files_to_oss import migrate
import test_accounts_privacy as privacy


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.fail_put = self.fail_delete = False

    def put_object(self, Bucket, Key, Body, **kwargs):
        if self.fail_put:
            raise OSError('upload unavailable')
        self.objects[Bucket, Key] = Body

    def get_object(self, Bucket, Key):
        return {'Body': io.BytesIO(self.objects[Bucket, Key])}

    def download_file(self, bucket, key, filename):
        Path(filename).write_bytes(self.objects[bucket, key])

    def delete_object(self, Bucket, Key):
        if self.fail_delete:
            raise OSError('delete unavailable')
        self.objects.pop((Bucket, Key), None)

    def head_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise ClientError({'Error': {'Code': '404'}}, 'HeadObject')
        return {}

    def get_bucket_versioning(self, Bucket):
        return {}


class ObjectStorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(data_dir=Path(self.tmp.name), storage_backend='s3',
                                 s3_endpoint_url='http://oss', s3_bucket='test')
        self.db = create_engine('sqlite:///' + str(Path(self.tmp.name) / 'test.db'))
        accounts.metadata.create_all(self.db)
        self.patch = patch.object(accounts, 'engine', return_value=self.db)
        self.patch.start()
        with self.db.begin() as db:
            db.execute(accounts.users.insert(), [dict(id=u, username=u, display_name=u, password='hash') for u in ['alice', 'bob']])
        self.s3 = FakeS3()
        self.files = ObjectFiles(self.settings, self.s3)
        self.doc = 'a' * 32

    def tearDown(self):
        self.patch.stop()
        self.db.dispose()
        self.tmp.cleanup()

    def test_upload_ownership_cache_and_integrity(self):
        row = self.files.put(self.doc, 'alice', 'paper.pdf', b'pdf')
        self.assertEqual(row['status'], 'active')
        with self.db.connect() as db:
            self.assertEqual(db.execute(select(accounts.owned.c.user_id)).scalar(), 'alice')
        with self.assertRaises(ValueError):
            self.files.put(self.doc, 'bob', 'paper.pdf', b'pdf')
        cache = Path(self.tmp.name) / 'cache.pdf'
        self.assertEqual(self.files.materialize(self.doc, cache).read_bytes(), b'pdf')
        cache.write_bytes(b'bad')
        self.assertEqual(self.files.materialize(self.doc, cache).read_bytes(), b'pdf')
        self.s3.objects[row['bucket'], row['object_key']] = b'bad'
        cache.unlink()
        with self.assertRaises(ValueError):
            self.files.materialize(self.doc, cache)
        self.assertFalse(cache.exists())

    def test_failed_upload_retains_pending_and_retry(self):
        self.s3.fail_put = True
        with self.assertRaises(OSError):
            self.files.put(self.doc, 'alice', 'paper.pdf', b'pdf')
        self.assertEqual(self.files.get(self.doc)['status'], 'pending')
        with self.db.connect() as db:
            self.assertIsNone(db.execute(select(accounts.owned.c.doc_id)).scalar())
        self.s3.fail_put = False
        self.assertEqual(self.files.put(self.doc, 'alice', 'paper.pdf', b'pdf')['status'], 'active')

    def test_delete_failure_retries_without_losing_records(self):
        self.files.put(self.doc, 'alice', 'paper.pdf', b'pdf')
        self.s3.fail_delete = True
        with self.assertRaises(OSError):
            self.files.delete_objects(self.doc)
        self.assertEqual(self.files.get(self.doc)['status'], 'deleting')
        with self.assertRaises(FileNotFoundError):
            self.files.materialize(self.doc, Path(self.tmp.name) / 'cache.pdf')
        self.s3.fail_delete = False
        self.files.delete_objects(self.doc)
        self.files.forget(self.doc)
        self.assertIsNone(self.files.get(self.doc))
        self.assertEqual(self.s3.objects, {})

    def test_migration_dry_run_apply_prune_and_repeat(self):
        root = self.settings.data_dir
        directory = root / 'docs' / self.doc
        directory.mkdir(parents=True)
        source = directory / 'source.pdf'
        source.write_bytes(b'pdf')
        (root / 'documents.json').write_text(json.dumps([dict(doc_id=self.doc, filename='paper.pdf', status='uploaded')]))
        self.assertEqual(migrate(self.settings, storage=self.files)[0]['status'], 'failed')
        with self.db.begin() as db:
            db.execute(accounts.owned.insert().values(doc_id=self.doc, user_id='alice'))
        self.assertEqual(migrate(self.settings, storage=self.files)[0]['status'], 'planned')
        self.assertEqual(self.s3.objects, {})
        self.assertEqual(migrate(self.settings, True, True, self.files)[0]['status'], 'migrated')
        self.assertFalse(source.exists())
        self.assertEqual(migrate(self.settings, True, True, self.files)[0]['status'], 'already_remote')


class S3PrivacyTests(privacy.PrivacyTests):
    """Run the existing authenticated API contract against object storage too."""
    def setUp(self):
        super().setUp()
        self.agent.settings.storage_backend = 's3'
        self.agent.settings.s3_endpoint_url = 'http://oss'
        self.s3 = FakeS3()
        self.agent.object_files = ObjectFiles(self.agent.settings, self.s3)

    def test_source_is_remote_and_delete_failure_is_retryable(self):
        doc_id = self.upload()
        path = self.agent._doc_dir(doc_id) / 'source.pdf'
        self.assertFalse(path.exists())
        self.assertEqual(self.a.get(f'/api/documents/{doc_id}/source.pdf').content, self.pdf)
        self.assertTrue(path.exists())
        self.s3.fail_delete = True
        client = privacy.TestClient(privacy.app, raise_server_exceptions=False)
        client.cookies.update(self.a.cookies)
        self.assertEqual(client.delete(f'/api/documents/{doc_id}').status_code, 500)
        self.assertIsNotNone(self.agent.object_files.get(doc_id))
        self.s3.fail_delete = False
        self.assertEqual(self.a.delete(f'/api/documents/{doc_id}').status_code, 200)
        self.assertIsNone(self.agent.object_files.get(doc_id))
        self.assertFalse(path.exists())
