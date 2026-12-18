"""Форматирование дат и сумм для страниц, писем и сообщений."""
import html
from datetime import datetime
from zoneinfo import ZoneInfo

from app.config import settings

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"]
MONTHS_SHORT = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
WEEKDAYS_LONG = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]


def esc(s) -> str:
    return html.escape(str(s))


def local(dt: datetime, tz: str) -> datetime:
    return dt.astimezone(ZoneInfo(tz))


def money(n: int) -> str:
    s = f"{n:,}".replace(",", " ")
    return f"{s} {settings.currency}" if settings.currency else s


def date_short(dt: datetime, tz: str) -> str:
    d = local(dt, tz)
    return f"{d.day} {MONTHS[d.month - 1]}"


def date_long(dt: datetime, tz: str) -> str:
    d = local(dt, tz)
    return f"{d.day} {MONTHS[d.month - 1]}, {WEEKDAYS_LONG[d.weekday()]}, {d:%H:%M}"


def time(dt: datetime, tz: str) -> str:
    return f"{local(dt, tz):%H:%M}"


def day_num(dt, tz):
    return local(dt, tz).day


def month_short(dt, tz):
    return MONTHS_SHORT[local(dt, tz).month - 1]


def weekday(dt, tz):
    return WEEKDAYS[local(dt, tz).weekday()]
