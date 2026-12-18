"""Учебный платёжный шлюз. Ведёт себя как настоящий платёжный сервис, но денег не списывает.

- POST /api/payments: создать платёж (ключ API в заголовке Authorization, ключ повторного запроса в Idempotency-Key).
- GET  /api/payments/{id}: статус платежа (для сервисов без подписи уведомлений).
- GET  /pay/{id}: платёжная страница с кнопками: оплатить, отказ, оплатить и прислать уведомление дважды,
  оплатить, а уведомление отправить позже (проверка оплаты после истечения брони).
- Уведомление (вебхук) уходит на notify_url: JSON и подпись HMAC-SHA256 в заголовке X-Gateway-Signature.
  Если сервис ответил не 2xx, шлюз повторяет уведомление ещё 3 раза с паузой 5 секунд, как настоящие сервисы.

Запуск на своём компьютере: .venv/bin/uvicorn gateway.gateway:app --port 8101
"""
import hashlib
import hmac
import html
import json
import os
import secrets
import sqlite3
import threading
import time
import uuid

import httpx
from fastapi import FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

API_KEY = os.environ.get("GATEWAY_API_KEY", "")
SECRET = os.environ.get("GATEWAY_WEBHOOK_SECRET", "")
PUBLIC_URL = os.environ.get("GATEWAY_PUBLIC_URL", "http://127.0.0.1:8101").rstrip("/")
DB_PATH = os.environ.get("GATEWAY_DB", "var/gateway.sqlite3")
RETRIES, RETRY_PAUSE = 3, float(os.environ.get("GATEWAY_RETRY_PAUSE", "5"))

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
_lock = threading.Lock()


def db() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS payments (
        id TEXT PRIMARY KEY, idem TEXT UNIQUE, amount INTEGER, order_ref TEXT, description TEXT,
        return_url TEXT, notify_url TEXT, status TEXT, created REAL)""")
    c.execute("CREATE TABLE IF NOT EXISTS notices (id INTEGER PRIMARY KEY, payment_id TEXT, at REAL, http TEXT)")
    return c


CONN = db()


def sign(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


def _get(pid: str):
    with _lock:
        p = CONN.execute("SELECT * FROM payments WHERE id = ?", (pid,)).fetchone()
    if not p:
        raise HTTPException(404, "Платёж не найден")
    return p


def send_notice(pid: str, times: int = 1) -> None:
    """Отправляет уведомление о текущем статусе платежа (times раз подряд) с повторами при ошибке."""
    p = _get(pid)
    for _ in range(times):
        body = json.dumps({"event_id": str(uuid.uuid4()), "payment_id": p["id"], "order_ref": p["order_ref"],
                           "amount": p["amount"], "status": p["status"]}).encode()
        for attempt in range(RETRIES + 1):
            try:
                r = httpx.post(p["notify_url"], content=body, timeout=10,
                               headers={"Content-Type": "application/json", "X-Gateway-Signature": sign(body)})
                code = str(r.status_code)
            except httpx.HTTPError as e:
                code = f"error {type(e).__name__}"
            with _lock:
                CONN.execute("INSERT INTO notices (payment_id, at, http) VALUES (?, ?, ?)", (pid, time.time(), code))
                CONN.commit()
            if code.startswith("2"):
                break
            if attempt < RETRIES:
                time.sleep(RETRY_PAUSE)


@app.post("/api/payments")
async def create(request: Request, authorization: str = Header(""), idempotency_key: str = Header("")):
    if not API_KEY or not hmac.compare_digest(authorization, f"Bearer {API_KEY}"):
        raise HTTPException(401, "Неверный ключ API")
    if not idempotency_key:
        raise HTTPException(400, "Нужен заголовок Idempotency-Key")
    d = await request.json()
    with _lock:
        same = CONN.execute("SELECT * FROM payments WHERE idem = ?", (idempotency_key,)).fetchone()
        if same:  # повтор того же запроса: возвращаем уже созданный платёж, второй не создаём
            return {"id": same["id"], "payment_url": f"{PUBLIC_URL}/pay/{same['id']}", "status": same["status"]}
        pid = "pay_" + secrets.token_hex(8)
        CONN.execute("INSERT INTO payments VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                     (pid, idempotency_key, int(d["amount"]), str(d["order_ref"]), str(d.get("description", "")),
                      d["return_url"], d["notify_url"], time.time()))
        CONN.commit()
    return {"id": pid, "payment_url": f"{PUBLIC_URL}/pay/{pid}", "status": "pending"}


@app.get("/api/payments/{pid}")
def status(pid: str, authorization: str = Header("")):
    if not API_KEY or not hmac.compare_digest(authorization, f"Bearer {API_KEY}"):
        raise HTTPException(401, "Неверный ключ API")
    p = _get(pid)
    return {"id": p["id"], "status": p["status"], "amount": p["amount"], "order_ref": p["order_ref"]}


PAGE = """<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Учебный платёжный шлюз</title><style>
body{{margin:0;font:17px/1.5 system-ui,sans-serif;background:#eef0f3;color:#1b1f24}}
.box{{max-width:440px;margin:24px auto;background:#fff;padding:24px;border:1px solid #d5d9df}}
.warn{{background:#fff4ce;border:1px solid #e0c060;padding:10px 12px;font-size:15px}}
h1{{font-size:22px;margin:16px 0 4px}} .sum{{font-size:34px;font-weight:700;margin:8px 0 20px}}
button{{display:block;width:100%;min-height:48px;margin:0 0 10px;border:1px solid #1b1f24;background:#fff;font:600 16px system-ui,sans-serif;cursor:pointer}}
button.pay{{background:#1b1f24;color:#fff}} .muted{{color:#5b6470;font-size:14px}}
</style></head><body><div class="box">
<p class="warn">Учебный шлюз: деньги не списываются. Вместо карты выберите, что должно произойти.</p>
<h1>{description}</h1><p class="muted">Заказ {order_ref} · платёж {pid}</p><div class="sum">{amount}</div>
{body}</div></body></html>"""


@app.get("/pay/{pid}", response_class=HTMLResponse)
def pay_page(pid: str):
    p = _get(pid)
    if p["status"] == "pending":
        body = f"""<form method="post">
<button class="pay" name="action" value="pay">Оплатить</button>
<button name="action" value="decline">Отказ</button>
<button name="action" value="pay_twice">Оплатить и прислать уведомление дважды</button>
<button name="action" value="pay_later">Оплатить, уведомление отправить позже</button></form>
<p class="muted">«Позже»: деньги «списаны», а уведомление уйдёт, когда вы нажмёте кнопку на этой странице. Так проверяют оплату после истечения брони.</p>"""
    elif p["status"] == "succeeded_waiting":
        body = f"""<p>Оплачено, уведомление ещё не отправлено.</p><form method="post">
<button class="pay" name="action" value="send">Отправить уведомление сейчас</button></form>
<p><a href="{html.escape(p['return_url'])}">Вернуться в магазин</a></p>"""
    else:
        body = f"""<p>Статус: {html.escape(p['status'])}.</p><p><a href="{html.escape(p['return_url'])}">Вернуться в магазин</a></p>"""
    return PAGE.format(description=html.escape(p["description"]), order_ref=html.escape(p["order_ref"]), pid=pid,
                       amount=f"{p['amount']:,}".replace(",", " "), body=body)


@app.post("/pay/{pid}")
def pay_action(pid: str, action: str = Form(...)):
    p = _get(pid)
    if action == "send" and p["status"] == "succeeded_waiting":
        new = "succeeded"
    elif p["status"] != "pending":
        return RedirectResponse(f"{PUBLIC_URL}/pay/{pid}", status_code=303)
    else:
        new = {"pay": "succeeded", "pay_twice": "succeeded", "decline": "failed", "pay_later": "succeeded_waiting"}.get(action)
        if not new:
            raise HTTPException(400, "Неизвестное действие")
    with _lock:
        CONN.execute("UPDATE payments SET status = ? WHERE id = ?", (new, pid))
        CONN.commit()
    if new == "succeeded_waiting":
        return RedirectResponse(f"{PUBLIC_URL}/pay/{pid}", status_code=303)
    # Уведомление отправляем сразу и ждём его, как настоящий сервис перед возвратом покупателя (обычно секунды).
    send_notice(pid, times=2 if action == "pay_twice" else 1)
    return RedirectResponse(p["return_url"], status_code=303)
