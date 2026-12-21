"""Persistence for document ownership and translation terminology."""
from sqlalchemy import delete, select, update

from app.system.db.database import owned, terms


class UserDocumentsRepository:
    def __init__(self, engine):
        self.engine = engine

    def owner(self, doc_id):
        with self.engine().connect() as db:
            return db.execute(select(owned.c.user_id).where(owned.c.doc_id == doc_id)).scalar()

    def document_ids(self, user_id):
        with self.engine().connect() as db:
            return set(db.execute(select(owned.c.doc_id).where(owned.c.user_id == user_id)).scalars())

    def add_owner(self, doc_id, user_id):
        with self.engine().begin() as db:
            db.execute(owned.insert().values(doc_id=doc_id, user_id=user_id))

    def forget_owner(self, doc_id):
        with self.engine().begin() as db:
            db.execute(delete(owned).where(owned.c.doc_id == doc_id))

    def list_terms(self, user_id):
        with self.engine().connect() as db:
            return [dict(r) for r in db.execute(select(terms.c.id, terms.c.term)
                    .where(terms.c.user_id == user_id)).mappings()]

    def term_snapshot(self, user_id):
        return [r['term'] for r in self.list_terms(user_id)]

    def save_term(self, user_id, term_id, text, *, create=False):
        # Domain constraints are enforced at the same transaction as the write.
        with self.engine().begin() as db:
            rows = list(db.execute(select(terms).where(terms.c.user_id == user_id)).mappings())
            if not create and not any(r['id'] == term_id for r in rows):
                raise LookupError('术语不存在')
            if create and len(rows) >= 500:
                raise ValueError('最多保存 500 个术语')
            if any(r['term'] == text and r['id'] != term_id for r in rows):
                raise FileExistsError('术语已存在')
            if create:
                db.execute(terms.insert().values(id=term_id, user_id=user_id, term=text))
            else:
                db.execute(update(terms).where(terms.c.id == term_id, terms.c.user_id == user_id).values(term=text))

    def delete_term(self, user_id, term_id):
        with self.engine().begin() as db:
            return bool(db.execute(delete(terms).where(terms.c.id == term_id, terms.c.user_id == user_id)).rowcount)
