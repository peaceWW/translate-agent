"""SQLAlchemy persistence boundary for account, session and personal data."""
import time
from sqlalchemy import select, delete, update
from app.services.database import users, sessions, owned, terms, configs, attempts


class AccountRepository:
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

    def session_user(self, digest):
        with self.engine().connect() as db:
            row = db.execute(select(users).join(sessions, users.c.id == sessions.c.user_id)
                .where(sessions.c.token == digest, sessions.c.expires > int(time.time()))).mappings().first()
            return dict(row) if row else None

    def create_session(self, digest, user_id):
        with self.engine().begin() as db:
            db.execute(delete(sessions).where(sessions.c.expires < int(time.time())))
            db.execute(sessions.insert().values(token=digest, user_id=user_id, expires=int(time.time())+43200))

    def delete_session(self, digest):
        with self.engine().begin() as db:
            db.execute(delete(sessions).where(sessions.c.token == digest))

    def create_user(self, row):
        with self.engine().begin() as db:
            db.execute(users.insert().values(**row))

    def login_candidate(self, name, key):
        with self.engine().connect() as db:
            attempt = db.execute(select(attempts).where(attempts.c.key == key)).mappings().first()
            user = db.execute(select(users).where(users.c.username == name)).mappings().first()
            return (dict(user) if user else None, dict(attempt) if attempt else None)

    def record_login(self, key, count=None):
        with self.engine().begin() as db:
            db.execute(delete(attempts).where(attempts.c.key == key))
            if count is not None:
                db.execute(attempts.insert().values(key=key, count=count, until=int(time.time())+900))

    def profile(self, user_id, name):
        with self.engine().begin() as db:
            db.execute(update(users).where(users.c.id == user_id).values(display_name=name))

    def model_config(self, user_id):
        with self.engine().connect() as db:
            return db.execute(select(configs.c.value).where(configs.c.user_id == user_id)).scalar()

    def save_model_config(self, user_id, value):
        with self.engine().begin() as db:
            db.execute(select(users.c.id).where(users.c.id == user_id).with_for_update()).first()
            exists = db.execute(select(configs.c.user_id).where(configs.c.user_id == user_id)).first()
            if exists:
                db.execute(update(configs).where(configs.c.user_id == user_id).values(value=value))
            else:
                db.execute(configs.insert().values(user_id=user_id, value=value))

    def get_or_create_model_config(self, user_id, factory):
        with self.engine().begin() as db:
            db.execute(select(users.c.id).where(users.c.id == user_id).with_for_update()).first()
            value = db.execute(select(configs.c.value).where(configs.c.user_id == user_id)).scalar()
            if value is None:
                value = factory()
                db.execute(configs.insert().values(user_id=user_id, value=value))
            return value

    def reset_all_model_configs(self, value):
        """Reset every existing config and initialize accounts without a config atomically."""
        with self.engine().begin() as db:
            user_ids = set(db.execute(select(users.c.id).with_for_update()).scalars())
            configured = set(db.execute(select(configs.c.user_id)).scalars())
            db.execute(update(configs).values(value=value))
            missing = user_ids - configured
            if missing:
                db.execute(configs.insert(), [dict(user_id=user_id, value=value) for user_id in missing])
            return len(user_ids | configured)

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
