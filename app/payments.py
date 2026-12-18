"""Оплата через платёжный сервис (в учебном проекте через учебный шлюз из папки gateway/).

Схема: наш сервер создаёт платёж -> покупатель платит на странице сервиса -> сервис присылает уведомление
(вебхук) -> мы проверяем подпись, сумму и повтор и только тогда выпускаем билеты.
Страница «спасибо» оплату не доказывает: её адрес можно открыть, ничего не заплатив.
"""
import hashlib
import hmac
import json
import logging

import httpx

from app import orders
from app.config import settings
from app.db import one, run, tx

log = logging.getLogger("payments")


class PaymentError(Exception):
    pass


def create_payment(order_id: int) -> str:
    """Создаёт платёж для заказа и возвращает адрес платёжной страницы.

    Ключ повторного запроса (Idempotency-Key) одинаков для одной попытки оплаты: двойное нажатие
    «Оплатить» не создаст два платежа, сервис вернёт уже созданный.
    """
    with tx() as conn:
        o = one(conn, "SELECT o.id, o.total, o.access_token, o.payment_attempt, o.status, e.title FROM orders o JOIN events e ON e.id = o.event_id WHERE o.id = :o", o=order_id)
    if o["status"] != "reserved":
        raise PaymentError("Заказ уже не ждёт оплаты")
    key = f"order-{o['id']}-{o['payment_attempt']}"
    try:
        r = httpx.post(f"{settings.gateway_api_url}/api/payments", timeout=15,
                       headers={"Authorization": f"Bearer {settings.gateway_api_key}", "Idempotency-Key": key},
                       json={"amount": o["total"], "order_ref": str(o["id"]), "description": o["title"],
                             "return_url": f"{settings.base_url}/order/{o['access_token']}",
                             "notify_url": settings.webhook_url})
        r.raise_for_status()
        p = r.json()
    except (httpx.HTTPError, ValueError) as e:
        log.error("payment create order=%s error=%s", order_id, e)
        raise PaymentError("Платёжный сервис не ответил, попробуйте через минуту") from e
    with tx() as conn:
        run(conn, """
            INSERT INTO payments (id, order_id, amount, idempotency_key) VALUES (:id, :o, :a, :k)
            ON CONFLICT (id) DO NOTHING
        """, id=p["id"], o=order_id, a=o["total"], k=key)
    log.info("payment created order=%s payment=%s amount=%s", order_id, p["id"], o["total"])
    return p["payment_url"]


def new_attempt(order_id: int) -> None:
    """Покупатель после отказа нажал «Попробовать ещё раз»: следующая попытка получит новый ключ."""
    with tx() as conn:
        run(conn, "UPDATE orders SET payment_attempt = payment_attempt + 1 WHERE id = :o AND status = 'reserved'", o=order_id)


def sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _journal(conn, payment_id, order_id, result, detail=""):
    run(conn, "INSERT INTO payment_log (payment_id, order_id, result, detail) VALUES (:p, :o, :r, :d)",
        p=payment_id, o=order_id, r=result, d=detail)
    log.info("webhook order=%s payment=%s result=%s %s", order_id, payment_id, result, detail)


def handle_webhook(body: bytes, signature: str) -> tuple[int, str]:
    """Возвращает (код ответа, текст). Любой код кроме 2xx платёжный сервис считает сбоем и повторяет позже."""
    expected = sign(body, settings.gateway_webhook_secret)
    if not settings.gateway_webhook_secret or not hmac.compare_digest(expected, signature or ""):
        with tx() as conn:
            _journal(conn, None, None, "bad_signature", "подпись не совпала, ничего не меняем")
        return 400, "bad signature"
    try:
        data = json.loads(body)
        payment_id, status, amount = str(data["payment_id"]), data["status"], int(data["amount"])
    except (ValueError, KeyError, TypeError):
        with tx() as conn:
            _journal(conn, None, None, "bad_body")
        return 400, "bad body"

    with tx() as conn:
        p = one(conn, "SELECT * FROM payments WHERE id = :p", p=payment_id)
        if p is None:
            _journal(conn, payment_id, None, "unknown_payment")
            return 400, "unknown payment"
        order = one(conn, "SELECT id, status, total FROM orders WHERE id = :o FOR UPDATE", o=p["order_id"])
        p = one(conn, "SELECT * FROM payments WHERE id = :p FOR UPDATE", p=payment_id)  # после блокировки заказа: свежий статус
        if amount != p["amount"] or amount != order["total"]:
            _journal(conn, payment_id, order["id"], "amount_mismatch", f"в уведомлении {amount}, в заказе {order['total']}")
            return 400, "amount mismatch"
        if p["status"] != "created":
            _journal(conn, payment_id, order["id"], "duplicate", f"уже обработан со статусом {p['status']}, ничего не меняем")
            return 200, "duplicate"
        if status == "failed":
            run(conn, "UPDATE payments SET status = 'failed', updated_at = now() WHERE id = :p", p=payment_id)
            _journal(conn, payment_id, order["id"], "failed", "отказ, заказ остаётся в брони")
            return 200, "ok"
        if status != "succeeded":
            _journal(conn, payment_id, order["id"], "unknown_status", str(status))
            return 400, "unknown status"
        run(conn, "UPDATE payments SET status = 'succeeded', updated_at = now() WHERE id = :p", p=payment_id)
        if order["status"] in ("reserved", "expired"):
            result = orders.confirm_payment(conn, order["id"])
            n = one(conn, "SELECT count(*) AS n FROM tickets WHERE order_id = :o", o=order["id"])["n"]
            _journal(conn, payment_id, order["id"], result, f"signature=ok amount=ok tickets_issued={n}")
        else:
            # Заказ уже оплачен другим платежом или отменён: деньги пришли лишние, их возвращает организатор.
            from app import notify
            notify.review_needed(conn, order["id"])
            _journal(conn, payment_id, order["id"], "extra_payment", f"заказ в статусе {order['status']}, нужен возврат вручную")
        return 200, "ok"
