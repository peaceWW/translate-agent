"""Private S3 files and MySQL ownership; see ADR-0001."""
import hashlib
import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select, update, delete
from app.services import accounts


class ObjectFiles:
    def __init__(self, settings, client=None):
        self.settings = settings
        self._client = client
        self._cache_lock = threading.RLock()

    @property
    def enabled(self):
        return self.settings.storage_backend == 's3'

    @property
    def client(self):
        if self._client is None:
            import boto3
            from botocore.config import Config
            s = self.settings
            if not all((s.s3_endpoint_url, s.s3_access_key, s.s3_secret_key, s.s3_bucket)):
                raise ValueError('S3 存储配置不完整')
            self._client = boto3.client('s3', endpoint_url=s.s3_endpoint_url,
                aws_access_key_id=s.s3_access_key, aws_secret_access_key=s.s3_secret_key,
                region_name=s.s3_region, config=Config(signature_version='s3v4',
                s3={'addressing_style': 'path'}, connect_timeout=10, read_timeout=60,
                retries={'max_attempts': 2}))
        return self._client

    def get(self, doc_id, kind='source'):
        with accounts.engine().connect() as db:
            row = db.execute(select(accounts.files).where(
                accounts.files.c.doc_id == doc_id, accounts.files.c.kind == kind)).mappings().first()
            return dict(row) if row else None

    def _location(self, row):
        if row['endpoint'] != self.settings.s3_endpoint_url:
            raise ValueError('文件记录的 OSS endpoint 与配置不一致')
        return {'Bucket': row['bucket'], 'Key': row['object_key']}

    def put(self, doc_id, user_id, filename, content, kind='source'):
        if kind not in {'source', 'translated'}:
            raise ValueError('无效文件类型')
        digest = hashlib.sha256(content).hexdigest()
        old = self.get(doc_id, kind)
        if old and (old['user_id'] != user_id or old['status'] == 'deleting'):
            raise ValueError('文件归属不一致或正在删除')
        if old and kind == 'source' and old['sha256'] != digest:
            raise ValueError('原文不允许覆盖')
        if old and old['status'] == 'active' and old['sha256'] == digest:
            self.verify(old)
            return old
        row = old or dict(id=uuid4().hex, doc_id=doc_id, user_id=user_id, kind=kind,
            filename=filename[:255], endpoint=self.settings.s3_endpoint_url,
            bucket=self.settings.s3_bucket, object_key=f'users/{user_id}/{doc_id}/{kind}.pdf',
            created_at=datetime.now(timezone.utc).isoformat())
        row.update(size_bytes=len(content), sha256=digest, status='pending')
        with accounts.engine().begin() as db:
            owner = db.execute(select(accounts.owned.c.user_id).where(accounts.owned.c.doc_id == doc_id)).scalar()
            if owner is not None and owner != user_id:
                raise ValueError('文档归属不一致')
            if not db.execute(select(accounts.users.c.id).where(accounts.users.c.id == user_id)).scalar():
                raise ValueError('用户不存在')
            if old:
                db.execute(update(accounts.files).where(accounts.files.c.id == row['id']).values(**row))
            else:
                db.execute(accounts.files.insert().values(**row))
        self.client.put_object(**self._location(row), Body=content, ContentType='application/pdf',
                               Metadata={'sha256': digest})
        self.verify(row)
        with accounts.engine().begin() as db:
            owner = db.execute(select(accounts.owned.c.user_id).where(accounts.owned.c.doc_id == doc_id)).scalar()
            if owner is None:
                db.execute(accounts.owned.insert().values(doc_id=doc_id, user_id=user_id))
            elif owner != user_id:
                raise ValueError('文档归属不一致')
            db.execute(update(accounts.files).where(accounts.files.c.id == row['id']).values(status='active'))
        row['status'] = 'active'
        return row

    def verify(self, row):
        response = self.client.get_object(**self._location(row))
        body = response['Body']
        digest, size = hashlib.sha256(), 0
        try:
            for chunk in iter(lambda: body.read(1024 * 1024), b''):
                digest.update(chunk)
                size += len(chunk)
        finally:
            body.close()
        if size != row['size_bytes'] or digest.hexdigest() != row['sha256']:
            raise ValueError('OSS 文件完整性校验失败')

    def materialize(self, doc_id, path, kind='source'):
        with self._cache_lock:
            row = self.get(doc_id, kind)
            if not row or row['status'] != 'active':
                raise FileNotFoundError('文件未迁移至 OSS 或正在删除')
            path = Path(path)
            if path.exists() and path.stat().st_size == row['size_bytes'] and hashlib.sha256(path.read_bytes()).hexdigest() == row['sha256']:
                return path
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
            try:
                self.client.download_file(row['bucket'], row['object_key'], str(temporary))
                if temporary.stat().st_size != row['size_bytes'] or hashlib.sha256(temporary.read_bytes()).hexdigest() != row['sha256']:
                    raise ValueError('OSS 下载完整性校验失败')
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
            return path

    def delete_objects(self, doc_id):
        # Deleting a versioned object leaves bytes behind. Refuse before mutation.
        with accounts.engine().connect() as db:
            buckets = set(db.execute(select(accounts.files.c.bucket).where(accounts.files.c.doc_id == doc_id)).scalars())
        for bucket in buckets:
            if self.client.get_bucket_versioning(Bucket=bucket).get('Status') in {'Enabled', 'Suspended'}:
                raise ValueError('OSS bucket 启用了版本控制，不能保证彻底删除；需版本清理策略')
        with accounts.engine().begin() as db:
            rows = list(db.execute(select(accounts.files).where(accounts.files.c.doc_id == doc_id)).mappings())
            db.execute(update(accounts.files).where(accounts.files.c.doc_id == doc_id).values(status='deleting'))
        for row in rows:
            self.client.delete_object(**self._location(row))
            # Versioned buckets require a separate version-aware deletion policy.
            from botocore.exceptions import ClientError
            try:
                self.client.head_object(**self._location(row))
            except ClientError as exc:
                if str(exc.response['Error']['Code']) not in {'404', 'NoSuchKey', 'NotFound'}:
                    raise
            else:
                raise ValueError('OSS 删除后文件仍存在')

    def forget(self, doc_id):
        with accounts.engine().begin() as db:
            db.execute(delete(accounts.files).where(accounts.files.c.doc_id == doc_id))
            db.execute(delete(accounts.owned).where(accounts.owned.c.doc_id == doc_id))
