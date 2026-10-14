"""Run from backend: python scripts/migrate_files_to_oss.py [--apply] [--prune-local]."""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import select
from app.core.config import get_settings
from app.services import accounts
from app.services.object_storage import ObjectFiles


def migrate(settings, apply=False, prune=False, storage=None):
    if prune and not apply:
        raise ValueError('--prune-local 需要 --apply')
    storage = storage or ObjectFiles(settings)
    if not storage.enabled:
        raise ValueError('请先配置 STORAGE_BACKEND=s3')
    index = settings.data_dir / 'documents.json'
    documents = json.loads(index.read_text(encoding='utf-8'))
    with accounts.engine().connect() as db:
        owners = dict(db.execute(select(accounts.owned.c.doc_id, accounts.owned.c.user_id)).all())
        users = set(db.execute(select(accounts.users.c.id)).scalars())
    outcomes = []
    for document in documents:
        doc_id = document['doc_id']
        try:
            if not re.fullmatch(r'[0-9a-f]{32}', doc_id):
                raise ValueError('无效文档 ID')
            user_id = owners.get(doc_id)
            if not user_id or user_id not in users:
                raise ValueError('没有有效用户归属；请先人工确认 document_owners')
            if document['status'] in {'queued', 'parsing', 'annotating', 'translating', 'qa', 'composing'}:
                raise ValueError('文档仍在运行；暂停任务后迁移')
            directory = settings.data_dir / 'docs' / doc_id
            for kind, name in [('source', 'source.pdf'), ('translated', 'translated.pdf')]:
                path = directory / name
                row = storage.get(doc_id, kind)
                if not path.exists():
                    if row and row['status'] == 'active':
                        if apply:
                            storage.verify(row)
                        outcomes.append(dict(doc_id=doc_id, kind=kind, status='already_remote'))
                        continue
                    if kind == 'source':
                        raise ValueError('原文不存在且无有效 OSS 记录')
                    continue
                # Failed/incomplete output PDFs must not be published by migration.
                if kind == 'translated' and not (document['status'] == 'completed' and document.get('output_ready', True)):
                    continue
                if apply:
                    content = path.read_bytes()
                    row = storage.put(doc_id, user_id, document['filename'] if kind == 'source' else name, content, kind)
                    storage.verify(row)
                    if prune:
                        path.unlink()
                outcomes.append(dict(doc_id=doc_id, user_id=user_id, kind=kind,
                    bytes=path.stat().st_size if path.exists() else row['size_bytes'],
                    status='migrated' if apply else 'planned'))
        except Exception as exc:
            outcomes.append(dict(doc_id=doc_id, status='failed', error=type(exc).__name__ + ': ' + str(exc)))
    return outcomes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--prune-local', action='store_true')
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    if args.prune_local and not args.apply:
        parser.error('--prune-local requires --apply')
    results = migrate(get_settings(), args.apply, args.prune_local)
    report = json.dumps(results, ensure_ascii=False, indent=2)
    print(report)
    if args.report:
        args.report.write_text(report, encoding='utf-8')
    return 1 if any(r['status'] == 'failed' for r in results) else 0


if __name__ == '__main__':
    sys.exit(main())
