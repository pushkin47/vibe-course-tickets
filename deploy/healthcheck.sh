#!/usr/bin/env bash
# Проверка сервера изнутри, раз в час (crontab -e): 0 * * * * /home/deploy/tickets/deploy/healthcheck.sh
# Пишет в Telegram администратору одно сообщение, если что-то не так. Если всё в порядке, молчит.
set -uo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
problems=()

used=$(df --output=pcent / | tail -1 | tr -dc '0-9')
[ "$used" -gt 80 ] && problems+=("диск занят на ${used}%")

for s in caddy db app worker; do
  docker compose --env-file .env -f deploy/compose.yaml ps --status running "$s" | grep -q "$s" || problems+=("контейнер $s не запущен")
done

last=$(ls -1t "$HOME"/backups/tickets/tickets-*.sql.gz 2>/dev/null | head -1)
if [ -z "$last" ] || [ $(( $(date +%s) - $(stat -c %Y "$last") )) -gt 90000 ]; then
  problems+=("нет копии базы за последние сутки")
fi

end=$(echo | openssl s_client -servername "$DOMAIN" -connect "$DOMAIN:443" 2>/dev/null | openssl x509 -noout -enddate 2>/dev/null | cut -d= -f2)
if [ -z "$end" ]; then
  problems+=("не удалось проверить сертификат HTTPS")
elif [ $(( ($(date -d "$end" +%s) - $(date +%s)) / 86400 )) -lt 14 ]; then
  problems+=("сертификат HTTPS истекает $end")
fi

if [ ${#problems[@]} -gt 0 ]; then
  text="Сервер билетов ($DOMAIN): $(IFS='; '; echo "${problems[*]}")"
  echo "$text"
  if [ -n "${TELEGRAM_BOT_TOKEN:-}" ] && [ -n "${TELEGRAM_ADMIN_CHAT_ID:-}" ]; then
    curl -fsS -o /dev/null "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" \
      --data-urlencode "chat_id=${TELEGRAM_ADMIN_CHAT_ID}" --data-urlencode "text=$text"
  fi
fi
