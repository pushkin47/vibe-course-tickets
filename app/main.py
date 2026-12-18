"""Сервис продажи билетов: страницы покупателя, приём уведомлений об оплате, проверка здоровья.

Запуск на своём компьютере: .venv/bin/uvicorn app.main:app --port 8100 --reload
"""
import logging
import re
import secrets

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from app import orders, payments, qr
from app.config import settings
from app.db import all_, one, tx
from app.web import BASE, page

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")
MAX_PER_TYPE = 10


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    if exc.status_code == 404:
        return page(request, "404.html", status_code=404)
    return PlainTextResponse(str(exc.detail), status_code=exc.status_code)


@app.middleware("http")
async def same_origin_posts(request: Request, call_next):
    """Формы кабинета и покупки принимаем только со своего сайта (дополнительно к cookie SameSite=Lax)."""
    if request.method == "POST" and not request.url.path.startswith("/api/"):
        origin = request.headers.get("origin")
        if origin and origin != _origin():
            return PlainTextResponse("Форма отправлена с чужого сайта", status_code=403)
    return await call_next(request)


def _origin() -> str:
    m = re.match(r"^(https?://[^/]+)", settings.base_url)
    return m.group(1) if m else settings.base_url


# ---------- афиша и мероприятие ----------

def _event(conn, event_id: int):
    return one(conn, "SELECT e.*, g.name AS org_name, g.email AS org_email FROM events e JOIN organizers g ON g.id = e.organizer_id WHERE e.id = :e AND e.published", e=event_id)


def _types(conn, event_id: int):
    return all_(conn, "SELECT id, name, price, quota, taken, quota - taken AS left FROM ticket_types WHERE event_id = :e ORDER BY price, id", e=event_id)


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    with tx() as conn:
        orders.expire_holds(conn)
        events = all_(conn, """
            SELECT e.id, e.title, e.starts_at, e.timezone, e.venue,
                   min(t.price) AS price_from, sum(t.quota - t.taken) AS left
            FROM events e LEFT JOIN ticket_types t ON t.event_id = e.id
            WHERE e.published AND e.starts_at > now()
            GROUP BY e.id ORDER BY e.starts_at
        """)
    return page(request, "index.html", events=events)


@app.get("/events/{event_id}", response_class=HTMLResponse)
def event_page(request: Request, event_id: int):
    with tx() as conn:
        orders.expire_holds(conn)
        ev = _event(conn, event_id)
        if not ev:
            raise HTTPException(404)
        types = _types(conn, event_id)
    return page(request, "event.html", ev=ev, types=types, max_per_type=MAX_PER_TYPE, error=request.query_params.get("error"))


def _chosen(request_items, types) -> dict[int, int]:
    chosen = {}
    for t in types:
        try:
            n = int(request_items.get(f"q{t['id']}", 0) or 0)
        except ValueError:
            n = 0
        if n > 0:
            chosen[t["id"]] = min(n, MAX_PER_TYPE)
    return chosen


def _summary(types, chosen):
    lines = [{"name": t["name"], "price": t["price"], "qty": chosen[t["id"]], "sum": t["price"] * chosen[t["id"]]} for t in types if t["id"] in chosen]
    return lines, sum(line["sum"] for line in lines)


@app.get("/events/{event_id}/checkout", response_class=HTMLResponse)
def checkout(request: Request, event_id: int):
    with tx() as conn:
        ev = _event(conn, event_id)
        if not ev:
            raise HTTPException(404)
        types = _types(conn, event_id)
    chosen = _chosen(request.query_params, types)
    if not chosen:
        return RedirectResponse(f"/events/{event_id}?error=choose#tickets", status_code=303)
    lines, total = _summary(types, chosen)
    return page(request, "checkout.html", ev=ev, lines=lines, total=total, chosen=chosen,
                form_key=secrets.token_urlsafe(16), values={}, errors={})


@app.post("/events/{event_id}/checkout", response_class=HTMLResponse)
async def checkout_submit(request: Request, event_id: int):
    form = await request.form()
    with tx() as conn:
        ev = _event(conn, event_id)
        if not ev:
            raise HTTPException(404)
        types = _types(conn, event_id)
    chosen = _chosen(form, types)
    lines, total = _summary(types, chosen)
    values = {"name": str(form.get("name", "")).strip()[:120], "email": str(form.get("email", "")).strip()[:200]}
    errors = {}
    if not values["name"]:
        errors["name"] = "Напишите имя: оно будет в билете"
    if not EMAIL_RE.match(values["email"]):
        errors["email"] = "Проверьте почту: в ней должны быть @ и точка после неё, например anna@example.com"
    if not form.get("agree"):
        errors["agree"] = "Нужно согласие с условиями"
    if not chosen:
        return RedirectResponse(f"/events/{event_id}?error=choose#tickets", status_code=303)
    form_key = str(form.get("form_key", "")) or secrets.token_urlsafe(16)
    if errors:
        return page(request, "checkout.html", status_code=422, ev=ev, lines=lines, total=total, chosen=chosen,
                    form_key=form_key, values=values, errors=errors)
    try:
        hold = orders.hold(event_id, chosen, values["name"], values["email"].lower(), form_key)
    except orders.SoldOut:
        return RedirectResponse(f"/events/{event_id}?error=soldout#tickets", status_code=303)
    except ValueError:
        return RedirectResponse(f"/events/{event_id}?error=choose#tickets", status_code=303)
    try:
        url = payments.create_payment(hold.order_id)
    except payments.PaymentError:
        return RedirectResponse(f"/order/{hold.access_token}?pay_error=1", status_code=303)
    return RedirectResponse(url, status_code=303)


# ---------- заказ и билет по секретной ссылке ----------

def _order(conn, token: str):
    o = one(conn, """
        SELECT o.*, e.title, e.starts_at, e.timezone, e.venue, e.address, g.name AS org_name, g.email AS org_email
        FROM orders o JOIN events e ON e.id = o.event_id JOIN organizers g ON g.id = e.organizer_id
        WHERE o.access_token = :t
    """, t=token)
    if not o:
        raise HTTPException(404)
    return o


@app.get("/order/{token}", response_class=HTMLResponse)
def order_page(request: Request, token: str):
    with tx() as conn:
        orders.expire_holds(conn)
        o = _order(conn, token)
        tickets = all_(conn, "SELECT k.code, k.status, t.name FROM tickets k JOIN ticket_types t ON t.id = k.ticket_type_id WHERE k.order_id = :o ORDER BY k.id", o=o["id"])
        items = all_(conn, "SELECT t.name, i.qty, i.price FROM order_items i JOIN ticket_types t ON t.id = i.ticket_type_id WHERE i.order_id = :o", o=o["id"])
        last = one(conn, "SELECT status FROM payments WHERE order_id = :o ORDER BY created_at DESC LIMIT 1", o=o["id"])
    return page(request, "order.html", o=o, tickets=tickets, items=items,
                payment_failed=bool(last and last["status"] == "failed"), pay_error=request.query_params.get("pay_error"))


@app.post("/order/{token}/pay")
def order_pay_again(token: str):
    with tx() as conn:
        o = _order(conn, token)
    if o["status"] != "reserved":
        return RedirectResponse(f"/order/{token}", status_code=303)
    payments.new_attempt(o["id"])
    try:
        return RedirectResponse(payments.create_payment(o["id"]), status_code=303)
    except payments.PaymentError:
        return RedirectResponse(f"/order/{token}?pay_error=1", status_code=303)


@app.get("/order/{token}/ticket/{code}", response_class=HTMLResponse)
def ticket_page(request: Request, token: str, code: str):
    with tx() as conn:
        o = _order(conn, token)
        t = one(conn, "SELECT k.code, k.status, k.used_at, t.name FROM tickets k JOIN ticket_types t ON t.id = k.ticket_type_id WHERE k.order_id = :o AND k.code = :c", o=o["id"], c=code)
    if not t:
        raise HTTPException(404)
    return page(request, "ticket.html", o=o, t=t, qr_svg=qr.svg(t["code"]))


# ---------- уведомления об оплате и здоровье ----------

@app.post("/api/payments/webhook")
async def payment_webhook(request: Request):
    body = await request.body()
    code, text = payments.handle_webhook(body, request.headers.get("x-gateway-signature", ""))
    return PlainTextResponse(text, status_code=code)


@app.get("/api/health")
def health():
    with tx() as conn:
        one(conn, "SELECT 1")
    return {"ok": True}


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    return "User-agent: *\nDisallow: /order/\nDisallow: /scan/\nDisallow: /cabinet/\n"


@app.get("/favicon.ico")
def favicon():
    return Response((BASE / "static" / "favicon.svg").read_bytes(), media_type="image/svg+xml")


from app import cabinet, scanner  # noqa: E402  маршруты кабинета и сканера

app.include_router(cabinet.router)


@app.exception_handler(cabinet.LoginRequired)
async def login_required(request: Request, exc):
    return RedirectResponse("/cabinet/login", status_code=303)

app.include_router(scanner.router)
