# Сервис продажи билетов: эталонный проект курса «Вайбкодинг»

Продажа билетов на небольшие мероприятия: афиша, покупка с бронью и оплатой, письмо с QR-кодом, кабинет организатора, сканер на входе, бот в Telegram, копии базы. Организаторы и мероприятия вымышлены. Проект показывает, что получается, если пройти части 3-4 курса.

Стек: Python, FastAPI, PostgreSQL, Alembic, Docker Compose, Caddy.

## Что где лежит

| Файл | Зачем | Модуль курса |
|---|---|---|
| `docs/SPEC.md` | бриф: роли, сценарии, данные, статусы, первая версия | М11 |
| `docs/PLAN.md`, `docs/PROGRESS.md` | план по шагам и где остановились | М11 |
| `AGENTS.md` | правила для агента | М11 |
| `DESIGN.md` | правила внешнего вида и запреты | М12 |
| `migrations/` | структура базы по шагам | М11, М18 |
| `app/orders.py` | бронь, лимит билетов, выпуск билетов, отмена | М12 |
| `app/payments.py`, `gateway/` | оплата и учебный платёжный шлюз | М13 |
| `app/auth.py`, `app/cabinet.py` | вход и кабинет организатора | М14 |
| `app/scanner.py`, `app/static/scan.js` | сканер контролёра | М15 |
| `app/notify.py`, `app/worker.py` | письма, бот, итоги дня, очередь | М16 |
| `tests/` | тесты главных правил | М17 |
| `deploy/` | сервер: compose, Caddy, выкладка, копии базы, проверка сервера | М18 |
| `docs/RESTORE.md` | восстановление базы из копии | М18 |

## Запуск на своём компьютере

Нужны Python 3.12 и PostgreSQL 14 или новее (или Docker, см. ниже).

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest
cp .env.example .env
```

В `.env` для своего компьютера поменяйте: `BASE_URL=http://localhost:8100`, `COOKIE_SECURE=0`, `DATABASE_URL` на свою базу, `GATEWAY_API_URL=http://127.0.0.1:8101`, `GATEWAY_PUBLIC_URL=http://127.0.0.1:8101`, `WEBHOOK_URL=http://127.0.0.1:8100/api/payments/webhook`, придумайте `GATEWAY_API_KEY` и `GATEWAY_WEBHOOK_SECRET`.

```bash
.venv/bin/alembic upgrade head
.venv/bin/python -m app.cli seed      # тестовые организаторы, мероприятия и заказы
./dev.sh                              # сервис, шлюз и фоновый процесс
```

Откройте http://localhost:8100. Кабинет: http://localhost:8100/cabinet, почта `anna@example.com` или `dmitry@example.com`, пароль из `app/cli.py` (`SEED_PASSWORD`). Без настроек почты письма складываются файлами в `var/outbox/`, без токена бота сообщения печатаются в окне `dev.sh`.

Тесты (на отдельной базе, она очищается перед каждым тестом):

```bash
TEST_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5432/tickets_test .venv/bin/python -m pytest -q
```

## Выкладка на сервер (кратко)

Подробно в модуле 18 курса.

1. A-запись `tickets` в DNS домена указывает на IP сервера.
2. На сервере Docker, открыты порты 80 и 443, проект склонирован, `.env.example` скопирован в `.env` и заполнен.
3. Первый организатор: `docker compose --env-file .env -f deploy/compose.yaml run --rm app python -m app.cli create-organizer почта "Имя"`.
4. Запуск и каждое обновление: `./deploy/deploy.sh` (копия базы, сборка, миграции, запуск, проверка).
5. Расписание (`crontab -e`): `deploy/backup.sh` каждую ночь, `deploy/healthcheck.sh` каждый час.
6. Пробное восстановление по `docs/RESTORE.md`.

Если сервер общий с другим сайтом, Caddy выносят в отдельную папку и раздают оба проекта одним Caddy (модуль 18).

## Учебный шлюз и настоящая оплата

Контейнер `gateway` изображает платёжный сервис: платёжная страница с кнопками «Оплатить», «Отказ банка», «Оплатить и прислать уведомление дважды», «Оплатить, уведомление отправить позже» и подписанные уведомления. Денег он не списывает и на настоящем запуске заменяется платёжным сервисом вашей страны: меняется `app/payments.py` (создание платежа и проверка уведомления) и убираются блоки шлюза из `deploy/compose.yaml` и `deploy/caddy/Caddyfile`.
