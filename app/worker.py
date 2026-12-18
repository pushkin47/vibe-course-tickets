"""Фоновый процесс: истечение броней, отправка писем и сообщений из очереди, бот организатора, итоги дня.

Запуск: python -m app.worker (на сервере отдельный контейнер worker, см. deploy/compose.yaml).
"""
import logging
import re
import threading
import time
from datetime import datetime, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from app import fmt, notify, orders
from app.config import settings
from app.db import all_, one, run, tx

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("worker")
REPORT_HOUR = 21


# ---------- очередь писем и сообщений ----------

def send_one(item) -> None:
    p = item["payload"]
    if item["kind"] == "telegram":
        notify.send_telegram(p["chat_id"], p["text"])
        return
    if "order_id" in p:
        with tx() as conn:
            msg = notify.build_tickets_email(conn, p["order_id"])
    else:
        msg = EmailMessage()
        msg["Subject"] = f"Восстановление пароля · {settings.site_name}"
        msg["From"] = settings.mail_from
        msg["To"] = p["reset_email"]
        msg.set_content(f"Чтобы задать новый пароль, откройте ссылку (действует 1 час):\n{p['link']}\n\n"
                        "Если вы не просили восстановить пароль, просто удалите это письмо.")
    notify.send_email(msg)


def process_outbox(limit: int = 20) -> int:
    """Берёт сообщения по одному под блокировкой (SKIP LOCKED): два процесса не отправят одно письмо дважды."""
    sent = 0
    for _ in range(limit):
        with tx() as conn:
            item = one(conn, """
                SELECT * FROM outbox WHERE sent_at IS NULL AND next_try_at <= now()
                ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED
            """)
            if not item:
                return sent
            try:
                send_one(item)
                run(conn, "UPDATE outbox SET sent_at = now(), attempts = attempts + 1, last_error = NULL WHERE id = :i", i=item["id"])
                sent += 1
            except Exception as e:  # почта или Telegram не ответили: попробуем позже, заказ от этого не страдает
                delay = min(60, 2 ** item["attempts"])
                run(conn, "UPDATE outbox SET attempts = attempts + 1, last_error = :e, next_try_at = now() + make_interval(mins => :d) WHERE id = :i",
                    e=str(e)[:500], d=delay, i=item["id"])
                log.warning("outbox id=%s kind=%s attempt=%s error=%s, повтор через %s мин", item["id"], item["kind"], item["attempts"] + 1, e, delay)
    return sent


# ---------- итоги дня ----------

def daily_reports(now: datetime | None = None) -> int:
    now = now or datetime.now(ZoneInfo("UTC"))
    n = 0
    with tx() as conn:
        events = all_(conn, """
            SELECT e.id, e.title, e.timezone, g.telegram_chat_id FROM events e JOIN organizers g ON g.id = e.organizer_id
            WHERE g.telegram_chat_id IS NOT NULL AND e.starts_at > :now - interval '1 day'
        """, now=now)
        for e in events:
            local = now.astimezone(ZoneInfo(e["timezone"]))
            if local.hour < REPORT_HOUR:
                continue
            day = local.date()
            if not one(conn, "INSERT INTO daily_reports (event_id, day) VALUES (:e, :d) ON CONFLICT DO NOTHING RETURNING event_id", e=e["id"], d=day):
                continue
            start = datetime(day.year, day.month, day.day, tzinfo=ZoneInfo(e["timezone"]))
            today = one(conn, """
                SELECT coalesce(sum(i.qty), 0) AS qty, coalesce(sum(i.qty * i.price), 0) AS sum
                FROM orders o JOIN order_items i ON i.order_id = o.id
                WHERE o.event_id = :e AND o.status = 'paid' AND o.paid_at >= :s AND o.paid_at < :f
            """, e=e["id"], s=start, f=start + timedelta(days=1))
            total = one(conn, "SELECT coalesce(sum(quota), 0) AS q, coalesce(sum(taken), 0) AS t FROM ticket_types WHERE event_id = :e", e=e["id"])
            text = f"{e['title']}. Сегодня: {today['qty']} билетов, {fmt.money(today['sum'])}. Всего занято {total['t']} из {total['q']}."
            notify.enqueue(conn, "telegram", f"daily:{e['id']}:{day}", {"chat_id": e["telegram_chat_id"], "text": text})
            n += 1
    return n


# ---------- бот: привязка чата и /sales ----------

def handle_update(update: dict) -> str | None:
    """Ответ бота на одно сообщение. Отдельной функцией, чтобы её можно было проверить тестом без Telegram."""
    msg = update.get("message") or {}
    chat = (msg.get("chat") or {}).get("id")
    text = (msg.get("text") or "").strip()
    if not chat or not text:
        return None
    with tx() as conn:
        if text.startswith("/sales"):
            org = one(conn, "SELECT id FROM organizers WHERE telegram_chat_id = :c", c=chat)
            if not org:
                return "Нет доступа."  # бот видит сообщения от любого, кто его нашёл: чужим ничего не показываем
            return notify.sales_summary(conn, org["id"])
        code = re.sub(r"^/start\s*", "", text).strip().upper()
        if re.fullmatch(r"[0-9A-F]{8}", code):
            org = one(conn, """
                UPDATE organizers SET telegram_chat_id = :c, telegram_link_code = NULL
                WHERE telegram_link_code = :code AND telegram_link_expires > now() RETURNING name
            """, c=chat, code=code)
            if org:
                return f"Готово, {org['name']}: сюда будут приходить продажи и итоги дня. Команда /sales покажет продажи."
            return "Код не подошёл или устарел. Получите новый в кабинете: раздел Telegram."
    return "Это бот организаторов. Чтобы подключить уведомления, отправьте код из кабинета, раздел Telegram."


def telegram_loop(stop: threading.Event) -> None:
    if not settings.telegram_token:
        log.info("TELEGRAM_BOT_TOKEN не задан: бот не слушает сообщения")
        return
    with tx() as conn:
        r = one(conn, "SELECT value FROM kv WHERE key = 'telegram_offset'")
    offset = int(r["value"]) if r else 0
    while not stop.is_set():
        try:
            updates = notify.telegram("getUpdates", offset=offset, timeout=25, allowed_updates=["message"])["result"]
            for u in updates:
                offset = u["update_id"] + 1
                reply = handle_update(u)
                if reply:
                    notify.send_telegram(u["message"]["chat"]["id"], reply)
                with tx() as conn:
                    run(conn, "INSERT INTO kv (key, value) VALUES ('telegram_offset', :v) ON CONFLICT (key) DO UPDATE SET value = :v", v=str(offset))
        except Exception as e:
            log.warning("telegram getUpdates: %s, повтор через 10 с", e)
            stop.wait(10)


def main() -> None:
    stop = threading.Event()
    threading.Thread(target=telegram_loop, args=(stop,), daemon=True).start()
    log.info("worker запущен")
    last_report = 0.0
    while True:
        try:
            with tx() as conn:
                n = orders.expire_holds(conn)
            if n:
                log.info("истекло броней: %s", n)
            process_outbox()
            if time.time() - last_report > 60:
                daily_reports()
                last_report = time.time()
        except Exception:
            log.exception("ошибка цикла, продолжаю")
        time.sleep(3)


if __name__ == "__main__":
    main()
