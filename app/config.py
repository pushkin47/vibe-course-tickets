"""Настройки сервиса. Всё берётся из переменных окружения (на сервере из файла .env), секретов в коде нет."""
import os
from dataclasses import dataclass


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class Settings:
    database_url: str
    base_url: str  # адрес сервиса снаружи, из него собираются ссылки в письмах
    site_name: str
    cookie_secure: bool
    hold_minutes: int
    currency: str  # подпись к цене: пусто, «₽», «€» и т.п.
    default_timezone: str
    # Платёжный сервис (в учебном проекте учебный шлюз)
    gateway_api_url: str  # куда обращается наш сервер
    gateway_api_key: str
    gateway_webhook_secret: str
    webhook_url: str  # куда шлюз шлёт уведомления; внутри Docker это адрес контейнера app
    # Telegram
    telegram_token: str
    telegram_admin_chat_id: str  # кому писать о сбоях копий и сервера
    # Почта
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    mail_from: str
    outbox_dir: str  # если SMTP не настроен, письма складываются сюда файлами .eml


def load() -> Settings:
    base_url = _env("BASE_URL", "http://localhost:8100").rstrip("/")
    return Settings(
        database_url=_env("DATABASE_URL", "postgresql+psycopg://postgres@127.0.0.1:55432/tickets"),
        base_url=base_url,
        site_name=_env("SITE_NAME", "Малый зал"),
        cookie_secure=_env("COOKIE_SECURE", "1") == "1",
        hold_minutes=int(_env("HOLD_MINUTES", "15")),
        currency=_env("CURRENCY"),
        default_timezone=_env("DEFAULT_TIMEZONE", "UTC"),
        gateway_api_url=_env("GATEWAY_API_URL", "http://127.0.0.1:8101").rstrip("/"),
        gateway_api_key=_env("GATEWAY_API_KEY"),
        gateway_webhook_secret=_env("GATEWAY_WEBHOOK_SECRET"),
        webhook_url=_env("WEBHOOK_URL", base_url + "/api/payments/webhook"),
        telegram_token=_env("TELEGRAM_BOT_TOKEN"),
        telegram_admin_chat_id=_env("TELEGRAM_ADMIN_CHAT_ID"),
        smtp_host=_env("SMTP_HOST"),
        smtp_port=int(_env("SMTP_PORT", "465")),
        smtp_user=_env("SMTP_USER"),
        smtp_password=_env("SMTP_PASSWORD"),
        mail_from=_env("MAIL_FROM", "tickets@example.com"),
        outbox_dir=_env("OUTBOX_DIR", "var/outbox"),
    )


settings = load()
