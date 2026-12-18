# Восстановление базы из копии

Инструкция на день аварии: команды выполняются по порядку, на сервере, из папки проекта (`~/tickets`).
Перед любыми действиями сделайте снимок сервера в панели провайдера.

## 1. Выбрать копию

Последние 7 копий лежат на сервере, 30 в хранилище S3.

```bash
ls -lt ~/backups/tickets | head
```

Если сервера больше нет или копий на нём нет, скачайте копию из хранилища (ключи из `.env`):

```bash
set -a; . ./.env; set +a
docker run --rm -e AWS_ACCESS_KEY_ID="$S3_ACCESS_KEY" -e AWS_SECRET_ACCESS_KEY="$S3_SECRET_KEY" -e AWS_DEFAULT_REGION="${S3_REGION:-us-east-1}" -e AWS_REQUEST_CHECKSUM_CALCULATION=when_required -e AWS_RESPONSE_CHECKSUM_VALIDATION=when_required \
  amazon/aws-cli --endpoint-url "$S3_ENDPOINT" s3 ls "s3://$S3_BUCKET/tickets/"
mkdir -p ~/restore
docker run --rm -v ~/restore:/out -e AWS_ACCESS_KEY_ID="$S3_ACCESS_KEY" -e AWS_SECRET_ACCESS_KEY="$S3_SECRET_KEY" -e AWS_DEFAULT_REGION="${S3_REGION:-us-east-1}" -e AWS_REQUEST_CHECKSUM_CALCULATION=when_required -e AWS_RESPONSE_CHECKSUM_VALIDATION=when_required \
  amazon/aws-cli --endpoint-url "$S3_ENDPOINT" s3 cp "s3://$S3_BUCKET/tickets/ИМЯ-ФАЙЛА.sql.gz" /out/
```

## 2. Пробное восстановление (рабочую базу не трогает)

Делайте его заранее и раз в месяц: так проверяется и копия, и эта инструкция.

```bash
COPY=~/restore/ИМЯ-ФАЙЛА.sql.gz      # или файл из ~/backups/tickets
docker run -d --name restore-test -e POSTGRES_PASSWORD=restore -e POSTGRES_DB=tickets postgres:16
sleep 10
gunzip -c "$COPY" | docker exec -i restore-test psql -q -U postgres -d tickets
docker exec restore-test psql -U postgres -d tickets -c "SELECT (SELECT count(*) FROM events) AS events, (SELECT count(*) FROM orders) AS orders, (SELECT count(*) FROM tickets) AS tickets"
docker compose --env-file .env -f deploy/compose.yaml exec db psql -U tickets -d tickets -c "SELECT (SELECT count(*) FROM events) AS events, (SELECT count(*) FROM orders) AS orders, (SELECT count(*) FROM tickets) AS tickets"
docker rm -f restore-test
```

Числа должны совпасть или почти совпасть: заказы, сделанные после копии, в ней отсутствуют.

## 3. Настоящее восстановление

Только если рабочая база потеряна или испорчена. Покупатели в это время не смогут купить билеты.

```bash
dc() { docker compose --env-file .env -f deploy/compose.yaml "$@"; }
dc stop app worker gateway                    # остановить всё, что пишет в базу
./deploy/backup.sh || true                     # копия того, что есть сейчас, даже испорченного
dc exec -T db psql -U tickets -d postgres -c "DROP DATABASE tickets WITH (FORCE)"
dc exec -T db psql -U tickets -d postgres -c "CREATE DATABASE tickets OWNER tickets"
gunzip -c "$COPY" | dc exec -T db psql -q -U tickets -d tickets
dc run --rm app alembic upgrade head          # если копия старше последней миграции
dc up -d
curl -fsS "https://$(grep -E '^DOMAIN=' .env | cut -d= -f2)/api/health"
```

После восстановления:

1. Сравните последний заказ в кабинете с уведомлениями о продажах в Telegram: заказы после копии придётся восстановить вручную по кабинету платёжного сервиса.
2. Напишите покупателям этих заказов, что билеты будут отправлены заново, и отправьте их кнопкой «Отправить билеты ещё раз».

## Чего не делать

- `docker compose down -v`: удаляет тома, то есть базу вместе с копией внутри Docker.
- Восстанавливать копию поверх работающей базы без остановки `app` и `worker`.
