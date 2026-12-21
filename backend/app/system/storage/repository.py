"""Ownership and state transitions for object storage metadata."""
from sqlalchemy import select, update, delete
from app.system.db.database import files, owned, users


class ObjectRepository:
    def __init__(self, engine):
        self.engine = engine

    def get(self, doc_id, kind='source'):
        with self.engine().connect() as db:
            row = db.execute(select(files).where(files.c.doc_id == doc_id, files.c.kind == kind)).mappings().first()
            return dict(row) if row else None

    def prepare(self, row, old):
        with self.engine().begin() as db:
            owner = db.execute(select(owned.c.user_id).where(owned.c.doc_id == row['doc_id'])).scalar()
            if owner is not None and owner != row['user_id']:
                raise ValueError('文档归属不一致')
            if not db.execute(select(users.c.id).where(users.c.id == row['user_id'])).scalar():
                raise ValueError('用户不存在')
            if old:
                db.execute(update(files).where(files.c.id == row['id']).values(**row))
            else:
                db.execute(files.insert().values(**row))

    def activate(self, row):
        with self.engine().begin() as db:
            owner = db.execute(select(owned.c.user_id).where(owned.c.doc_id == row['doc_id'])).scalar()
            if owner is None:
                db.execute(owned.insert().values(doc_id=row['doc_id'], user_id=row['user_id']))
            elif owner != row['user_id']:
                raise ValueError('文档归属不一致')
            db.execute(update(files).where(files.c.id == row['id']).values(status='active'))

    def buckets(self, doc_id):
        with self.engine().connect() as db:
            return set(db.execute(select(files.c.bucket).where(files.c.doc_id == doc_id)).scalars())

    def mark_deleting(self, doc_id):
        with self.engine().begin() as db:
            rows = [dict(r) for r in db.execute(select(files).where(files.c.doc_id == doc_id)).mappings()]
            db.execute(update(files).where(files.c.doc_id == doc_id).values(status='deleting'))
            return rows

    def forget(self, doc_id):
        with self.engine().begin() as db:
            db.execute(delete(files).where(files.c.doc_id == doc_id))
            db.execute(delete(owned).where(owned.c.doc_id == doc_id))
