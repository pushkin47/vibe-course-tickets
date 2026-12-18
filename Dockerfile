# Один образ для сервиса (app) и фонового процесса (worker); миграции запускаются этим же образом.
FROM python:3.12-slim

# Работаем не от root: если в сервисе найдётся ошибка, у взломщика будет меньше прав.
RUN useradd --create-home --uid 10001 app
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY alembic.ini .
COPY migrations migrations
COPY app app
# Папка для писем-файлов, если почта не настроена; принадлежит пользователю app, иначе запись запрещена.
RUN mkdir -p /srv/var && chown app /srv/var
USER app

ENV PYTHONUNBUFFERED=1
EXPOSE 8100
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8100/api/health', timeout=2)"
# --proxy-headers: сервис стоит за Caddy и берёт адрес посетителя из X-Forwarded-For (для ограничения попыток входа).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8100", "--proxy-headers", "--forwarded-allow-ips", "*"]
