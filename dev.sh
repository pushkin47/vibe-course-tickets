#!/usr/bin/env bash
# Запуск на своём компьютере: сервис (8100), учебный шлюз (8101) и фоновый процесс в одном окне. Ctrl+C останавливает всё.
set -euo pipefail
cd "$(dirname "$0")"
set -a; . ./.env; set +a
.venv/bin/alembic upgrade head
.venv/bin/uvicorn gateway.gateway:app --port 8101 &
.venv/bin/python -m app.worker &
trap 'kill $(jobs -p) 2>/dev/null' EXIT
.venv/bin/uvicorn app.main:app --port 8100 --reload
