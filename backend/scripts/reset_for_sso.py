"""Explicit offline reset of this application's accounts and assets.

Stop the application first. A verified private backup is required before any
deletion. Does not run at startup or as part of schema migrations.
"""
import argparse
import hashlib
import json
import os
import shutil
import tarfile
from pathlib import Path
from sqlalchemy import select, delete, inspect, func
from app.core.config import get_settings
from app.services.database import engine, metadata
from app.services.task_repository import WorkspaceLease, atomic_json
from app.services.object_storage import ObjectFiles

TABLES = ('oidc_logout_transactions','oidc_replays','oidc_transactions','oidc_sessions','oidc_identities',
          'sessions','login_attempts','personal_terms','personal_model_configs',
          'user_files','document_owners','users')


def reset(db_engine, settings, backup, expected_database, apply=False):
    root = settings.data_dir.resolve()
    backup = Path(backup).resolve()
    if not root.is_dir() or root == root.parent or backup == root or root in backup.parents:
        raise ValueError('Backup must be outside the existing DATA_DIR')
    actual = db_engine.url.database
    if actual != expected_database:
        raise ValueError('Target database does not match --expect-database')
    # Refuse a shared/foreign schema instead of attempting broad table deletion.
    actual_tables = set(inspect(db_engine).get_table_names())
    allowed = set(TABLES) | {'schema_versions', 'global_model_config'}
    if actual_tables - allowed:
        raise ValueError('Database contains foreign tables; reset refused')
    if any(path.is_symlink() for path in root.rglob('*')):
        raise ValueError('DATA_DIR contains symlinks; reset refused')
    index_path = root/'documents.json'
    index = json.loads(index_path.read_text(encoding='utf8')) if index_path.exists() else []
    from app.services.document_state import RUNNING
    if any(row.get('status') in RUNNING for row in index):
        raise ValueError('Active translation exists; reset refused')
    with db_engine.connect() as conn:
        counts = {name:conn.execute(select(func.count()).select_from(metadata.tables[name])).scalar()
                  for name in TABLES if name in actual_tables}
        object_rows = [dict(row) for row in conn.execute(select(metadata.tables['user_files'])).mappings()]
    if not apply:
        return {'applied':False,'tables':counts,'objects':len(object_rows)}
    backup.mkdir(parents=True, exist_ok=False)
    backup.chmod(0o700)
    # Snapshot every table (including schema versions) without printing values.
    with db_engine.connect() as conn:
        snapshot = {name:[dict(row) for row in conn.execute(select(metadata.tables[name])).mappings()]
                    for name in TABLES if name in actual_tables}
        from app.services.schema_migrations import versions
        snapshot['schema_versions'] = [dict(row) for row in conn.execute(select(versions)).mappings()]
    target = backup/'database.json'
    target.write_text(json.dumps(snapshot,ensure_ascii=False),encoding='utf8');target.chmod(0o600)
    with tarfile.open(backup/'data.tar.gz','w:gz') as archive:
        archive.add(root,arcname='data')
    with tarfile.open(backup/'data.tar.gz','r:gz') as archive:
        archive.getmembers()  # Read and validate the entire archive before deletion.
        for member in archive.getmembers():
            if member.isfile():
                stream=archive.extractfile(member)
                while stream.read(1024*1024):
                    pass
    storage = ObjectFiles(settings)
    # Preserve the exact referenced remote objects before removing any of them.
    # A dedicated data reset may use local mode while old OSS rows still exist.
    for row in object_rows:
        if row['endpoint'] != settings.s3_endpoint_url or row['bucket'] != settings.s3_bucket:
            raise ValueError('OSS location does not match configured application storage')
        if not row['object_key'].startswith('users/'+row['user_id']+'/'+row['doc_id']+'/'):
            raise ValueError('Unexpected OSS object prefix')
        if storage.client.get_bucket_versioning(Bucket=row['bucket']).get('Status') in {'Enabled','Suspended'}:
            raise ValueError('Versioned OSS requires an explicit version cleanup policy')
        body = storage.client.get_object(Bucket=row['bucket'],Key=row['object_key'])['Body'].read()
        if hashlib.sha256(body).hexdigest() != row['sha256']:
            raise ValueError('OSS backup checksum mismatch')
        output=backup/('object-'+hashlib.sha256(row['object_key'].encode()).hexdigest()+'.pdf')
        output.write_bytes(body);output.chmod(0o600)
    def file_hash(path):
        with path.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest()
    manifest = {p.name:file_hash(p) for p in backup.iterdir() if p.is_file()}
    (backup/'sha256.json').write_text(json.dumps(manifest),encoding='utf8')
    for doc_id in sorted({row['doc_id'] for row in object_rows}):
        storage.delete_objects(doc_id)
    # Only known data paths; unrelated configuration and database files remain.
    for name in ('docs','uploads','outputs'):
        path = root/name
        if path.exists():
            if not path.is_dir() or root not in path.resolve().parents:
                raise ValueError('Unexpected asset directory')
            shutil.rmtree(path)
    for name in ('llm_config.json',):
        (root/name).unlink(missing_ok=True)
    atomic_json(index_path,[])
    with db_engine.begin() as conn:
        for name in TABLES:
            if name in actual_tables:
                conn.execute(delete(metadata.tables[name]))
    with db_engine.connect() as conn:
        remaining={name:conn.execute(select(func.count()).select_from(metadata.tables[name])).scalar()
                   for name in TABLES if name in actual_tables}
    if any(remaining.values()):
        raise RuntimeError('Reset verification failed')
    return {'applied':True,'before':counts,'after':remaining,'remote_objects_deleted':len(object_rows),
            'backup':str(backup)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expect-database',required=True)
    parser.add_argument('--backup',type=Path,required=True)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    settings=get_settings()
    if settings.auth_mode != 'sso':
        parser.error('AUTH_MODE must be sso')
    lease=WorkspaceLease(settings.data_dir)
    lease.acquire()
    try:
        print(json.dumps(reset(engine(),settings,args.backup,args.expect_database,args.apply),ensure_ascii=False))
    finally:
        lease.release()


if __name__ == '__main__':
    main()
