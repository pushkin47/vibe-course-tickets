"""Письма покупателям и сообщения организатору в Telegram.

Ничего не отправляется прямо из обработки заказа: сообщение ставится в очередь (таблица outbox) в той же
транзакции, что и оплата, а отправляет его фоновый процесс (app/worker.py). Поэтому сбой почты или Telegram
не ломает оплату, а повторное уведомление об оплате не ставит в очередь второе письмо (уникальный dedupe_key).
"""
import json
import logging
import smtplib
import ssl
import uuid
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path

import httpx
from sqlalchemy.engine import Connection

from app import fmt
from app.config import settings
from app.db import all_, one, run

log = logging.getLogger("notify")


def enqueue(conn: Connection, kind: str, key: str, payload: dict) -> None:
    run(conn, """
        INSERT INTO outbox (kind, dedupe_key, payload) VALUES (:k, :d, CAST(:p AS jsonb))
        ON CONFLICT (dedupe_key) DO NOTHING
    """, k=kind, d=key, p=json.dumps(payload, ensure_ascii=False))


# ---------- что и когда отправляем ----------

def order_paid(conn: Connection, order_id: int) -> None:
    enqueue(conn, "email", f"tickets:{order_id}", {"order_id": order_id})
    chat = _organizer_chat(conn, order_id)
    if chat:
        enqueue(conn, "telegram", f"sale:{order_id}", {"chat_id": chat, "text": sale_text(conn, order_id)})


def resend_tickets(conn: Connection, order_id: int) -> None:
    enqueue(conn, "email", f"tickets:{order_id}:{uuid.uuid4().hex}", {"order_id": order_id})


def review_needed(conn: Connection, order_id: int) -> None:
    chat = _organizer_chat(conn, order_id)
    if chat:
        o = one(conn, "SELECT o.id, o.total, e.title FROM orders o JOIN events e ON e.id = o.event_id WHERE o.id = :o", o=order_id)
        text = (f"{o['title']}: оплата заказа {o['id']} на сумму {fmt.money(o['total'])} пришла после окончания брони, "
                f"а билетов уже нет. Заказ в кабинете в списке «Разобрать вручную».")
        enqueue(conn, "telegram", f"review:{order_id}", {"chat_id": chat, "text": text})


def _organizer_chat(conn: Connection, order_id: int):
    r = one(conn, "SELECT g.telegram_chat_id FROM orders o JOIN events e ON e.id = o.event_id JOIN organizers g ON g.id = e.organizer_id WHERE o.id = :o", o=order_id)
    return r and r["telegram_chat_id"]


def sale_text(conn: Connection, order_id: int) -> str:
    o = one(conn, "SELECT o.total, o.event_id, e.title FROM orders o JOIN events e ON e.id = o.event_id WHERE o.id = :o", o=order_id)
    items = all_(conn, "SELECT t.name, i.qty FROM order_items i JOIN ticket_types t ON t.id = i.ticket_type_id WHERE i.order_id = :o ORDER BY t.id", o=order_id)
    left = one(conn, "SELECT sum(quota) AS q, sum(taken) AS t FROM ticket_types WHERE event_id = :e", e=o["event_id"])
    what = ", ".join(f"{i['qty']} × {i['name']}" for i in items)
    return f"{o['title']}: продано {what}, сумма {fmt.money(o['total'])}. Осталось {left['q'] - left['t']} из {left['q']}."


def sales_summary(conn: Connection, organizer_id: int) -> str:
    rows = all_(conn, """
        SELECT e.id, e.title, e.starts_at, e.timezone,
               coalesce(sum(t.taken), 0) AS taken, coalesce(sum(t.quota), 0) AS quota,
               (SELECT coalesce(sum(total), 0) FROM orders o WHERE o.event_id = e.id AND o.status = 'paid') AS revenue
        FROM events e LEFT JOIN ticket_types t ON t.event_id = e.id
        WHERE e.organizer_id = :g AND e.starts_at > now()
        GROUP BY e.id ORDER BY e.starts_at
    """, g=organizer_id)
    if not rows:
        return "Будущих мероприятий нет."
    lines = [f"{r['title']}, {fmt.date_short(r['starts_at'], r['timezone'])}: занято {r['taken']} из {r['quota']}, оплачено на {fmt.money(r['revenue'])}" for r in rows]
    return "Продажи:\n" + "\n".join(lines)


# ---------- письмо с билетами ----------

def build_tickets_email(conn: Connection, order_id: int) -> EmailMessage:
    from app import qr  # здесь, чтобы модуль уведомлений не тянул картинки без нужды

    o = one(conn, """
        SELECT o.*, e.title, e.starts_at, e.timezone, e.venue, e.address, g.name AS org_name, g.email AS org_email
        FROM orders o JOIN events e ON e.id = o.event_id JOIN organizers g ON g.id = e.organizer_id WHERE o.id = :o
    """, o=order_id)
    tickets = all_(conn, "SELECT k.code, t.name FROM tickets k JOIN ticket_types t ON t.id = k.ticket_type_id WHERE k.order_id = :o AND k.status <> 'cancelled' ORDER BY k.id", o=order_id)
    when = fmt.date_long(o["starts_at"], o["timezone"])
    link = f"{settings.base_url}/order/{o['access_token']}"
    msg = EmailMessage()
    msg["Subject"] = f"Билеты: {o['title']}, {fmt.date_short(o['starts_at'], o['timezone'])}"
    msg["From"] = settings.mail_from
    msg["To"] = o["buyer_email"]
    msg["Reply-To"] = o["org_email"]
    msg["Message-ID"] = make_msgid(domain=settings.mail_from.split("@")[-1])

    text = [f"Здравствуйте, {o['buyer_name']}!", "", f"Ваши билеты на «{o['title']}».", f"Когда: {when}", f"Где: {o['venue']}, {o['address']}", ""]
    for i, t in enumerate(tickets, 1):
        text.append(f"Билет {i}, {t['name']}: {t['code']}")
    text += ["", "Покажите QR-код или назовите код билета на входе.", f"Все билеты заказа: {link}", "",
             f"Вопросы: {o['org_name']}, {o['org_email']}"]
    msg.set_content("\n".join(text))

    cids = [make_msgid() for _ in tickets]
    rows = "".join(
        f"""<tr><td style="padding:16px 0;border-top:1px solid #d9d3c7">
<div style="font:600 13px/1.4 Arial,sans-serif;letter-spacing:.06em;text-transform:uppercase;color:#6b655c">Билет {i}, {fmt.esc(t['name'])}</div>
<img src="cid:{cid[1:-1]}" width="200" height="200" alt="QR-код билета" style="display:block;margin:8px 0">
<div style="font:600 18px/1.3 'Courier New',monospace;color:#161513">{t['code']}</div></td></tr>"""
        for i, (t, cid) in enumerate(zip(tickets, cids), 1))
    html = f"""<!doctype html><html><body style="margin:0;background:#f4f1ea">
<table role="presentation" width="100%" style="max-width:560px;margin:0 auto;background:#f4f1ea;padding:24px 20px">
<tr><td style="font:15px/1.5 Arial,sans-serif;color:#161513">
<p style="margin:0 0 16px">Здравствуйте, {fmt.esc(o['buyer_name'])}!</p>
<h1 style="font:700 24px/1.2 Arial,sans-serif;margin:0 0 8px">{fmt.esc(o['title'])}</h1>
<p style="margin:0">{fmt.esc(when)}<br>{fmt.esc(o['venue'])}, {fmt.esc(o['address'])}</p></td></tr>
{rows}
<tr><td style="padding:16px 0;border-top:1px solid #d9d3c7;font:15px/1.5 Arial,sans-serif;color:#161513">
<p style="margin:0 0 12px">Покажите QR-код или назовите код билета на входе.</p>
<p style="margin:0 0 12px"><a href="{link}" style="color:#1f3fbf">Все билеты заказа</a></p>
<p style="margin:0;color:#6b655c">Вопросы: {fmt.esc(o['org_name'])}, {fmt.esc(o['org_email'])}</p></td></tr></table></body></html>"""
    msg.add_alternative(html, subtype="html")
    html_part = msg.get_payload()[1]
    for t, cid in zip(tickets, cids):
        html_part.add_related(qr.png(t["code"]), maintype="image", subtype="png", cid=cid)
    return msg


def send_email(msg: EmailMessage) -> None:
    if not settings.smtp_host:  # почта не настроена (свой компьютер): письмо кладём файлом
        d = Path(settings.outbox_dir)
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{uuid.uuid4().hex}.eml"
        path.write_bytes(bytes(msg))
        log.info("SMTP не настроен, письмо для %s сохранено в %s", msg["To"], path)
        return
    ctx = ssl.create_default_context()
    if settings.smtp_port == 465:
        with smtplib.SMTP_SSL(settings.smtp_host, 465, context=ctx, timeout=20) as s:
            s.login(settings.smtp_user, settings.smtp_password)
            s.send_message(msg)
    else:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as s:
            s.starttls(context=ctx)
            s.login(settings.smtp_user, settings.smtp_password)
            s.send_message(msg)


# ---------- Telegram ----------

def telegram(method: str, **params) -> dict:
    r = httpx.post(f"https://api.telegram.org/bot{settings.telegram_token}/{method}", json=params, timeout=40)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method}: {data.get('description', r.status_code)}")
    return data


def send_telegram(chat_id, text: str) -> None:
    if not settings.telegram_token:
        log.info("Telegram не настроен, сообщение для %s: %s", chat_id, text)
        return
    telegram("sendMessage", chat_id=chat_id, text=text, disable_web_page_preview=True)
