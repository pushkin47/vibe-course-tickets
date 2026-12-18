"""Права по таблице из docs/SPEC.md: организатор Б не видит и не меняет ничего у организатора А."""
import pytest

from app import orders
from app.db import tx
from tests.conftest import login, q


@pytest.fixture
def a_order(world):
    h = orders.hold(world["a"]["event"], {world["a"]["t2"]: 1}, "Олег", "oleg@example.com", "f")
    with tx() as conn:
        orders.confirm_payment(conn, h.order_id)
    return h.order_id


def test_foreign_organizer_cannot_view(world, a_order, client):
    login(client, world["b"]["email"])
    e = world["a"]["event"]
    for url in (f"/cabinet/events/{e}", f"/cabinet/events/{e}/edit", f"/cabinet/events/{e}/export.csv"):
        assert client.get(url).status_code == 404, url
    assert "Событие A" not in client.get("/cabinet").text


def test_foreign_organizer_cannot_change(world, a_order, client):
    login(client, world["b"]["email"])
    e, bad = world["a"]["event"], world["b"]["event"]
    posts = [
        (f"/cabinet/events/{e}/edit", {"title": "Взлом", "venue": "x", "date": "2030-01-01", "time": "10:00", "timezone": "UTC"}),
        (f"/cabinet/events/{e}/orders/{a_order}/cancel", {}),
        (f"/cabinet/events/{bad}/orders/{a_order}/cancel", {}),  # своё мероприятие, чужой заказ
        (f"/cabinet/events/{e}/orders/{a_order}/resend", {}),
        (f"/cabinet/events/{e}/scanners", {"label": "мой"}),
        (f"/cabinet/events/{e}/scanners/{world['a']['link']}/disable", {}),
    ]
    for url, data in posts:
        assert client.post(url, data=data, follow_redirects=False).status_code == 404, url
    assert q("SELECT title FROM events WHERE id = :e", e=e)["title"] == "Событие A"
    assert q("SELECT status FROM orders WHERE id = :o", o=a_order)["status"] == "paid"
    assert q("SELECT count(*) AS n FROM scanner_links WHERE event_id = :e AND disabled_at IS NULL", e=e)["n"] == 1
    assert q("SELECT count(*) AS n FROM outbox WHERE dedupe_key LIKE 'tickets:%:%'")["n"] == 0


def test_foreign_ticket_type_cannot_be_edited_through_own_event(world, client):
    login(client, world["b"]["email"])
    b = world["b"]["event"]
    r = client.post(f"/cabinet/events/{b}/edit", data={"title": "Б", "venue": "x", "date": "2030-01-01", "time": "10:00", "timezone": "UTC",
                                                         "type_id": str(world["a"]["t1"]), "type_name": "Взлом", "type_price": "1", "type_quota": "3"},
                    follow_redirects=False)
    assert r.status_code == 404
    assert q("SELECT price FROM ticket_types WHERE id = :t", t=world["a"]["t1"])["price"] == 1500


def test_own_organizer_can(world, a_order, client):
    login(client, world["a"]["email"])
    e = world["a"]["event"]
    assert client.get(f"/cabinet/events/{e}").status_code == 200
    assert client.post(f"/cabinet/events/{e}/orders/{a_order}/cancel", follow_redirects=False).status_code == 303
    assert q("SELECT status FROM orders WHERE id = :o", o=a_order)["status"] == "cancelled"
    assert q("SELECT action FROM audit_log")["action"] == "cancel_order"


def test_cabinet_requires_login(world, client):
    assert client.get(f"/cabinet/events/{world['a']['event']}", follow_redirects=False).status_code == 303


def test_csv_escapes_formulas(world, client):
    h = orders.hold(world["a"]["event"], {world["a"]["t2"]: 1}, '=HYPERLINK("http://evil","x")', "e@example.com", "f")
    with tx() as conn:
        orders.confirm_payment(conn, h.order_id)
    login(client, world["a"]["email"])
    csv = client.get(f"/cabinet/events/{world['a']['event']}/export.csv").text
    assert "'=HYPERLINK" in csv and ";=HYPERLINK" not in csv
