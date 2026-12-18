"""Подключение к PostgreSQL. Запросы в проекте написаны обычным SQL через text(): так видно, что именно делает база."""
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

from app.config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True, pool_size=10, max_overflow=10)


@contextmanager
def tx():
    """Транзакция: всё внутри либо выполняется целиком, либо откатывается при ошибке."""
    with engine.begin() as conn:
        yield conn


def one(conn: Connection, sql: str, **params):
    return conn.execute(text(sql), params).mappings().first()


def all_(conn: Connection, sql: str, **params):
    return list(conn.execute(text(sql), params).mappings().all())


def run(conn: Connection, sql: str, **params):
    return conn.execute(text(sql), params)
