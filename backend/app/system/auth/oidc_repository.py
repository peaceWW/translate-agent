"""OIDC persistence, single-use transactions and local ownership identities."""
import hashlib
import secrets
import time
from sqlalchemy import select, delete
from sqlalchemy.exc import IntegrityError
from app.system.db.database import (users, sessions, oidc_identities as identities,
    oidc_logout_transactions as logout_transactions, oidc_sessions as links, oidc_transactions as transactions, oidc_replays as replays)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class OIDCRepository:
    def __init__(self, engine):
        self.engine = engine

    def transaction(self, state, browser, nonce, verifier, return_to):
        now = int(time.time())
        with self.engine().begin() as db:
            db.execute(delete(transactions).where(transactions.c.expires < now))
            db.execute(transactions.insert().values(state=digest(state), browser=digest(browser),
                nonce=nonce, verifier=verifier, return_to=return_to, expires=now+300))

    def consume(self, state, browser):
        with self.engine().begin() as db:
            condition = (transactions.c.state == digest(state)) & (transactions.c.browser == digest(browser))
            row = db.execute(select(transactions).where(condition, transactions.c.expires > int(time.time()))).mappings().first()
            if not row:
                return None
            if db.execute(delete(transactions).where(condition)).rowcount != 1:
                return None
            return dict(row)

    def logout_transaction(self, state, browser, operation_id):
        now = int(time.time())
        with self.engine().begin() as db:
            db.execute(delete(logout_transactions).where(logout_transactions.c.expires <= now))
            db.execute(logout_transactions.insert().values(state=digest(state), browser=digest(browser),
                operation_id=operation_id, expires=now+300))

    def consume_logout(self, state, browser):
        with self.engine().begin() as db:
            condition = ((logout_transactions.c.state == digest(state)) &
                (logout_transactions.c.browser == digest(browser)) &
                (logout_transactions.c.expires > int(time.time())))
            row = db.execute(select(logout_transactions).where(condition)).mappings().first()
            if not row or db.execute(delete(logout_transactions).where(condition)).rowcount != 1:
                return None
            return dict(row)

    def login(self, issuer, claims, lifetime):
        sub = claims['sub']
        key = digest(issuer+'\0'+sub)
        try:
            with self.engine().begin() as db:
                row = db.execute(select(identities).where(identities.c.identity_key == key)).mappings().first()
                if row:
                    if row['issuer'] != issuer or row['subject'] != sub:
                        raise ValueError('Identity mismatch')
                    user_id = row['user_id']
                else:
                    user_id = secrets.token_hex(16)
                    # No local password can ever authenticate this generated account.
                    username = 'kc_'+user_id
                    db.execute(users.insert().values(id=user_id, username=username,
                        display_name=str(claims.get('name') or claims.get('preferred_username') or '统一身份用户')[:80],
                        password='!oidc-only'))
                    db.execute(identities.insert().values(identity_key=key, issuer=issuer, subject=sub, user_id=user_id))
                token = secrets.token_urlsafe(32)
                expires = min(int(claims['exp']), int(time.time())+lifetime)
                db.execute(delete(links).where(links.c.expires < int(time.time())))
                db.execute(delete(sessions).where(sessions.c.expires < int(time.time())))
                db.execute(sessions.insert().values(token=digest(token), user_id=user_id, expires=expires))
                db.execute(links.insert().values(token=digest(token), issuer=issuer, subject=sub,
                    sid=claims.get('sid', ''), expires=expires))
                user = db.execute(select(users).where(users.c.id == user_id)).mappings().one()
                return token, dict(user), expires
        except IntegrityError:
            # Concurrent first login must retry through a new authentication
            # transaction, never attach to an account by username/email.
            raise ValueError('Concurrent identity creation') from None

    def valid_session(self, token, issuer):
        with self.engine().connect() as db:
            return db.execute(select(links.c.token).where(links.c.token == token,
                links.c.issuer == issuer, links.c.expires > int(time.time()))).first() is not None

    def remove(self, token):
        with self.engine().begin() as db:
            db.execute(delete(links).where(links.c.token == token))
            db.execute(delete(sessions).where(sessions.c.token == token))

    def logout(self, issuer, claims):
        now = int(time.time())
        try:
            with self.engine().begin() as db:
                db.execute(delete(replays).where(replays.c.expires < now))
                db.execute(replays.insert().values(jti=digest(issuer+'\0'+claims['jti']), expires=now+600))
                condition = links.c.issuer == issuer
                if claims.get('sid'):
                    condition &= links.c.sid == claims['sid']
                else:
                    condition &= links.c.subject == claims['sub']
                tokens = select(links.c.token).where(condition)
                db.execute(delete(sessions).where(sessions.c.token.in_(tokens)))
                db.execute(delete(links).where(condition))
                return True
        except IntegrityError:
            return False
