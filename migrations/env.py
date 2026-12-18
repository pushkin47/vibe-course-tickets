"""Alembic берёт адрес базы из тех же настроек, что и сервис (DATABASE_URL)."""
from alembic import context

from app.db import engine

with engine.connect() as connection:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()
