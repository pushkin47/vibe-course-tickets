# Учебный платёжный шлюз. При подключении настоящего платёжного сервиса этот контейнер убирают.
FROM python:3.12-slim
RUN useradd --create-home --uid 10001 app && pip install --no-cache-dir "fastapi==0.168.3" "uvicorn[standard]" python-multipart "httpx>=0.27,<1"
WORKDIR /srv
COPY gateway.py gateway/gateway.py
RUN touch gateway/__init__.py && mkdir -p /data && chown app /data
USER app
ENV GATEWAY_DB=/data/gateway.sqlite3 PYTHONUNBUFFERED=1
EXPOSE 8101
CMD ["uvicorn", "gateway.gateway:app", "--host", "0.0.0.0", "--port", "8101"]
