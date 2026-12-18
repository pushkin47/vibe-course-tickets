#!/usr/bin/env bash
# Копия базы: pg_dump -> сжатый файл с датой в ~/backups/tickets, последние 7 на сервере,
# отправка в объектное хранилище S3 (последние 30 там). Если что-то не удалось, сообщение в Telegram администратору.
# Расписание на сервере (crontab -e): 0 3 * * * /home/deploy/tickets/deploy/backup.sh >> /home/deploy/backups/backup.log 2>&1
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
DIR="$HOME/backups/tickets"
mkdir -p "$DIR"
FILE="$DIR/tickets-$(date -u +%Y-%m-%d-%H%M).sql.gz"
trap 'rm -f "$FILE.part"' EXIT   # недоделанная копия не должна остаться рядом с настоящими

alert() {
  echo "ОШИБКА: $1" >&2
  if [ -n "${TELEGRAM_BOT_TOKEN:-}" ] && [ -n "${TELEGRAM_ADMIN_CHAT_ID:-}" ]; then
    curl -fsS -o /dev/null "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" \
      --data-urlencode "chat_id=${TELEGRAM_ADMIN_CHAT_ID}" --data-urlencode "text=Копия базы билетов: $1" || true
  fi
  exit 1
}

docker compose --env-file .env -f deploy/compose.yaml exec -T db pg_dump -U tickets -d tickets --no-owner \
  | gzip > "$FILE.part" || alert "pg_dump не удался"
# Пустая или почти пустая копия хуже, чем никакой: проверяем, что в ней есть таблица заказов.
gunzip -c "$FILE.part" | grep -q "CREATE TABLE public.orders" || alert "в копии нет таблицы orders"
mv "$FILE.part" "$FILE"
echo "$(date -u +%FT%TZ) копия $FILE, размер $(du -h "$FILE" | cut -f1)"

ls -1t "$DIR"/tickets-*.sql.gz | tail -n +8 | xargs -r rm --

if [ -n "${S3_BUCKET:-}" ]; then
  # aws-cli из официального образа: на сервер ничего не ставим. Ключи только из .env.
  # Контрольные суммы только когда требуются: новые aws-cli 2 по умолчанию шлют заголовки, которые
  # S3-совместимые хранилища (Timeweb Cloud, Beget) не принимают. Регион из .env: ru-1 у Timeweb Cloud, ru1 у Beget.
  S3=(docker run --rm -e AWS_ACCESS_KEY_ID="$S3_ACCESS_KEY" -e AWS_SECRET_ACCESS_KEY="$S3_SECRET_KEY" -e AWS_DEFAULT_REGION="${S3_REGION:-us-east-1}"
      -e AWS_REQUEST_CHECKSUM_CALCULATION=when_required -e AWS_RESPONSE_CHECKSUM_VALIDATION=when_required
      -v "$DIR:/backups:ro" amazon/aws-cli --endpoint-url "$S3_ENDPOINT")
  "${S3[@]}" s3 cp "/backups/$(basename "$FILE")" "s3://$S3_BUCKET/tickets/" >/dev/null || alert "не удалось отправить копию в S3"
  echo "отправлено в s3://$S3_BUCKET/tickets/$(basename "$FILE")"
  "${S3[@]}" s3 ls "s3://$S3_BUCKET/tickets/" | awk '{print $4}' | grep '^tickets-' | sort -r | tail -n +31 | while read -r old; do
    "${S3[@]}" s3 rm "s3://$S3_BUCKET/tickets/$old" >/dev/null
  done
else
  alert "S3_BUCKET не задан: копия есть только на этом сервере"
fi
