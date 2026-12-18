"""Сканер на входе, вход организатора, бот и очередь писем."""
import threading

import pytest

from app import auth, notify, orders, worker
from app.db import run, tx
from tests.conftest import PASSWORD, login, q


@pytest.fixture
def ticket(world):
    h = orders.hold(world["a"]["event"], {world["a"]["t2"]: 2}, "Олег", "oleg@example.com", "f")
    with tx() as conn:
        orders.confirm_payment(conn, h.order_id)
    codes = [r["code"] for r in _codes(h.order_id)]
    return {"order": h.order_id, "code": codes[0], "second": codes[1]}


def _codes(order_id):
    from app.db import all_
    with tx() as conn:
        return all_(conn, "SELECT code FROM tickets WHERE order_id = :o ORDER BY id", o=order_id)


def scan(client, token, code):
    return client.post(f"/api/scan/{token}", json={"code": code}).json()


# ---------- сканер ----------

def test_four_door_situations(world, ticket, client):
    t = world["a"]["scan"]
    assert scan(client, t, ticket["code"].lower().replace("-", ""))["result"] == "ok"  # код руками, без дефисов
    again = scan(client, t, ticket["code"])
    assert again["result"] == "used" and again["title"].startswith("Уже прошёл в ")
    with tx() as conn:
        orders.cancel_order(conn, ticket["order"], world["a"]["org"])
    assert scan(client, t, ticket["second"])["result"] == "cancelled"
    assert scan(client, world["b"]["scan"], ticket["code"])["result"] == "other_event"
    assert scan(client, t, "AAAA-BBBB-CCCC-DDDD-EEEE")["result"] == "not_found"


def test_two_doors_same_ticket_only_one_passes(world, ticket, client):
    barrier, results = threading.Barrier(2), []

    def door():
        barrier.wait()
        with tx() as conn:
            from app.scanner import check_ticket
            results.append(check_ticket(conn, world["a"]["event"], world["a"]["link"], ticket["code"], "UTC")["result"])

    threads = [threading.Thread(target=door) for _ in range(2)]
    [th.start() for th in threads]
    [th.join() for th in threads]
    assert sorted(results) == ["ok", "used"]


def test_disabled_scanner_link_stops_working(world, ticket, client):
    login(client, world["a"]["email"])
    client.post(f"/cabinet/events/{world['a']['event']}/scanners/{world['a']['link']}/disable")
    r = client.post(f"/api/scan/{world['a']['scan']}", json={"code": ticket["code"]})
    assert r.status_code == 404
    assert q("SELECT status FROM tickets WHERE code = :c", c=ticket["code"])["status"] == "valid"


# ---------- вход ----------

def test_same_error_for_unknown_email_and_wrong_password(world, client):
    a = login(client, "nobody@example.com", "x" * 12)
    b = login(client, world["a"]["email"], "wrong-password")
    assert a.status_code == b.status_code == 401
    assert auth.LOGIN_ERROR in a.text and auth.LOGIN_ERROR in b.text


def test_five_failed_logins_block_even_correct_password(world, client):
    for _ in range(5):
        login(client, world["a"]["email"], "wrong-password")
    r = login(client, world["a"]["email"])
    assert r.status_code == 401 and "Слишком много попыток" in r.text


def test_logout_ends_session_on_server(world, client):
    r = login(client, world["a"]["email"])
    cookie = r.cookies.get(auth.COOKIE)
    assert r.headers["set-cookie"].lower().count("httponly") == 1 and "samesite=lax" in r.headers["set-cookie"].lower()
    client.post("/cabinet/logout")
    client.cookies.set(auth.COOKIE, cookie)  # украденная cookie после выхода
    assert client.get("/cabinet", follow_redirects=False).status_code == 303


def test_password_reset_link_works_once(world, client):
    token = auth.start_reset(world["a"]["email"])
    assert client.post(f"/cabinet/reset/{token}", data={"password": "new-password-123"}, follow_redirects=False).status_code == 303
    assert client.post(f"/cabinet/reset/{token}", data={"password": "other-password-1"}).status_code == 410
    assert login(client, world["a"]["email"], "new-password-123").status_code == 303
    assert login(client, world["a"]["email"], PASSWORD).status_code == 401


def test_password_stored_as_hash(world):
    h = q("SELECT password_hash FROM organizers WHERE id = :g", g=world["a"]["org"])["password_hash"]
    assert h.startswith("$argon2") and PASSWORD not in h


# ---------- бот ----------

def test_sales_command_only_for_linked_organizer(world, ticket):
    msg = lambda chat, text: {"message": {"chat": {"id": chat}, "text": text}}  # noqa: E731
    assert worker.handle_update(msg(999, "/sales")) == "Нет доступа."
    with tx() as conn:
        run(conn, "UPDATE organizers SET telegram_link_code = 'AB12CD34', telegram_link_expires = now() + interval '15 minutes' WHERE id = :g", g=world["a"]["org"])
    assert worker.handle_update(msg(555, "ab12cd34")).startswith("Готово")
    reply = worker.handle_update(msg(555, "/sales"))
    assert "Событие A" in reply and "Событие B" not in reply
    assert worker.handle_update(msg(999, "/sales")) == "Нет доступа."


# ---------- письма ----------

def test_smtp_failure_keeps_order_paid_and_retries(world, ticket, monkeypatch):
    def broken(msg):
        raise OSError("connection refused")

    monkeypatch.setattr(notify, "send_email", broken)
    worker.process_outbox()
    row = q("SELECT attempts, sent_at, last_error FROM outbox WHERE kind = 'email'")
    assert row["attempts"] == 1 and row["sent_at"] is None and "refused" in row["last_error"]
    assert q("SELECT status FROM orders WHERE id = :o", o=ticket["order"])["status"] == "paid"

    sent = []
    monkeypatch.setattr(notify, "send_email", sent.append)
    with tx() as conn:
        run(conn, "UPDATE outbox SET next_try_at = now()")
    worker.process_outbox()
    assert len(sent) == 1 and q("SELECT sent_at FROM outbox WHERE kind = 'email'")["sent_at"] is not None


def test_ticket_email_has_qr_code_text_and_link(world, ticket):
    with tx() as conn:
        msg = notify.build_tickets_email(conn, ticket["order"])
    text = msg.get_body(("plain",)).get_content()
    assert ticket["code"] in text and "/order/" in text
    images = [p for p in msg.walk() if p.get_content_type() == "image/png"]
    assert len(images) == 2
