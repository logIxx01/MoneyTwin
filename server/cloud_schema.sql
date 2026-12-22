-- Облачные таблицы MoneyTwin. Выполняется после moneytwin/schema.sql в той же схеме moneytwin
-- (см. server/README.md). Скрипт можно запускать повторно.
SET search_path TO moneytwin, pg_catalog;

-- Приглашения: администратор выдаёт одноразовый код, пользователь сам задаёт пароль.
CREATE TABLE IF NOT EXISTS mt_invites (
    user_id BIGINT PRIMARY KEY REFERENCES mt_users(id) ON DELETE CASCADE,
    digest TEXT UNIQUE NOT NULL CHECK (length(digest) = 64),
    expires_at TIMESTAMPTZ NOT NULL
);

-- Сеансы входа хранятся как SHA-256 от токена, срок — 12 часов.
CREATE TABLE IF NOT EXISTS mt_sessions (
    digest TEXT PRIMARY KEY CHECK (length(digest) = 64),
    user_id BIGINT NOT NULL REFERENCES mt_users(id) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS mt_sessions_user_idx ON mt_sessions(user_id, expires_at);

-- Ограничение попыток входа.
CREATE TABLE IF NOT EXISTS mt_auth_rate (
    scope TEXT PRIMARY KEY,
    retry_after TIMESTAMPTZ NOT NULL,
    attempts INTEGER NOT NULL
);

-- Почта: подтверждённый адрес нужен для восстановления пароля. Личные коды восстановления из профиля убраны.
ALTER TABLE mt_users ADD COLUMN IF NOT EXISTS email_verified_at TIMESTAMPTZ;
-- Согласие на ИИ-помощника (Gemini): без него обезличенные данные в Google не отправляются.
ALTER TABLE mt_users ADD COLUMN IF NOT EXISTS ai_enabled BOOLEAN NOT NULL DEFAULT FALSE;
DROP TABLE IF EXISTS mt_recovery_codes;
-- Коды из писем (server/email.js): ключ signup:почта — регистрация до создания аккаунта (имя, логин, хэш пароля
-- хранятся здесь), reset:id — восстановление пароля, verify:id — подтверждение почты в профиле.
CREATE TABLE IF NOT EXISTS mt_email_codes (
    key TEXT PRIMARY KEY,
    purpose TEXT NOT NULL CHECK (purpose IN ('signup', 'reset', 'verify')),
    email TEXT NOT NULL,
    login TEXT,
    user_id BIGINT REFERENCES mt_users(id) ON DELETE CASCADE,
    name TEXT,
    password_hash TEXT,
    digest TEXT NOT NULL CHECK (length(digest) = 64),
    attempts INTEGER NOT NULL DEFAULT 0,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS mt_email_codes_user_idx ON mt_email_codes(user_id);

-- Telegram-бот для «Входящих». Токен бота не хранится: только имя бота и SHA-256 секрета вебхука.
CREATE TABLE IF NOT EXISTS mt_telegram_bot (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    username TEXT NOT NULL,
    secret_digest TEXT NOT NULL CHECK (length(secret_digest) = 64),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Привязка чата Telegram к пользователю: одноразовый код на 15 минут, затем чат.
CREATE TABLE IF NOT EXISTS mt_telegram_codes (
    user_id BIGINT PRIMARY KEY REFERENCES mt_users(id) ON DELETE CASCADE,
    digest TEXT UNIQUE NOT NULL CHECK (length(digest) = 64),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS mt_telegram_links (
    user_id BIGINT PRIMARY KEY REFERENCES mt_users(id) ON DELETE CASCADE,
    chat_id BIGINT UNIQUE NOT NULL,
    linked_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Приложение для Android с уведомлениями Kaspi: одноразовый код на 15 минут, затем ключ телефона (SHA-256).
-- Один телефон на пользователя; ключ позволяет только добавлять черновики во «Входящие».
CREATE TABLE IF NOT EXISTS mt_phone_codes (
    user_id BIGINT PRIMARY KEY REFERENCES mt_users(id) ON DELETE CASCADE,
    digest TEXT UNIQUE NOT NULL CHECK (length(digest) = 64),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS mt_phone_links (
    user_id BIGINT PRIMARY KEY REFERENCES mt_users(id) ON DELETE CASCADE,
    digest TEXT UNIQUE NOT NULL CHECK (length(digest) = 64),
    device TEXT NOT NULL,
    linked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_at TIMESTAMPTZ
);
ALTER TABLE mt_inbox DROP CONSTRAINT IF EXISTS mt_inbox_source_check;
ALTER TABLE mt_inbox ADD CONSTRAINT mt_inbox_source_check CHECK (source IN ('telegram', 'wifi', 'kaspi'));

CREATE INDEX IF NOT EXISTS mt_goals_owner_idx ON mt_goals(user_id, due_on, id);

INSERT INTO mt_categories (name, name_key, kind) VALUES
    ('Зарплата', 'зарплата', 'income'), ('Подработка', 'подработка', 'income'),
    ('Продукты', 'продукты', 'expense'), ('Транспорт', 'транспорт', 'expense'),
    ('Развлечения', 'развлечения', 'expense'), ('Жильё', 'жильё', 'expense'),
    ('Здоровье', 'здоровье', 'expense'), ('Другое', 'другое', 'expense'),
    ('Переводы от людей', 'переводы от людей', 'income'), ('Переводы людям', 'переводы людям', 'expense'),
    ('Связь и подписки', 'связь и подписки', 'expense')
ON CONFLICT (name_key, kind) DO NOTHING;

-- Таблицы приложения закрыты от публичного API Supabase: доступ только у функции moneytwin.
REVOKE ALL ON SCHEMA moneytwin FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        EXECUTE 'REVOKE ALL ON SCHEMA moneytwin FROM anon, authenticated';
        EXECUTE 'REVOKE ALL ON ALL TABLES IN SCHEMA moneytwin FROM anon, authenticated';
    END IF;
END $$;
