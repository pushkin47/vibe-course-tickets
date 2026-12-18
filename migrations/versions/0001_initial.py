"""Первая версия базы: организаторы, мероприятия, типы билетов, заказы, билеты и служебные таблицы.

Revision ID: 0001
Revises:
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE organizers (
        id              serial PRIMARY KEY,
        email           text NOT NULL UNIQUE CHECK (email = lower(email)),
        name            text NOT NULL,
        password_hash   text NOT NULL,
        is_admin        boolean NOT NULL DEFAULT false,
        telegram_chat_id      bigint UNIQUE,
        telegram_link_code    text UNIQUE,
        telegram_link_expires timestamptz,
        created_at      timestamptz NOT NULL DEFAULT now()
    );

    CREATE TABLE events (
        id               serial PRIMARY KEY,
        organizer_id     integer NOT NULL REFERENCES organizers(id),
        title            text NOT NULL,
        starts_at        timestamptz NOT NULL,
        timezone         text NOT NULL,
        duration_minutes integer NOT NULL DEFAULT 90 CHECK (duration_minutes > 0),
        venue            text NOT NULL,
        address          text NOT NULL DEFAULT '',
        description      text NOT NULL DEFAULT '',
        published        boolean NOT NULL DEFAULT true,
        created_at       timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX events_organizer ON events(organizer_id);

    -- taken: сколько билетов этого типа занято бронями и оплаченными заказами.
    -- Лимит защищает сама база: taken не может стать больше quota.
    CREATE TABLE ticket_types (
        id        serial PRIMARY KEY,
        event_id  integer NOT NULL REFERENCES events(id),
        name      text NOT NULL,
        price     integer NOT NULL CHECK (price >= 0),
        quota     integer NOT NULL CHECK (quota >= 0),
        taken     integer NOT NULL DEFAULT 0,
        CHECK (taken >= 0 AND taken <= quota)
    );

    -- Статусы заказа: reserved (бронь) -> paid; reserved -> expired; paid -> cancelled;
    -- оплата пришла после истечения брони, а мест нет: needs_review (разобрать вручную).
    CREATE TABLE orders (
        id               serial PRIMARY KEY,
        event_id         integer NOT NULL REFERENCES events(id),
        access_token     text NOT NULL UNIQUE,
        form_key         text NOT NULL UNIQUE,
        buyer_name       text NOT NULL,
        buyer_email      text NOT NULL,
        total            integer NOT NULL CHECK (total >= 0),
        status           text NOT NULL CHECK (status IN ('reserved', 'paid', 'expired', 'cancelled', 'needs_review')),
        expires_at       timestamptz NOT NULL,
        payment_attempt  integer NOT NULL DEFAULT 0,
        created_at       timestamptz NOT NULL DEFAULT now(),
        paid_at          timestamptz,
        cancelled_at     timestamptz,
        cancelled_by     integer REFERENCES organizers(id)
    );
    CREATE INDEX orders_event ON orders(event_id);
    CREATE INDEX orders_reserved ON orders(expires_at) WHERE status = 'reserved';

    CREATE TABLE order_items (
        id              serial PRIMARY KEY,
        order_id        integer NOT NULL REFERENCES orders(id),
        ticket_type_id  integer NOT NULL REFERENCES ticket_types(id),
        qty             integer NOT NULL CHECK (qty > 0),
        price           integer NOT NULL CHECK (price >= 0)
    );

    -- Билет: один вход для одного человека. code: длинный случайный код, только он попадает в QR.
    CREATE TABLE tickets (
        id              serial PRIMARY KEY,
        order_id        integer NOT NULL REFERENCES orders(id),
        ticket_type_id  integer NOT NULL REFERENCES ticket_types(id),
        event_id        integer NOT NULL REFERENCES events(id),
        code            text NOT NULL UNIQUE,
        status          text NOT NULL DEFAULT 'valid' CHECK (status IN ('valid', 'used', 'cancelled')),
        used_at         timestamptz,
        used_via        integer
    );
    CREATE INDEX tickets_order ON tickets(order_id);

    CREATE TABLE scanner_links (
        id           serial PRIMARY KEY,
        event_id     integer NOT NULL REFERENCES events(id),
        token        text NOT NULL UNIQUE,
        label        text NOT NULL DEFAULT '',
        created_at   timestamptz NOT NULL DEFAULT now(),
        disabled_at  timestamptz
    );

    -- Платёж в платёжном сервисе. У заказа может быть несколько попыток оплаты (после отказа).
    CREATE TABLE payments (
        id               text PRIMARY KEY,
        order_id         integer NOT NULL REFERENCES orders(id),
        amount           integer NOT NULL,
        idempotency_key  text NOT NULL UNIQUE,
        status           text NOT NULL DEFAULT 'created' CHECK (status IN ('created', 'succeeded', 'failed')),
        created_at       timestamptz NOT NULL DEFAULT now(),
        updated_at       timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX payments_order ON payments(order_id);

    -- Журнал уведомлений об оплате: каждое уведомление и результат его проверки.
    CREATE TABLE payment_log (
        id           serial PRIMARY KEY,
        received_at  timestamptz NOT NULL DEFAULT now(),
        payment_id   text,
        order_id     integer,
        result       text NOT NULL,
        detail       text NOT NULL DEFAULT ''
    );

    CREATE TABLE sessions (
        token_hash    text PRIMARY KEY,
        organizer_id  integer NOT NULL REFERENCES organizers(id),
        created_at    timestamptz NOT NULL DEFAULT now(),
        expires_at    timestamptz NOT NULL
    );

    CREATE TABLE login_attempts (
        id     serial PRIMARY KEY,
        email  text NOT NULL,
        ip     text NOT NULL,
        at     timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX login_attempts_at ON login_attempts(at);

    CREATE TABLE password_resets (
        token_hash    text PRIMARY KEY,
        organizer_id  integer NOT NULL REFERENCES organizers(id),
        expires_at    timestamptz NOT NULL,
        used_at       timestamptz
    );

    -- Кто и когда менял данные в кабинете (отмена заказа, отключение ссылки контролёра).
    CREATE TABLE audit_log (
        id            serial PRIMARY KEY,
        organizer_id  integer REFERENCES organizers(id),
        action        text NOT NULL,
        order_id      integer,
        detail        text NOT NULL DEFAULT '',
        at            timestamptz NOT NULL DEFAULT now()
    );

    -- Очередь писем и сообщений в Telegram. Если почта или Telegram не ответили, сообщение
    -- остаётся в очереди и отправляется повторно; dedupe_key не даёт поставить одно и то же дважды.
    CREATE TABLE outbox (
        id           serial PRIMARY KEY,
        kind         text NOT NULL CHECK (kind IN ('email', 'telegram')),
        dedupe_key   text NOT NULL UNIQUE,
        payload      jsonb NOT NULL,
        attempts     integer NOT NULL DEFAULT 0,
        next_try_at  timestamptz NOT NULL DEFAULT now(),
        sent_at      timestamptz,
        last_error   text,
        created_at   timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX outbox_pending ON outbox(next_try_at) WHERE sent_at IS NULL;

    CREATE TABLE daily_reports (
        event_id  integer NOT NULL REFERENCES events(id),
        day       date NOT NULL,
        PRIMARY KEY (event_id, day)
    );

    CREATE TABLE kv (
        key    text PRIMARY KEY,
        value  text NOT NULL
    );
    """)


def downgrade():
    op.execute("""
    DROP TABLE kv, daily_reports, outbox, audit_log, password_resets, login_attempts, sessions,
        payment_log, payments, scanner_links, tickets, order_items, orders, ticket_types, events, organizers;
    """)
