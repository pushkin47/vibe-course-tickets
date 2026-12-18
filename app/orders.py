"""Правила продажи: бронь, лимит билетов, выпуск билетов после оплаты, истечение брони, отмена.

Главное правило про лимит: проверка остатка и запись брони выполняются в базе ОДНИМ запросом
(UPDATE ... WHERE taken + n <= quota). Два одновременных покупателя не могут оба пройти проверку,
потому что база выполняет такие изменения одной строки по очереди.
"""
import secrets
from dataclasses import dataclass

from sqlalchemy.engine import Connection

from app import notify
from app.db import all_, one, run, tx
from app.config import settings

# Алфавит кода билета без похожих символов (0/O, 1/I/L): контролёру проще ввести код руками.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


def ticket_code() -> str:
    """20 случайных символов, около 99 бит: угадать или перебрать нельзя."""
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(20))
    return "-".join(raw[i:i + 4] for i in range(0, 20, 4))


def normalize_code(code: str) -> str:
    raw = "".join(ch for ch in code.upper() if ch.isalnum())
    return "-".join(raw[i:i + 4] for i in range(0, len(raw), 4))


class SoldOut(Exception):
    """Билетов этого типа не хватает."""


@dataclass
class Hold:
    order_id: int
    access_token: str
    total: int
    created: bool  # False, если это повтор той же формы (двойное нажатие «Оплатить»)


def expire_holds(conn: Connection) -> int:
    """Просроченные брони становятся expired, их билеты возвращаются в продажу. Возвращает число заказов."""
    rows = all_(conn, """
        UPDATE orders SET status = 'expired'
        WHERE status = 'reserved' AND expires_at <= now()
        RETURNING id
    """)
    for r in rows:
        _release(conn, r["id"])
    return len(rows)


def _release(conn: Connection, order_id: int) -> None:
    run(conn, """
        UPDATE ticket_types t SET taken = t.taken - i.qty
        FROM order_items i WHERE i.order_id = :o AND i.ticket_type_id = t.id
    """, o=order_id)


def _take(conn: Connection, items: dict[int, int]) -> None:
    """Занимает места атомарно. Если какого-то типа не хватает, SoldOut, и транзакция откатится целиком."""
    for type_id, qty in sorted(items.items()):  # один порядок блокировок у всех запросов: без взаимных ожиданий
        row = one(conn, """
            UPDATE ticket_types SET taken = taken + :n
            WHERE id = :id AND taken + :n <= quota
            RETURNING id
        """, id=type_id, n=qty)
        if row is None:
            raise SoldOut(type_id)


def create_hold(event_id: int, items: dict[int, int], name: str, email: str, form_key: str) -> Hold:
    """Бронь на HOLD_MINUTES минут. Сумма считается здесь по ценам из базы, цена со страницы не принимается."""
    items = {int(k): int(v) for k, v in items.items() if int(v) > 0}
    if not items:
        raise ValueError("Выберите хотя бы один билет")
    with tx() as conn:
        existing = one(conn, "SELECT id, access_token, total FROM orders WHERE form_key = :k", k=form_key)
        if existing:
            return Hold(existing["id"], existing["access_token"], existing["total"], created=False)
        expire_holds(conn)
        types = {r["id"]: r for r in all_(conn, """
            SELECT t.id, t.price FROM ticket_types t JOIN events e ON e.id = t.event_id
            WHERE t.event_id = :e AND t.id = ANY(:ids) AND e.published AND e.starts_at > now()
        """, e=event_id, ids=list(items))}
        if set(types) != set(items):
            raise ValueError("Такого билета нет")
        _take(conn, items)
        total = sum(types[t]["price"] * q for t, q in items.items())
        order = one(conn, """
            INSERT INTO orders (event_id, access_token, form_key, buyer_name, buyer_email, total, status, expires_at)
            VALUES (:e, :tok, :k, :n, :m, :total, 'reserved', now() + make_interval(mins => :mins))
            ON CONFLICT (form_key) DO NOTHING
            RETURNING id, access_token
        """, e=event_id, tok=secrets.token_urlsafe(24), k=form_key, n=name, m=email, total=total, mins=settings.hold_minutes)
        if order is None:  # вторая копия формы успела раньше; наша транзакция откатится вместе с занятыми местами
            raise _Retry()
        for t, q in items.items():
            run(conn, "INSERT INTO order_items (order_id, ticket_type_id, qty, price) VALUES (:o, :t, :q, :p)",
                o=order["id"], t=t, q=q, p=types[t]["price"])
        return Hold(order["id"], order["access_token"], total, created=True)


class _Retry(Exception):
    pass


def hold(event_id, items, name, email, form_key) -> Hold:
    try:
        return create_hold(event_id, items, name, email, form_key)
    except _Retry:
        return create_hold(event_id, items, name, email, form_key)


def issue_tickets(conn: Connection, order_id: int) -> int:
    """Выпускает билеты оплаченного заказа: по одному на каждое место."""
    n = 0
    for item in all_(conn, "SELECT i.ticket_type_id, i.qty, o.event_id FROM order_items i JOIN orders o ON o.id = i.order_id WHERE i.order_id = :o", o=order_id):
        for _ in range(item["qty"]):
            run(conn, "INSERT INTO tickets (order_id, ticket_type_id, event_id, code) VALUES (:o, :t, :e, :c)",
                o=order_id, t=item["ticket_type_id"], e=item["event_id"], c=ticket_code())
            n += 1
    return n


def confirm_payment(conn: Connection, order_id: int) -> str:
    """Подтверждённая оплата. Заказ уже заблокирован (SELECT ... FOR UPDATE) вызывающим кодом.

    Возвращает итог: paid, late_paid (оплата после истечения брони, места нашлись), needs_review (мест нет).
    """
    order = one(conn, "SELECT status FROM orders WHERE id = :o", o=order_id)
    result = "paid"
    if order["status"] == "expired":
        try:
            with conn.begin_nested():  # точка сохранения: если мест нет, откатываем только попытку занять места
                _take(conn, {r["ticket_type_id"]: r["qty"] for r in all_(conn, "SELECT ticket_type_id, qty FROM order_items WHERE order_id = :o", o=order_id)})
            result = "late_paid"
        except SoldOut:
            run(conn, "UPDATE orders SET status = 'needs_review', paid_at = now() WHERE id = :o", o=order_id)
            notify.review_needed(conn, order_id)
            return "needs_review"
    run(conn, "UPDATE orders SET status = 'paid', paid_at = now() WHERE id = :o", o=order_id)
    issue_tickets(conn, order_id)
    notify.order_paid(conn, order_id)
    return result


def cancel_order(conn: Connection, order_id: int, organizer_id: int) -> bool:
    """Ручная отмена организатором: деньги он возвращает сам в кабинете платёжного сервиса."""
    row = one(conn, "SELECT status FROM orders WHERE id = :o FOR UPDATE", o=order_id)
    if row is None or row["status"] not in ("paid", "reserved", "needs_review"):
        return False
    if row["status"] in ("paid", "reserved"):
        _release(conn, order_id)
    run(conn, "UPDATE tickets SET status = 'cancelled' WHERE order_id = :o AND status = 'valid'", o=order_id)
    run(conn, "UPDATE orders SET status = 'cancelled', cancelled_at = now(), cancelled_by = :by WHERE id = :o", o=order_id, by=organizer_id)
    run(conn, "INSERT INTO audit_log (organizer_id, action, order_id, detail) VALUES (:by, 'cancel_order', :o, :d)",
        by=organizer_id, o=order_id, d=f"статус был {row['status']}")
    return True
