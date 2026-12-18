"""Правила покупки: лимит билетов при одновременных покупках, бронь, сумма только с сервера."""
import threading

import pytest

from app import orders
from app.db import run, tx
from tests.conftest import q


@pytest.mark.parametrize("attempt", range(5))  # такие ошибки проявляются не каждый раз: 5 запусков подряд
def test_last_tickets_four_buyers_at_once(world, attempt):
    """Лимит 3, четыре покупки одновременно: ровно 3 проходят, четвёртая получает «билеты закончились»."""
    event, type_id = world["a"]["event"], world["a"]["t1"]
    barrier = threading.Barrier(4)
    results = []

    def buy(i):
        barrier.wait()  # все четыре стартуют в один момент
        try:
            orders.hold(event, {type_id: 1}, f"Покупатель {i}", f"b{i}@example.com", f"form-{attempt}-{i}")
            results.append("ok")
        except orders.SoldOut:
            results.append("soldout")

    threads = [threading.Thread(target=buy, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    left = q("SELECT quota - taken AS left FROM ticket_types WHERE id = :t", t=type_id)["left"]
    print(f"запуск {attempt + 1}: успешных {results.count('ok')}, отказов {results.count('soldout')}, осталось {left}")
    assert sorted(results) == ["ok", "ok", "ok", "soldout"]
    assert left == 0


def test_total_is_counted_from_database_prices(world, client):
    """Цена со страницы не принимается: даже если прислать свою цену, сумма считается по базе."""
    e, t2 = world["a"]["event"], world["a"]["t2"]
    client.post(f"/events/{e}/checkout", data={f"q{t2}": "2", "price": "1", "total": "1", "name": "Олег",
                                               "email": "oleg@example.com", "agree": "1", "form_key": "f1"}, follow_redirects=False)
    assert q("SELECT total FROM orders")["total"] == 5000


def test_double_click_pay_creates_one_order(world):
    e, t = world["a"]["event"], world["a"]["t2"]
    h1 = orders.hold(e, {t: 2}, "Олег", "oleg@example.com", "same-form")
    h2 = orders.hold(e, {t: 2}, "Олег", "oleg@example.com", "same-form")
    assert h1.order_id == h2.order_id and h2.created is False
    assert q("SELECT count(*) AS n FROM orders")["n"] == 1
    assert q("SELECT taken FROM ticket_types WHERE id = :t", t=t)["taken"] == 2


def test_expired_hold_returns_tickets(world):
    e, t = world["a"]["event"], world["a"]["t1"]
    h = orders.hold(e, {t: 3}, "Олег", "oleg@example.com", "f")
    with tx() as conn:
        run(conn, "UPDATE orders SET expires_at = now() - interval '1 second' WHERE id = :o", o=h.order_id)
        assert orders.expire_holds(conn) == 1
    assert q("SELECT status FROM orders WHERE id = :o", o=h.order_id)["status"] == "expired"
    assert q("SELECT taken FROM ticket_types WHERE id = :t", t=t)["taken"] == 0


def test_wrong_email_keeps_name(world, client):
    e, t = world["a"]["event"], world["a"]["t1"]
    r = client.post(f"/events/{e}/checkout", data={f"q{t}": "1", "name": "Олег Петров", "email": "oleg@examplecom", "agree": "1", "form_key": "f"})
    assert r.status_code == 422
    assert "Проверьте почту" in r.text and 'value="Олег Петров"' in r.text
    assert q("SELECT count(*) AS n FROM orders")["n"] == 0


def test_ticket_code_is_long_random_not_order_number():
    codes = {orders.ticket_code() for _ in range(1000)}
    assert len(codes) == 1000
    assert all(len(c.replace("-", "")) == 20 for c in codes)
    assert orders.normalize_code("ab2c d3ef-") == "AB2C-D3EF"
