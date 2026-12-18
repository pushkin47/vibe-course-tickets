"""Сканер контролёра: страница по секретной ссылке мероприятия и проверка билета на сервере.

Решает сервер, а не страница: только он знает, что билет пять минут назад прошёл через другой вход.
Отметка «использован» делается одним запросом UPDATE ... WHERE status = 'valid': два контролёра у двух дверей
не пропустят один билет дважды, второй запрос просто не найдёт действующий билет.
"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.exceptions import HTTPException

from app import fmt
from app.db import one, tx
from app.orders import normalize_code
from app.web import page

router = APIRouter()


def _link(conn, token: str):
    link = one(conn, """
        SELECT s.id, s.event_id, s.label, e.title, e.starts_at, e.timezone
        FROM scanner_links s JOIN events e ON e.id = s.event_id
        WHERE s.token = :t AND s.disabled_at IS NULL
    """, t=token)
    if not link:
        raise HTTPException(404, "Ссылка больше не действует")
    return link


@router.get("/scan/{token}", response_class=HTMLResponse)
def scan_page(request: Request, token: str):
    with tx() as conn:
        link = _link(conn, token)
    return page(request, "scan.html", link=link, token=token)


def check_ticket(conn, event_id: int, link_id: int, raw_code: str, tz: str) -> dict:
    code = normalize_code(raw_code)
    t = one(conn, """
        UPDATE tickets k SET status = 'used', used_at = now(), used_via = :l
        FROM orders o, ticket_types t
        WHERE k.code = :c AND k.event_id = :e AND k.status = 'valid' AND o.id = k.order_id AND t.id = k.ticket_type_id
        RETURNING o.buyer_name, t.name AS type
    """, c=code, e=event_id, l=link_id)
    if t:
        return {"result": "ok", "title": "Проходите", "detail": f"{t['type']} · {t['buyer_name']}"}
    t = one(conn, "SELECT event_id, status, used_at FROM tickets WHERE code = :c", c=code)
    if t is None:
        return {"result": "not_found", "title": "Билет не найден", "detail": "Проверьте код. Если вводили руками, сверьте буквы и цифры."}
    if t["event_id"] != event_id:
        return {"result": "other_event", "title": "Билет не на это мероприятие", "detail": ""}
    if t["status"] == "cancelled":
        return {"result": "cancelled", "title": "Билет отменён", "detail": ""}
    return {"result": "used", "title": f"Уже прошёл в {fmt.time(t['used_at'], tz)}", "detail": "Этот билет уже отметили на входе."}


@router.post("/api/scan/{token}")
async def scan_check(request: Request, token: str):
    data = await request.json()
    code = str(data.get("code", ""))[:64]
    with tx() as conn:
        link = _link(conn, token)
        res = check_ticket(conn, link["event_id"], link["id"], code, link["timezone"])
    return JSONResponse(res)
