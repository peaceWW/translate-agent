"""Apply/check the ordered database baseline using server environment configuration.
Run from backend: python -m scripts.migrate_database
"""
from sqlalchemy import select
from app.services.database import engine
from app.services.schema_migrations import versions


def main():
    with engine().connect() as connection:
        applied = list(connection.execute(select(versions.c.version)).scalars())
    print('Database schema versions:', sorted(applied))


if __name__ == '__main__':
    main()
