"""Кабинет организатора.

Главное правило прав: КАЖДЫЙ запрос к мероприятию, заказу или ссылке контролёра проверяет на сервере, что они
принадлежат вошедшему организатору (own_event). Чужое отвечает 404, как будто его нет: так по ответу нельзя
даже узнать, существует ли чужое мероприятие.
"""
import csv
import io
import secrets
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException

from app import auth, notify, orders
from app.config import settings
from app.db import all_, one, run, tx
from app.web import page

router = APIRouter(prefix="/cabinet")


class LoginRequired(Exception):
    pass


def need(request: Request):
    org = auth.current_organizer(request)
    if not org:
        raise LoginRequired()
    return org


def own_event(conn, event_id: int, org_id: int):
    ev = one(conn, "SELECT * FROM events WHERE id = :e AND organizer_id = :g", e=event_id, g=org_id)
    if not ev:
        raise HTTPException(404)
    return ev


def own_order(conn, event_id: int, order_id: int, org_id: int):
    own_event(conn, event_id, org_id)
    o = one(conn, "SELECT * FROM orders WHERE id = :o AND event_id = :e", o=order_id, e=event_id)
    if not o:
        raise HTTPException(404)
    return o


def back(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


# ---------- вход, выход, восстановление пароля ----------

@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return page(request, "cabinet/login.html", error=None, email="", done=request.query_params.get("done"))


@router.post("/login", response_class=HTMLResponse)
async def login_submit(request: Request):
    form = await request.form()
    email, password = str(form.get("email", "")), str(form.get("password", ""))
    token, error = auth.login(email, password, auth.client_ip(request))
    if error:
        return page(request, "cabinet/login.html", status_code=401, error=error, email=email, done=None)
    resp = back("/cabinet")
    # HttpOnly: cookie не прочитает скрипт на странице. Secure: только по HTTPS. SameSite=Lax: не уходит с чужих форм.
    resp.set_cookie(auth.COOKIE, token, max_age=auth.SESSION_DAYS * 86400, httponly=True,
                    secure=settings.cookie_secure, samesite="lax", path="/")
    return resp


@router.post("/logout")
def logout(request: Request):
    auth.logout(request.cookies.get(auth.COOKIE))
    resp = back("/cabinet/login")
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


@router.get("/reset", response_class=HTMLResponse)
def reset_form(request: Request):
    return page(request, "cabinet/reset_request.html", sent=False)


@router.post("/reset", response_class=HTMLResponse)
async def reset_submit(request: Request):
    form = await request.form()
    email = str(form.get("email", "")).strip().lower()
    token = auth.start_reset(email)
    if token:
        with tx() as conn:
            notify.enqueue(conn, "email", f"reset:{token[:12]}", {"reset_email": email, "link": f"{settings.base_url}/cabinet/reset/{token}"})
    # Ответ одинаковый, есть такая почта или нет.
    return page(request, "cabinet/reset_request.html", sent=True)


@router.get("/reset/{token}", response_class=HTMLResponse)
def reset_new_form(request: Request, token: str):
    return page(request, "cabinet/reset.html", token=token, error=None)


@router.post("/reset/{token}", response_class=HTMLResponse)
async def reset_new_submit(request: Request, token: str):
    form = await request.form()
    password = str(form.get("password", ""))
    if len(password) < 10:
        return page(request, "cabinet/reset.html", status_code=422, token=token, error="Пароль не короче 10 символов")
    if not auth.finish_reset(token, password):
        return page(request, "cabinet/reset.html", status_code=410, token=token, error="Ссылка устарела или уже использована. Запросите новую.")
    return back("/cabinet/login?done=reset")


# ---------- мероприятия ----------

@router.get("", response_class=HTMLResponse)
def events_list(request: Request):
    org = need(request)
    with tx() as conn:
        orders.expire_holds(conn)
        events = all_(conn, """
            SELECT e.*, coalesce(sum(t.quota), 0) AS quota, coalesce(sum(t.taken), 0) AS taken,
                   (SELECT coalesce(sum(total), 0) FROM orders o WHERE o.event_id = e.id AND o.status = 'paid') AS revenue,
                   (SELECT count(*) FROM orders o WHERE o.event_id = e.id AND o.status = 'needs_review') AS review
            FROM events e LEFT JOIN ticket_types t ON t.event_id = e.id
            WHERE e.organizer_id = :g GROUP BY e.id ORDER BY e.starts_at DESC
        """, g=org["id"])
    return page(request, "cabinet/events.html", org=org, events=events)


def _parse_event(form) -> tuple[dict, dict]:
    v = {k: str(form.get(k, "")).strip() for k in ("title", "date", "time", "timezone", "duration", "venue", "address", "description")}
    v["published"] = bool(form.get("published"))
    err = {}
    for k in ("title", "venue"):
        if not v[k]:
            err[k] = "Заполните поле"
    try:
        tz = ZoneInfo(v["timezone"] or settings.default_timezone)
        v["timezone"] = tz.key
    except (ZoneInfoNotFoundError, ValueError):
        err["timezone"] = "Не знаю такой часовой пояс. Пример: Europe/Berlin, Asia/Almaty, UTC"
        tz = None
    try:
        v["starts_at"] = datetime.fromisoformat(f"{v['date']}T{v['time']}").replace(tzinfo=tz) if tz else None
    except ValueError:
        err["date"] = "Укажите дату и время"
    try:
        v["duration_minutes"] = int(v["duration"] or 90)
        if v["duration_minutes"] <= 0:
            raise ValueError
    except ValueError:
        err["duration"] = "Длительность в минутах, например 90"
    return v, err


def _parse_types(form) -> tuple[list[dict], dict]:
    types, err = [], {}
    ids = form.getlist("type_id")
    for i, (tid, name, price, quota) in enumerate(zip(ids, form.getlist("type_name"), form.getlist("type_price"), form.getlist("type_quota"))):
        name = name.strip()
        if not tid and not name:
            continue  # пустая строка для нового типа
        try:
            p, q = int(price), int(quota)
            if p < 0 or q < 0 or not name:
                raise ValueError
        except ValueError:
            err[f"type{i}"] = "Название, цена и количество: цена и количество целые числа не меньше 0"
            continue
        types.append({"id": int(tid) if tid else None, "name": name, "price": p, "quota": q, "delete": str(i) in form.getlist("type_delete")})
    return types, err


def _form_values(ev=None, types=None):
    if not ev:
        return {"timezone": settings.default_timezone, "duration": "90", "published": True}, [{"id": "", "name": "Обычный", "price": "", "quota": "", "taken": 0}]
    d = ev["starts_at"].astimezone(ZoneInfo(ev["timezone"]))
    return ({"title": ev["title"], "date": f"{d:%Y-%m-%d}", "time": f"{d:%H:%M}", "timezone": ev["timezone"],
             "duration": str(ev["duration_minutes"]), "venue": ev["venue"], "address": ev["address"],
             "description": ev["description"], "published": ev["published"]}, types)


@router.get("/events/new", response_class=HTMLResponse)
def event_new(request: Request):
    org = need(request)
    v, types = _form_values()
    return page(request, "cabinet/event_form.html", org=org, ev=None, v=v, types=types, err={})


@router.get("/events/{event_id}/edit", response_class=HTMLResponse)
def event_edit(request: Request, event_id: int):
    org = need(request)
    with tx() as conn:
        ev = own_event(conn, event_id, org["id"])
        types = all_(conn, "SELECT * FROM ticket_types WHERE event_id = :e ORDER BY id", e=event_id)
    v, types = _form_values(ev, types)
    return page(request, "cabinet/event_form.html", org=org, ev=ev, v=v, types=types, err={})


@router.post("/events/new", response_class=HTMLResponse)
@router.post("/events/{event_id}/edit", response_class=HTMLResponse)
async def event_save(request: Request, event_id: int | None = None):
    org = need(request)
    form = await request.form()
    v, err = _parse_event(form)
    types, terr = _parse_types(form)
    err.update(terr)
    if not err:
        try:
            with tx() as conn:
                if event_id is None:
                    event_id = one(conn, """
                        INSERT INTO events (organizer_id, title, starts_at, timezone, duration_minutes, venue, address, description, published)
                        VALUES (:g, :title, :starts_at, :timezone, :duration_minutes, :venue, :address, :description, :published) RETURNING id
                    """, g=org["id"], **{k: v[k] for k in ("title", "starts_at", "timezone", "duration_minutes", "venue", "address", "description", "published")})["id"]
                else:
                    own_event(conn, event_id, org["id"])
                    run(conn, """
                        UPDATE events SET title = :title, starts_at = :starts_at, timezone = :timezone, duration_minutes = :duration_minutes,
                               venue = :venue, address = :address, description = :description, published = :published
                        WHERE id = :e AND organizer_id = :g
                    """, e=event_id, g=org["id"], **{k: v[k] for k in ("title", "starts_at", "timezone", "duration_minutes", "venue", "address", "description", "published")})
                for t in types:
                    if t["id"] is None:
                        if not t["delete"]:
                            run(conn, "INSERT INTO ticket_types (event_id, name, price, quota) VALUES (:e, :n, :p, :q)", e=event_id, n=t["name"], p=t["price"], q=t["quota"])
                    elif t["delete"]:
                        # Удалить можно только тип, на который никто не брал билеты.
                        r = run(conn, "DELETE FROM ticket_types WHERE id = :t AND event_id = :e AND taken = 0 AND NOT EXISTS (SELECT 1 FROM order_items WHERE ticket_type_id = :t)", t=t["id"], e=event_id)
                        if r.rowcount == 0:
                            raise ValueError(f"Тип «{t['name']}» уже покупали, его нельзя удалить. Можно поставить количество равным проданному.")
                    else:
                        r = run(conn, "UPDATE ticket_types SET name = :n, price = :p, quota = :q WHERE id = :t AND event_id = :e", n=t["name"], p=t["price"], q=t["quota"], t=t["id"], e=event_id)
                        if r.rowcount == 0:
                            raise HTTPException(404)
            return back(f"/cabinet/events/{event_id}")
        except IntegrityError:
            err["types"] = "Количество билетов не может быть меньше уже занятых"
        except ValueError as e:
            err["types"] = str(e)
    return page(request, "cabinet/event_form.html", status_code=422, org=org, ev={"id": event_id} if event_id else None,
                v=v, types=[{**t, "taken": 0} for t in types] or _form_values()[1], err=err)


@router.get("/events/{event_id}", response_class=HTMLResponse)
def event_sales(request: Request, event_id: int):
    org = need(request)
    with tx() as conn:
        orders.expire_holds(conn)
        ev = own_event(conn, event_id, org["id"])
        types = all_(conn, """
            SELECT t.*,
                   coalesce((SELECT sum(i.qty) FROM order_items i JOIN orders o ON o.id = i.order_id WHERE i.ticket_type_id = t.id AND o.status = 'paid'), 0) AS sold,
                   coalesce((SELECT sum(i.qty) FROM order_items i JOIN orders o ON o.id = i.order_id WHERE i.ticket_type_id = t.id AND o.status = 'reserved'), 0) AS held
            FROM ticket_types t WHERE t.event_id = :e ORDER BY t.price, t.id
        """, e=event_id)
        order_rows = all_(conn, """
            SELECT o.*, (SELECT string_agg(i.qty || ' × ' || t.name, ', ' ORDER BY t.id) FROM order_items i JOIN ticket_types t ON t.id = i.ticket_type_id WHERE i.order_id = o.id) AS what,
                   (SELECT count(*) FROM tickets k WHERE k.order_id = o.id AND k.status = 'used') AS used
            FROM orders o WHERE o.event_id = :e AND o.status IN ('paid', 'reserved', 'needs_review', 'cancelled')
            ORDER BY o.status = 'needs_review' DESC, o.created_at DESC
        """, e=event_id)
        revenue = one(conn, "SELECT coalesce(sum(total), 0) AS s FROM orders WHERE event_id = :e AND status = 'paid'", e=event_id)["s"]
        checked_in = one(conn, "SELECT count(*) AS n FROM tickets WHERE event_id = :e AND status = 'used'", e=event_id)["n"]
        links = all_(conn, "SELECT * FROM scanner_links WHERE event_id = :e ORDER BY id DESC", e=event_id)
    return page(request, "cabinet/event.html", org=org, ev=ev, types=types, orders=order_rows, revenue=revenue,
                checked_in=checked_in, links=links, msg=request.query_params.get("msg"))


def _csv_safe(value) -> str:
    """Таблица выполнит значение, начинающееся с =, +, - или @, как формулу. Апостроф в начале это отключает."""
    s = "" if value is None else str(value)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


@router.get("/events/{event_id}/export.csv")
def export_csv(request: Request, event_id: int):
    org = need(request)
    with tx() as conn:
        ev = own_event(conn, event_id, org["id"])
        rows = all_(conn, """
            SELECT o.id, o.buyer_name, o.buyer_email, k.code, t.name AS type, k.status, o.total, o.paid_at
            FROM tickets k JOIN orders o ON o.id = k.order_id JOIN ticket_types t ON t.id = k.ticket_type_id
            WHERE k.event_id = :e ORDER BY o.buyer_name, o.id, k.id
        """, e=event_id)
    buf = io.StringIO()
    # Точка с запятой: так файл без настроек открывается в Excel с русской и европейскими раскладками; Google Таблицы её тоже понимают.
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Заказ", "Имя", "Почта", "Код билета", "Тип", "Статус билета", "Сумма заказа", "Оплачен"])
    status = {"valid": "действует", "used": "прошёл", "cancelled": "отменён"}
    for r in rows:
        w.writerow([r["id"], _csv_safe(r["buyer_name"]), _csv_safe(r["buyer_email"]), r["code"], _csv_safe(r["type"]),
                    status[r["status"]], r["total"], r["paid_at"].astimezone(ZoneInfo(ev["timezone"])).strftime("%d.%m.%Y %H:%M") if r["paid_at"] else ""])
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="event-{event_id}-buyers.csv"'})


@router.post("/events/{event_id}/orders/{order_id}/cancel")
def order_cancel(request: Request, event_id: int, order_id: int):
    org = need(request)
    with tx() as conn:
        own_order(conn, event_id, order_id, org["id"])
        ok = orders.cancel_order(conn, order_id, org["id"])
    return back(f"/cabinet/events/{event_id}?msg={'cancelled' if ok else 'not_cancelled'}#orders")


@router.post("/events/{event_id}/orders/{order_id}/resend")
def order_resend(request: Request, event_id: int, order_id: int):
    org = need(request)
    with tx() as conn:
        o = own_order(conn, event_id, order_id, org["id"])
        if o["status"] != "paid":
            raise HTTPException(404)
        notify.resend_tickets(conn, order_id)
    return back(f"/cabinet/events/{event_id}?msg=resent#orders")


@router.post("/events/{event_id}/scanners")
async def scanner_create(request: Request, event_id: int):
    org = need(request)
    form = await request.form()
    with tx() as conn:
        own_event(conn, event_id, org["id"])
        run(conn, "INSERT INTO scanner_links (event_id, token, label) VALUES (:e, :t, :l)",
            e=event_id, t=secrets.token_urlsafe(24), l=str(form.get("label", "")).strip()[:60] or "Вход")
    return back(f"/cabinet/events/{event_id}#scanners")


@router.post("/events/{event_id}/scanners/{link_id}/disable")
def scanner_disable(request: Request, event_id: int, link_id: int):
    org = need(request)
    with tx() as conn:
        own_event(conn, event_id, org["id"])
        r = run(conn, "UPDATE scanner_links SET disabled_at = now() WHERE id = :l AND event_id = :e AND disabled_at IS NULL", l=link_id, e=event_id)
        if r.rowcount == 0:
            raise HTTPException(404)
        run(conn, "INSERT INTO audit_log (organizer_id, action, detail) VALUES (:g, 'disable_scanner', :d)", g=org["id"], d=f"ссылка {link_id}")
    return back(f"/cabinet/events/{event_id}#scanners")


# ---------- Telegram ----------

@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    org = need(request)
    with tx() as conn:
        o = one(conn, "SELECT telegram_chat_id, telegram_link_code, telegram_link_expires > now() AS code_alive FROM organizers WHERE id = :g", g=org["id"])
    return page(request, "cabinet/settings.html", org=org, o=o)


@router.post("/settings/telegram")
def telegram_code(request: Request):
    """Одноразовый код: организатор отправляет его боту, и бот запоминает его чат (app/worker.py)."""
    org = need(request)
    with tx() as conn:
        run(conn, "UPDATE organizers SET telegram_link_code = :c, telegram_link_expires = now() + interval '15 minutes' WHERE id = :g",
            c=secrets.token_hex(4).upper(), g=org["id"])
    return back("/cabinet/settings")


@router.post("/settings/telegram/off")
def telegram_off(request: Request):
    org = need(request)
    with tx() as conn:
        run(conn, "UPDATE organizers SET telegram_chat_id = NULL, telegram_link_code = NULL WHERE id = :g", g=org["id"])
    return back("/cabinet/settings")
