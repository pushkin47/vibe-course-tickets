#!/usr/bin/env bash
# Выкладка новой версии сервиса билетов. Запуск из папки проекта на сервере: ./deploy/deploy.sh
# Порядок: код -> копия базы -> сборка -> миграции -> запуск -> проверка. Если копия или миграция не удались, новая версия не запускается.
set -euo pipefail
cd "$(dirname "$0")/.."
DC=(docker compose --env-file .env -f deploy/compose.yaml)

if [ ! -f .env ]; then
  echo "Нет файла .env. Скопируйте .env.example в .env и заполните." >&2
  exit 1
fi

echo "1/6 Забираю новую версию из Git"
git pull --ff-only

echo "2/6 Копия базы перед выкладкой"
if "${DC[@]}" ps --status running db | grep -q db; then
  ./deploy/backup.sh
else
  echo "База ещё не запущена (первая выкладка), копию пропускаю"
fi

echo "3/6 Собираю новую версию"
"${DC[@]}" build

echo "4/6 Миграции базы"
"${DC[@]}" up -d db
"${DC[@]}" run --rm app alembic upgrade head
"${DC[@]}" run --rm app alembic current

echo "5/6 Запускаю новую версию"
"${DC[@]}" up -d
"${DC[@]}" ps

echo "6/6 Проверяю сервис"
DOMAIN=$(grep -E '^DOMAIN=' .env | cut -d= -f2)
for i in 1 2 3 4 5 6 7 8 9 10; do
  if curl -fsS -o /dev/null "https://$DOMAIN/api/health"; then break; fi
  sleep 3
done
curl -fsS -o /dev/null -w "Главная: %{http_code}\n" "https://$DOMAIN/"
curl -fsS "https://$DOMAIN/api/health" && echo
echo "Готово"
