"""Уведомления об оплате: настоящее, повторное, поддельное, с чужой суммой, отказ, оплата после брони."""
from app import orders
from app.db import run, tx
from tests.conftest import add_payment, q, webhook


def _order(world, qty=2, type_key="t2", form="f"):
    return orders.hold(world["a"]["event"], {world["a"][type_key]: qty}, "Олег", "oleg@example.com", form)


def count(table, where="true", **p):
    return q(f"SELECT count(*) AS n FROM {table} WHERE {where}", **p)["n"]


def test_paid_webhook_issues_tickets_and_queues_one_email(world, client):
    h = _order(world)
    with tx() as conn:
        run(conn, "UPDATE organizers SET telegram_chat_id = 111 WHERE id = :g", g=world["a"]["org"])
    pid = add_payment(h.order_id)
    r = webhook(client, pid, h.total)
    assert r.status_code == 200
    assert q("SELECT status FROM orders WHERE id = :o", o=h.order_id)["status"] == "paid"
    assert count("tickets", "order_id = :o", o=h.order_id) == 2
    assert count("outbox", "kind = 'email'") == 1
    sale = q("SELECT payload->>'text' AS t FROM outbox WHERE kind = 'telegram'")["t"]
    assert "продано 2 × Столик" in sale and "Осталось 11 из 13" in sale


def test_repeated_webhook_changes_nothing(world, client):
    h = _order(world)
    pid = add_payment(h.order_id)
    webhook(client, pid, h.total)
    r = webhook(client, pid, h.total)
    assert r.status_code == 200
    assert count("tickets") == 2 and count("outbox") == 1
    assert q("SELECT result FROM payment_log ORDER BY id DESC LIMIT 1")["result"] == "duplicate"


def test_forged_webhook_is_rejected(world, client):
    h = _order(world)
    pid = add_payment(h.order_id)
    r = webhook(client, pid, h.total, secret="guessed-secret")
    assert r.status_code == 400
    assert q("SELECT status FROM orders WHERE id = :o", o=h.order_id)["status"] == "reserved"
    assert count("tickets") == 0
    assert q("SELECT result FROM payment_log ORDER BY id DESC LIMIT 1")["result"] == "bad_signature"


def test_webhook_without_signature_is_rejected(world, client):
    h = _order(world)
    pid = add_payment(h.order_id)
    r = client.post("/api/payments/webhook", json={"payment_id": pid, "amount": h.total, "status": "succeeded"})
    assert r.status_code == 400 and count("tickets") == 0


def test_wrong_amount_is_rejected(world, client):
    h = _order(world)
    pid = add_payment(h.order_id)
    r = webhook(client, pid, 1)
    assert r.status_code == 400
    assert q("SELECT status FROM orders WHERE id = :o", o=h.order_id)["status"] == "reserved"


def test_failed_payment_keeps_hold_and_allows_retry(world, client):
    h = _order(world)
    pid = add_payment(h.order_id)
    webhook(client, pid, h.total, status="failed")
    assert q("SELECT status FROM orders WHERE id = :o", o=h.order_id)["status"] == "reserved"
    page = client.get(f"/order/{h.access_token}")
    assert "Оплата не прошла" in page.text and "Оплатить" in page.text
    pid2 = add_payment(h.order_id, "pay_2")
    webhook(client, pid2, h.total)
    assert q("SELECT status FROM orders WHERE id = :o", o=h.order_id)["status"] == "paid"


def test_thank_you_page_without_payment_shows_waiting(world, client):
    h = _order(world)
    page = client.get(f"/order/{h.access_token}")
    assert "Ждём подтверждения оплаты" in page.text
    assert count("tickets") == 0


def _expire(order_id):
    with tx() as conn:
        run(conn, "UPDATE orders SET expires_at = now() - interval '1 second' WHERE id = :o", o=order_id)
        orders.expire_holds(conn)


def test_late_payment_with_free_seats_is_paid(world, client):
    h = _order(world, qty=1, type_key="t1")
    pid = add_payment(h.order_id)
    _expire(h.order_id)
    webhook(client, pid, h.total)
    assert q("SELECT status FROM orders WHERE id = :o", o=h.order_id)["status"] == "paid"
    assert q("SELECT taken FROM ticket_types WHERE id = :t", t=world["a"]["t1"])["taken"] == 1


def test_late_payment_without_seats_goes_to_manual_review(world, client):
    h = _order(world, qty=1, type_key="t1")
    pid = add_payment(h.order_id)
    _expire(h.order_id)
    orders.hold(world["a"]["event"], {world["a"]["t1"]: 3}, "Мария", "m@example.com", "other")  # места забрали
    webhook(client, pid, h.total)
    assert q("SELECT status FROM orders WHERE id = :o", o=h.order_id)["status"] == "needs_review"
    assert count("tickets") == 0
    assert q("SELECT taken FROM ticket_types WHERE id = :t", t=world["a"]["t1"])["taken"] == 3
