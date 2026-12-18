"""Вход организатора: пароль хранится только хэшем (argon2), сессия в cookie, ограничение попыток входа.

Своей криптографии здесь нет: хэш делает библиотека argon2-cffi, случайные строки модуль secrets.
"""
import hashlib
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Request

from app.db import one, run, tx

ph = PasswordHasher()
COOKIE = "session"
SESSION_DAYS = 14
MAX_FAILS = 5  # неудачных попыток за 15 минут с одного адреса или для одной почты
LOGIN_ERROR = "Неверная почта или пароль"  # одно сообщение для обоих случаев: не подсказываем, какие почты есть
# Хэш случайного пароля: если почты нет, всё равно тратим время на проверку, чтобы по времени ответа
# нельзя было узнать, зарегистрирована ли почта.
_DUMMY = ph.hash(secrets.token_urlsafe(16))


def _h(token: str) -> str:
    """В базе храним хэш токена сессии: утёкшая копия базы не даёт войти."""
    return hashlib.sha256(token.encode()).hexdigest()


def hash_password(password: str) -> str:
    return ph.hash(password)


def client_ip(request: Request) -> str:
    # Сервис стоит за Caddy: настоящий адрес посетителя он передаёт в X-Forwarded-For последним.
    fwd = request.headers.get("x-forwarded-for")
    return fwd.split(",")[-1].strip() if fwd else (request.client.host if request.client else "?")


def too_many_attempts(email: str, ip: str) -> bool:
    with tx() as conn:
        r = one(conn, """
            SELECT count(*) FILTER (WHERE ip = :ip) AS by_ip, count(*) FILTER (WHERE email = :e) AS by_email
            FROM login_attempts WHERE at > now() - interval '15 minutes'
        """, ip=ip, e=email)
    return r["by_ip"] >= MAX_FAILS or r["by_email"] >= MAX_FAILS


def login(email: str, password: str, ip: str) -> tuple[str | None, str | None]:
    """Возвращает (токен сессии, ошибка)."""
    email = email.strip().lower()
    if too_many_attempts(email, ip):
        return None, "Слишком много попыток. Подождите 15 минут или восстановите пароль."
    with tx() as conn:
        org = one(conn, "SELECT id, password_hash FROM organizers WHERE email = :e", e=email)
    try:
        ph.verify(org["password_hash"] if org else _DUMMY, password)
        ok = org is not None
    except (VerificationError, InvalidHashError):
        ok = False
    with tx() as conn:
        if not ok:
            run(conn, "INSERT INTO login_attempts (email, ip) VALUES (:e, :ip)", e=email, ip=ip)
            return None, LOGIN_ERROR
        if ph.check_needs_rehash(org["password_hash"]):
            run(conn, "UPDATE organizers SET password_hash = :h WHERE id = :id", h=ph.hash(password), id=org["id"])
        token = secrets.token_urlsafe(32)
        run(conn, "INSERT INTO sessions (token_hash, organizer_id, expires_at) VALUES (:t, :o, now() + make_interval(days => :d))",
            t=_h(token), o=org["id"], d=SESSION_DAYS)
        run(conn, "DELETE FROM login_attempts WHERE email = :e", e=email)
    return token, None


def current_organizer(request: Request):
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    with tx() as conn:
        return one(conn, """
            SELECT g.id, g.name, g.email, g.is_admin, g.telegram_chat_id FROM sessions s JOIN organizers g ON g.id = s.organizer_id
            WHERE s.token_hash = :t AND s.expires_at > now()
        """, t=_h(token))


def logout(token: str | None) -> None:
    """Выход завершает сессию на сервере: украденная cookie после выхода не работает."""
    if token:
        with tx() as conn:
            run(conn, "DELETE FROM sessions WHERE token_hash = :t", t=_h(token))


def start_reset(email: str) -> str | None:
    """Токен для ссылки восстановления (действует 1 час, срабатывает один раз). None, если почты нет."""
    with tx() as conn:
        org = one(conn, "SELECT id FROM organizers WHERE email = :e", e=email.strip().lower())
        if not org:
            return None
        token = secrets.token_urlsafe(32)
        run(conn, "INSERT INTO password_resets (token_hash, organizer_id, expires_at) VALUES (:t, :o, now() + interval '1 hour')",
            t=_h(token), o=org["id"])
        return token


def finish_reset(token: str, new_password: str) -> bool:
    with tx() as conn:
        r = one(conn, """
            UPDATE password_resets SET used_at = now()
            WHERE token_hash = :t AND used_at IS NULL AND expires_at > now()
            RETURNING organizer_id
        """, t=_h(token))
        if not r:
            return False
        run(conn, "UPDATE organizers SET password_hash = :h WHERE id = :o", h=ph.hash(new_password), o=r["organizer_id"])
        run(conn, "DELETE FROM sessions WHERE organizer_id = :o", o=r["organizer_id"])  # выйти на всех устройствах
        return True
