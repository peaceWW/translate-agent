"""SQLAlchemy persistence boundary for account, session and personal data."""
import time
from sqlalchemy import select, delete, update
from app.system.db.database import users, sessions, attempts


class AccountRepository:
    def __init__(self, engine):
        self.engine = engine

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
