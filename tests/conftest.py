"""Тесты идут на отдельной базе PostgreSQL (TEST_DATABASE_URL), а не на рабочей: перед каждым тестом она очищается.

Запуск: .venv/bin/pytest -q
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://postgres@127.0.0.1:55432/tickets_test")
os.environ.update({"BASE_URL": "http://testserver", "COOKIE_SECURE": "0", "GATEWAY_WEBHOOK_SECRET": "test-secret",
                   "GATEWAY_API_KEY": "test-key", "TELEGRAM_BOT_TOKEN": "", "SMTP_HOST": "", "OUTBOX_DIR": "var/test-outbox"})

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, check=True, env=os.environ, capture_output=True)

from app import auth, payments  # noqa: E402
from app.db import one, run, tx  # noqa: E402
from app.main import app  # noqa: E402

PASSWORD = "correct-horse-1"
TABLES = "kv, daily_reports, outbox, audit_log, password_resets, login_attempts, sessions, payment_log, payments, scanner_links, tickets, order_items, orders, ticket_types, events, organizers"


@pytest.fixture(autouse=True)
def clean_db():
    with tx() as conn:
        run(conn, f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE")
    yield


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def world():
    """Два организатора, у каждого мероприятие с типами билетов и ссылкой контролёра."""
    h = auth.hash_password(PASSWORD)
    start = datetime.now(timezone.utc) + timedelta(days=10)
    w = {}
    with tx() as conn:
        for key, email in (("a", "a@example.com"), ("b", "b@example.com")):
            g = one(conn, "INSERT INTO organizers (email, name, password_hash) VALUES (:e, :n, :h) RETURNING id", e=email, n=key.upper(), h=h)["id"]
            e = one(conn, "INSERT INTO events (organizer_id, title, starts_at, timezone, venue) VALUES (:g, :t, :s, 'UTC', 'Зал') RETURNING id",
                    g=g, t=f"Событие {key.upper()}", s=start)["id"]
            t1 = one(conn, "INSERT INTO ticket_types (event_id, name, price, quota) VALUES (:e, 'Обычный', 1500, 3) RETURNING id", e=e)["id"]
            t2 = one(conn, "INSERT INTO ticket_types (event_id, name, price, quota) VALUES (:e, 'Столик', 2500, 10) RETURNING id", e=e)["id"]
            tok = f"scan-{key}"
            link = one(conn, "INSERT INTO scanner_links (event_id, token, label) VALUES (:e, :t, 'Вход') RETURNING id", e=e, t=tok)["id"]
            w[key] = {"org": g, "email": email, "event": e, "t1": t1, "t2": t2, "scan": tok, "link": link}
    return w


def add_payment(order_id: int, pid: str = "pay_1") -> str:
    with tx() as conn:
        total = one(conn, "SELECT total FROM orders WHERE id = :o", o=order_id)["total"]
        run(conn, "INSERT INTO payments (id, order_id, amount, idempotency_key) VALUES (:p, :o, :a, :k)", p=pid, o=order_id, a=total, k=f"k-{pid}")
    return pid


def webhook(client, pid: str, amount: int, status: str = "succeeded", secret: str = "test-secret"):
    body = json.dumps({"event_id": "e1", "payment_id": pid, "order_ref": "1", "amount": amount, "status": status}).encode()
    sig = payments.sign(body, secret)
    return client.post("/api/payments/webhook", content=body, headers={"X-Gateway-Signature": sig, "Content-Type": "application/json"})


def login(client, email: str, password: str = PASSWORD):
    return client.post("/cabinet/login", data={"email": email, "password": password}, follow_redirects=False)


def q(sql: str, **params):
    with tx() as conn:
        return one(conn, sql, **params)
