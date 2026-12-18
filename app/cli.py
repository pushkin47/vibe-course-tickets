"""Команды для владельца сервиса.

  python -m app.cli create-organizer anna@example.com "Анна Белова"   завести организатора (пароль спросит)
  python -m app.cli seed                                              тестовые данные для своего компьютера
"""
import getpass
import secrets
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app import auth, orders
from app.config import settings
from app.db import one, run, tx


def create_organizer(email: str, name: str, admin: bool = False) -> None:
    password = getpass.getpass("Пароль (не короче 10 символов): ")
    if len(password) < 10:
        sys.exit("Пароль короче 10 символов")
    with tx() as conn:
        run(conn, "INSERT INTO organizers (email, name, password_hash, is_admin) VALUES (:e, :n, :h, :a)",
            e=email.strip().lower(), n=name, h=auth.hash_password(password), a=admin)
    print(f"Организатор {email} создан")


SEED_PASSWORD = "test-password-1"  # только для тестовых данных на своём компьютере

EVENTS = {
    "anna@example.com": ("Анна Белова", [
        ("Лекция о кофе: от зерна до чашки", 9, 19, "Лекторий «Тёплый свет»", "Садовая, 12, второй этаж", 90,
         "Как зерно становится напитком: сорта, обжарка, помол и почему одна и та же пачка даёт разный вкус.\n\n"
         "Для тех, кто пьёт кофе каждый день и хочет понимать, что в чашке. В конце дегустация трёх обжарок.",
         [("Обычный", 1500, 40), ("Студенческий", 900, 10)]),
        ("Как слушать джаз", 23, 19, "Лекторий «Тёплый свет»", "Садовая, 12, второй этаж", 120,
         "Пять записей, которые объясняют, как устроена импровизация. Слушаем фрагменты и разбираем, что в них происходит.",
         [("Обычный", 1200, 30)]),
    ]),
    "dmitry@example.com": ("Дмитрий Ким", [
        ("Трио «Северный ветер»: концерт в малом зале", 16, 20, "Клуб «Подвал»", "Береговая, 3, вход со двора", 100,
         "Камерный концерт: фортепиано, контрабас, барабаны. Свои пьесы и пара стандартов. Мест немного, стоя не пускаем.",
         [("Танцпол", 1500, 3), ("Столик", 2500, 8)]),
        ("Мастер-класс по гончарному кругу", 30, 18, "Мастерская «Глина»", "Заводская, 7, корпус 2", 150,
         "Первое знакомство с кругом: центровка, стенки, своя чашка. Глина, фартуки и обжиг включены.",
         [("Участник", 3000, 12)]),
    ]),
}


def seed() -> None:
    tz = settings.default_timezone
    today = datetime.now(ZoneInfo(tz)).replace(hour=0, minute=0, second=0, microsecond=0)
    with tx() as conn:
        if one(conn, "SELECT 1 FROM organizers LIMIT 1"):
            sys.exit("В базе уже есть данные: тестовые данные добавляются только в пустую базу")
        for email, (name, events) in EVENTS.items():
            org = one(conn, "INSERT INTO organizers (email, name, password_hash, is_admin) VALUES (:e, :n, :h, :a) RETURNING id",
                      e=email, n=name, h=auth.hash_password(SEED_PASSWORD), a=email.startswith("anna"))["id"]
            for title, days, hour, venue, address, minutes, descr, types in events:
                ev = one(conn, """
                    INSERT INTO events (organizer_id, title, starts_at, timezone, duration_minutes, venue, address, description)
                    VALUES (:g, :t, :s, :tz, :m, :v, :a, :d) RETURNING id
                """, g=org, t=title, s=today + timedelta(days=days, hours=hour), tz=tz, m=minutes, v=venue, a=address, d=descr)["id"]
                for tname, price, quota in types:
                    run(conn, "INSERT INTO ticket_types (event_id, name, price, quota) VALUES (:e, :n, :p, :q)", e=ev, n=tname, p=price, q=quota)
            run(conn, "INSERT INTO scanner_links (event_id, token, label) SELECT id, :t, 'Главный вход' FROM events WHERE organizer_id = :g ORDER BY id LIMIT 1",
                t=secrets.token_urlsafe(24), g=org)
    # Несколько заказов: оплаченные, бронь и истёкшая бронь.
    buyers = [("Олег Смирнов", "oleg@example.com", 1, {1: 2}), ("Мария Ли", "maria@example.com", 1, {2: 1}),
              ("Ирина Ткач", "irina@example.com", 3, {4: 1}), ("Пётр Орлов", "petr@example.com", 1, {1: 1})]
    for i, (name, email, event_id, items) in enumerate(buyers):
        h = orders.hold(event_id, items, name, email, f"seed-{i}")
        with tx() as conn:
            if i < 3:
                orders.confirm_payment(conn, h.order_id)
            else:
                run(conn, "UPDATE orders SET expires_at = now() - interval '1 minute' WHERE id = :o", o=h.order_id)
                orders.expire_holds(conn)
    orders.hold(3, {5: 1}, "Анна Ким", "anna.kim@example.com", "seed-hold")
    print(f"Тестовые данные добавлены. Вход в кабинет: anna@example.com или dmitry@example.com, пароль {SEED_PASSWORD}")


if __name__ == "__main__":
    cmd = sys.argv[1:] or ["help"]
    if cmd[0] == "create-organizer" and len(cmd) >= 3:
        create_organizer(cmd[1], cmd[2], admin="--admin" in cmd)
    elif cmd[0] == "seed":
        seed()
    else:
        print(__doc__)
