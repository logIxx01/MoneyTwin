import hashlib
import hmac
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import psycopg
from psycopg import errors
from psycopg.rows import dict_row

from .backup import parse_backup
from .finance import (ACCOUNT_KINDS, CADENCES, CATEGORIES, CURRENCIES, GOAL_KINDS, KINDS, MAX_MINOR, ROLES, UserError, month_bounds,
                      next_due, value_summary)


ITERATIONS = 600_000
# Влияние операции на остаток счёта: доход и возврат из цели увеличивают его, расход и перевод в цель уменьшают.
SIGNED = "CASE WHEN o.kind IN ('income','from_goal') THEN o.amount_minor ELSE -o.amount_minor END"


def check_memo(memo):
    memo = str(memo).strip()
    if len(memo) > 500 or '\x00' in memo:
        raise UserError('Комментарий может содержать до 500 символов.')
    return memo


def clean(value, label, limit=100):
    value = str(value).strip()
    if not value or len(value) > limit or '\x00' in value:
        raise UserError(f'Заполните поле «{label}» (до {limit} символов).')
    return value


def login_name(value):
    value = value.strip().lower()
    if not re.fullmatch(r'[a-z0-9_.-]{3,32}', value):
        raise UserError('В логине должно быть от 3 до 32 латинских букв, цифр или символов . _ -')
    return value


def email_address(value):
    value = value.strip().casefold()
    if value and (len(value) > 200 or not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', value)):
        raise UserError('Проверьте адрес электронной почты.')
    return value


def hash_password(password):
    salt = secrets.token_bytes(16)
    value = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, ITERATIONS)
    return f'{ITERATIONS}${salt.hex()}${value.hex()}'


def check_password(password, encoded):
    if len(password) > 128:
        return False
    iterations, salt, expected = encoded.split('$')
    result = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), int(iterations))
    return hmac.compare_digest(result.hex(), expected)


def new_password(password):
    if not 8 <= len(password) <= 128 or not password.strip():
        raise UserError('Пароль должен содержать от 8 до 128 символов.')
    return hash_password(password)


class Store:
    def __init__(self, dsn):
        self.db = psycopg.connect(dsn, connect_timeout=5, autocommit=True, row_factory=dict_row)
        self.user_id = None
        self.db.execute(Path(__file__).with_name('schema.sql').read_text(encoding='utf-8'), prepare=False)
        with self.db.transaction():
            for name, kind in CATEGORIES:
                self.db.execute('INSERT INTO mt_categories (name, name_key, kind) VALUES (%s,%s,%s) '
                                'ON CONFLICT (name_key,kind) DO NOTHING', (name, name.casefold(), kind))

    def close(self):
        self.db.close()

    def rows(self, sql, params=()):
        return self.db.execute(sql, params).fetchall()

    def one(self, sql, params=()):
        return self.db.execute(sql, params).fetchone()

    def configured(self):
        return self.one('SELECT EXISTS (SELECT 1 FROM mt_users) AS ready')['ready']

    def _insert_user(self, name, login, password, email, role):
        login = login_name(login)
        name = clean(name, 'Имя')
        email = email_address(email)
        if role not in ROLES:
            raise UserError('Укажите допустимую роль.')
        try:
            with self.db.transaction():
                user = self.one('INSERT INTO mt_users (name,login,password_hash,email,role) VALUES (%s,%s,%s,%s,%s) '
                                'RETURNING id', (name, login, new_password(password), email, role))
                for label, kind in [('Банковский счёт', 'bank'), ('Наличные', 'cash')]:
                    self.db.execute('INSERT INTO mt_accounts (user_id,name,name_key,kind) VALUES (%s,%s,%s,%s)',
                                    (user['id'], label, label.casefold(), kind))
        except errors.UniqueViolation as error:
            raise UserError('Этот логин или электронная почта уже заняты.') from error
        return user['id']

    def bootstrap_admin(self, name, login, password, email):
        with self.db.transaction():
            self.db.execute('LOCK TABLE mt_users IN SHARE ROW EXCLUSIVE MODE')
            if self.configured():
                raise UserError('База уже настроена.')
            return self._insert_user(name, login, password, email, 'admin')

    def register(self, name, login, password, email):
        with self.db.transaction():
            if not self.configured():
                raise UserError('Сначала настройте владельца базы.')
            return self._insert_user(name, login, password, email, 'user')

    def login(self, identity, password):
        self.user_id = None
        identity = identity.strip().casefold()
        if not identity or not password:
            raise UserError('Введите логин и пароль.')
        user = self.one('SELECT * FROM mt_users WHERE login=%s OR email=%s', (identity, identity))
        if not user or not check_password(password, user['password_hash']):
            raise UserError('Неверный логин или пароль.')
        if not user['active']:
            raise UserError('Аккаунт заблокирован. Обратитесь к администратору.')
        self.user_id = user['id']
        return self.profile()

    def logout(self):
        self.user_id = None

    def profile(self):
        user = self.one('SELECT id,name,login,email,role,theme FROM mt_users WHERE id=%s AND active', (self.user_id,))
        if not user:
            self.logout()
            raise UserError('Войдите в MoneyTwin.')
        return user

    def change_profile(self, name, email):
        user = self.profile()
        try:
            self.db.execute('UPDATE mt_users SET name=%s,email=%s WHERE id=%s',
                            (clean(name, 'Имя'), email_address(email), user['id']))
        except errors.UniqueViolation as error:
            raise UserError('Эта электронная почта уже занята.') from error

    def set_theme(self, theme):
        user = self.profile()
        if theme not in ('light', 'dark'):
            raise UserError('Выберите светлую или тёмную тему.')
        self.db.execute('UPDATE mt_users SET theme=%s WHERE id=%s', (theme, user['id']))

    def change_password(self, previous, password):
        user = self.profile()
        with self.db.transaction():
            saved = self.one('SELECT password_hash FROM mt_users WHERE id=%s FOR UPDATE', (user['id'],))
            if not check_password(previous, saved['password_hash']):
                raise UserError('Текущий пароль введён неверно.')
            self.db.execute('UPDATE mt_users SET password_hash=%s WHERE id=%s', (new_password(password), user['id']))
            self.db.execute('DELETE FROM mt_reset_codes WHERE user_id=%s', (user['id'],))

    def request_reset(self, email, deliver):
        email = email_address(email)
        if not email:
            raise UserError('Введите адрес электронной почты.')
        with self.db.transaction():
            user = self.one('SELECT id FROM mt_users WHERE email=%s AND active FOR UPDATE', (email,))
            if not user:
                return
            now = datetime.now(timezone.utc)
            prior = self.one('SELECT requested_at FROM mt_reset_codes WHERE user_id=%s', (user['id'],))
            if prior and now - prior['requested_at'] < timedelta(minutes=1):
                return
            code = f'{secrets.randbelow(100_000_000):08d}'
            self.db.execute('INSERT INTO mt_reset_codes (user_id,code_hash,expires_at,attempts,requested_at) '
                            'VALUES (%s,%s,%s,0,%s) ON CONFLICT (user_id) DO UPDATE SET '
                            'code_hash=EXCLUDED.code_hash,expires_at=EXCLUDED.expires_at,attempts=0,requested_at=EXCLUDED.requested_at',
                            (user['id'], hash_password(code), now + timedelta(minutes=10), now))
            deliver(email, code)

    def reset_password(self, email, code, password):
        saved = new_password(password)
        accepted = False
        with self.db.transaction():
            record = self.one('SELECT r.* FROM mt_reset_codes r JOIN mt_users u ON u.id=r.user_id '
                              'WHERE u.email=%s AND u.active FOR UPDATE OF r', (email_address(email),))
            if record and record['attempts'] < 5 and record['expires_at'] > datetime.now(timezone.utc):
                accepted = bool(re.fullmatch(r'\d{8}', code)) and check_password(code, record['code_hash'])
                if accepted:
                    self.db.execute('UPDATE mt_users SET password_hash=%s WHERE id=%s', (saved, record['user_id']))
                    self.db.execute('DELETE FROM mt_reset_codes WHERE user_id=%s', (record['user_id'],))
                else:
                    self.db.execute('UPDATE mt_reset_codes SET attempts=attempts+1 WHERE user_id=%s', (record['user_id'],))
        if not accepted:
            raise UserError('Код неверен или истёк. Запросите новый код.')

    def categories(self, kind=None, active_only=True):
        self.profile()
        return self.rows('SELECT id,name,kind,active FROM mt_categories WHERE (%s::text IS NULL OR kind=%s) '
                         'AND (NOT %s OR active) ORDER BY name', (kind, kind, active_only))

    def accounts(self):
        user = self.profile()
        rows = self.rows('SELECT a.id,a.name,a.kind,a.currency,a.shared,a.opening_minor,'
                         'a.opening_minor + COALESCE((SELECT SUM(m.change_minor) FROM mt_account_moves m '
                         'WHERE m.account_id=a.id AND m.user_id=a.user_id),0) AS balance,'
                         "COALESCE((SELECT SUM(CASE WHEN o.kind='to_goal' THEN o.amount_minor ELSE -o.amount_minor END) "
                         "FROM mt_operations o WHERE o.account_id=a.id AND o.user_id=a.user_id "
                         "AND o.kind IN ('to_goal','from_goal')),0) AS in_goals "
                         'FROM mt_accounts a WHERE a.user_id=%s ORDER BY a.id', (user['id'],))
        for row in rows:
            row['balance'], row['in_goals'] = int(row['balance']), int(row['in_goals'])
        return rows

    def save_account(self, name, kind, opening, account_id=None, currency='KZT', shared=False):
        """opening — начальный остаток в валюте счёта. Валюту можно сменить, пока по счёту нет записей."""
        name = clean(name, 'Название счёта')
        if kind not in ACCOUNT_KINDS or not 0 <= opening <= MAX_MINOR or currency not in CURRENCIES or shared not in (True, False):
            raise UserError('Проверьте тип счёта, валюту и начальный остаток.')
        try:
            with self.db.transaction():
                user = self.profile()
                if account_id is None:
                    self.db.execute('INSERT INTO mt_accounts (name,name_key,kind,opening_minor,currency,shared,user_id) '
                                    'VALUES (%s,%s,%s,%s,%s,%s,%s)', (name, name.casefold(), kind, opening, currency, shared, user['id']))
                    return
                old = self.one('SELECT currency FROM mt_accounts WHERE user_id=%s AND id=%s FOR UPDATE', (user['id'], account_id))
                if not old:
                    raise UserError('Счёт не найден.')
                if old['currency'] != currency and self._account_used(user['id'], account_id):
                    raise UserError('Валюту можно сменить только у счёта без записей.')
                self.db.execute('UPDATE mt_accounts SET name=%s,name_key=%s,kind=%s,opening_minor=%s,currency=%s,shared=%s '
                                'WHERE user_id=%s AND id=%s', (name, name.casefold(), kind, opening, currency, shared, user['id'], account_id))
        except errors.UniqueViolation as error:
            raise UserError('Счёт с таким названием уже есть.') from error

    def account_usage(self, account_id):
        """Сколько записей удалится вместе со счётом: доходы и расходы, переводы в цели, переводы между счетами, платежи."""
        user = self.profile()
        row = self.one("SELECT (SELECT count(*) FROM mt_operations WHERE user_id=%s AND account_id=a.id AND goal_id IS NULL) AS operations,"
                       "(SELECT count(*) FROM mt_operations WHERE user_id=%s AND account_id=a.id AND goal_id IS NOT NULL) AS goal_moves,"
                       '(SELECT count(*) FROM mt_transfers WHERE user_id=%s AND a.id IN (source_id,destination_id)) AS transfers,'
                       '(SELECT count(*) FROM mt_recurring WHERE user_id=%s AND account_id=a.id) AS recurring '
                       'FROM mt_accounts a WHERE a.id=%s AND a.user_id=%s', (user['id'],) * 4 + (account_id, user['id']))
        if not row:
            raise UserError('Счёт не найден.')
        return {key: int(value) for key, value in row.items()}

    def delete_account(self, account_id):
        """Удаляет счёт вместе с его операциями, переводами и регулярными платежами одной транзакцией.

        Отказ, если это последний счёт, или если после удаления цель или другой счёт уйдут в минус
        (из цели снимали деньги, отложенные с этого счёта; с этого счёта переводили деньги, которые уже потрачены)."""
        with self.db.transaction():
            user = self.profile()
            mine = self.rows('SELECT id,name FROM mt_accounts WHERE user_id=%s ORDER BY id FOR UPDATE', (user['id'],))
            if account_id not in {row['id'] for row in mine}:
                raise UserError('Счёт не найден.')
            if len(mine) == 1:
                raise UserError('Нельзя удалить единственный счёт: операции некуда будет записывать. Сначала добавьте другой.')
            usage = self.account_usage(account_id)
            goals = [row['goal_id'] for row in self.rows(
                'SELECT DISTINCT goal_id FROM mt_operations WHERE user_id=%s AND account_id=%s AND goal_id IS NOT NULL',
                (user['id'], account_id))]
            receivers = [row['destination_id'] for row in self.rows(
                'SELECT DISTINCT destination_id FROM mt_transfers WHERE user_id=%s AND source_id=%s',
                (user['id'], account_id))]
            self.db.execute('DELETE FROM mt_recurring WHERE user_id=%s AND account_id=%s', (user['id'], account_id))
            self.db.execute('DELETE FROM mt_transfers WHERE user_id=%s AND %s IN (source_id,destination_id)',
                            (user['id'], account_id))
            self.db.execute('DELETE FROM mt_operations WHERE user_id=%s AND account_id=%s', (user['id'], account_id))
            self.db.execute('DELETE FROM mt_accounts WHERE user_id=%s AND id=%s', (user['id'], account_id))
            for goal in goals:
                if self._goal_saved(user['id'], goal) < 0:
                    name = self.one('SELECT name FROM mt_goals WHERE id=%s', (goal,))['name']
                    raise UserError(f'После удаления в цели «{name}» получится отрицательная сумма: из неё снимали деньги, '
                                    'отложенные с этого счёта. Сначала удалите или уменьшите эти снятия в разделе «Цели».')
            names = {row['id']: row['name'] for row in mine}
            for other in receivers:
                if self._account_balance(user['id'], other) < 0:
                    raise UserError(f'После удаления на счёте «{names[other]}» получится минус: на него переводили деньги с этого '
                                    'счёта, и они уже потрачены. Сначала перенесите эти расходы на другой счёт.')
            return usage

    def _account_used(self, user_id, account_id):
        return bool(self.one('SELECT (EXISTS (SELECT 1 FROM mt_operations WHERE user_id=%s AND account_id=%s) '
                             'OR EXISTS (SELECT 1 FROM mt_transfers WHERE user_id=%s AND %s IN (source_id,destination_id)) '
                             'OR EXISTS (SELECT 1 FROM mt_recurring WHERE user_id=%s AND account_id=%s)) AS used',
                             (user_id, account_id, user_id, account_id, user_id, account_id))['used'])

    def _currency(self, user_id, account_id):
        row = self.one('SELECT currency FROM mt_accounts WHERE id=%s AND user_id=%s', (account_id, user_id))
        if not row:
            raise UserError('Выберите свой счёт.')
        return row['currency']

    def _tenge_account(self, user_id, account_id):
        if self._currency(user_id, account_id) != 'KZT':
            raise UserError('Для этого выберите счёт в тенге: цели, регулярные платежи, импорт выписки и быстрый ввод ведутся в тенге.')

    def operations(self, month=None, kind=None, category_id=None, account_id=None, query=''):
        """Operations, goal moves and transfers between accounts. Transfers get negative ids."""
        user = self.profile()
        terms, values = ['o.user_id=%s'], [user['id']]
        if month:
            terms.append('o.happened_on >= %s AND o.happened_on < %s')
            values.extend(month_bounds(month))
        for column, value in [('kind', kind), ('category_id', category_id)]:
            if value is not None:
                terms.append(f'o.{column}=%s')
                values.append(value)
        if account_id is not None:
            terms.append('(o.account_id=%s OR o.destination_id=%s)')
            values.extend((account_id, account_id))
        if query.strip():
            terms.append("position(lower(%s) in lower(concat_ws(' ',o.memo,o.category,o.account,abs(o.id)::text))) > 0")
            values.append(query.strip())
        return self.rows('SELECT * FROM mt_activity o WHERE ' + ' AND '.join(terms) +
                         ' ORDER BY o.happened_on DESC,abs(o.id) DESC,o.id DESC', values)

    def save_transfer(self, source, destination, amount, day, memo, transfer_id=None, received=None):
        """amount — списано в валюте счёта списания. Между счетами в разных валютах (обмен) received — зачислено
        в валюте счёта зачисления; одна из двух валют должна быть тенге."""
        if source == destination or not 0 < amount <= MAX_MINOR or not isinstance(day, date):
            raise UserError('Выберите два разных счёта, проверьте сумму и дату.')
        memo = check_memo(memo)
        with self.db.transaction():
            user = self.profile()
            owned = {r['id']: r['currency'] for r in self.rows(
                'SELECT id,currency FROM mt_accounts WHERE user_id=%s AND id IN (%s,%s) FOR UPDATE', (user['id'], source, destination))}
            if len(owned) != 2:
                raise UserError('Выберите два своих счёта.')
            if owned[source] == owned[destination]:
                if received is not None:
                    raise UserError('Сумма зачисления указывается только при обмене валюты.')
            elif 'KZT' not in (owned[source], owned[destination]):
                raise UserError('Обменять одну валюту на другую можно только через счёт в тенге.')
            elif not isinstance(received, int) or not 0 < received <= MAX_MINOR:
                raise UserError('Укажите, сколько зачислено на счёт в другой валюте.')
            values = (source, destination, amount, received, day, memo, user['id'])
            previous = None
            if transfer_id is not None:
                # Изменение перевода может уменьшить зачисление на прежний счёт — как при удалении, минус там запрещён.
                previous = self.one('SELECT destination_id FROM mt_transfers WHERE user_id=%s AND id=%s FOR UPDATE',
                                    (user['id'], transfer_id))
                if not previous:
                    raise UserError('Перевод не найден.')
            if transfer_id is None:
                transfer_id = self.one('INSERT INTO mt_transfers (source_id,destination_id,amount_minor,received_minor,happened_on,memo,'
                                       'user_id) VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id', values)['id']
            elif not self.db.execute('UPDATE mt_transfers SET source_id=%s,destination_id=%s,amount_minor=%s,received_minor=%s,'
                                     'happened_on=%s,memo=%s WHERE user_id=%s AND id=%s', (*values, transfer_id)).rowcount:
                raise UserError('Перевод не найден.')
            if self._account_balance(user['id'], source) < 0:
                raise UserError('На счёте списания недостаточно свободных денег.')
            if previous and self._account_balance(user['id'], previous['destination_id']) < 0:
                raise UserError('После изменения на прежнем счёте зачисления получится минус. Сначала измените его расходы.')
            return transfer_id

    def delete_transfer(self, transfer_id):
        with self.db.transaction():
            user = self.profile()
            row = self.one('DELETE FROM mt_transfers WHERE id=%s AND user_id=%s RETURNING destination_id',
                           (transfer_id, user['id']))
            if not row:
                raise UserError('Перевод не найден.')
            if self._account_balance(user['id'], row['destination_id']) < 0:
                raise UserError('После удаления на счёте зачисления получится минус. Сначала измените его расходы.')

    def save_operation(self, kind, amount, day, category_id, account_id, memo, operation_id=None, foreign=None):
        """amount — сумма в тенге. По валютному счёту foreign — сумма в валюте счёта, amount — её стоимость в тенге."""
        if kind not in KINDS or not 0 < amount <= MAX_MINOR or not isinstance(day, date):
            raise UserError('Проверьте тип, сумму и дату операции.')
        memo = check_memo(memo)
        with self.db.transaction():
            user = self.profile()
            previous = None
            if operation_id is not None:
                previous = self.one('SELECT category_id,goal_id FROM mt_operations WHERE id=%s AND user_id=%s FOR UPDATE',
                                    (operation_id, user['id']))
                if not previous:
                    raise UserError('Операция не найдена.')
                if previous['goal_id'] is not None:
                    raise UserError('Перевод в цель изменяется в разделе «Цели».')
            category = self.one('SELECT id,active FROM mt_categories WHERE id=%s AND kind=%s FOR SHARE', (category_id, kind))
            if not category or (not category['active'] and (not previous or previous['category_id'] != category_id)):
                raise UserError('Выберите активную категорию выбранного типа.')
            foreign_account = self._currency(user['id'], account_id) != 'KZT'
            if foreign_account != (foreign is not None) or foreign is not None and not (
                    isinstance(foreign, int) and 0 < foreign <= MAX_MINOR):
                raise UserError('Для валютного счёта укажите сумму в его валюте.' if foreign_account
                                else 'Сумма в валюте указывается только для валютного счёта.')
            values = (kind, amount, foreign, day, category_id, account_id, memo, user['id'])
            if operation_id is None:
                return self.one('INSERT INTO mt_operations (kind,amount_minor,foreign_minor,happened_on,category_id,account_id,memo,'
                                'user_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id', values)['id']
            self.db.execute('UPDATE mt_operations SET kind=%s,amount_minor=%s,foreign_minor=%s,happened_on=%s,category_id=%s,'
                            'account_id=%s,memo=%s WHERE user_id=%s AND id=%s', (*values, operation_id))
            return operation_id

    def delete_operation(self, operation_id):
        with self.db.transaction():
            user = self.profile()
            record = self.one('DELETE FROM mt_operations WHERE user_id=%s AND id=%s RETURNING goal_id',
                              (user['id'], operation_id))
            if not record:
                raise UserError('Операция не найдена.')
            if record['goal_id'] is not None and self._goal_saved(user['id'], record['goal_id']) < 0:
                raise UserError('После удаления в цели получится отрицательная сумма. Сначала удалите снятие из этой цели.')

    # --- Импорт выписки --------------------------------------------------------------------------

    def import_rules(self):
        user = self.profile()
        return self.rows('SELECT pattern,kind,category_id FROM mt_import_rules WHERE user_id=%s', (user['id'],))

    def import_statement(self, rows, rules=(), new_accounts=None, inbox=()):
        """Загрузка строк выписки одной транзакцией: всё или ничего.

        rows: доходы и расходы {'kind', 'amount', 'day', 'memo', 'account', 'category_id'} и переводы
        {'kind': 'transfer', 'amount', 'day', 'memo', 'source', 'destination'}. Счёт — id или ключ из
        new_accounts ({ключ: {'name', 'kind', 'opening'}}), такие счета создаются в той же транзакции.
        rules: [{'pattern', 'kind', 'category_id'}] — запомненные категории для следующих выписок.
        inbox: номера черновиков из «Входящих», которые удаляются в той же транзакции."""
        if not 0 < len(rows) <= 3000 or len(rules) > 3000 or len(new_accounts or {}) > 3:
            raise UserError('В выписке должно быть от 1 до 3000 строк.')
        inbox = self._inbox_ids(inbox, allow_empty=True)
        with self.db.transaction():
            user = self.profile()
            created = {}
            for key, spec in (new_accounts or {}).items():
                name = clean(spec['name'], 'Название счёта')
                if spec['kind'] not in ACCOUNT_KINDS or not 0 <= spec['opening'] <= MAX_MINOR:
                    raise UserError('Проверьте новый счёт для выписки.')
                if self.one('SELECT 1 FROM mt_accounts WHERE user_id=%s AND name_key=%s', (user['id'], name.casefold())):
                    raise UserError(f'Счёт «{name}» уже есть. Выберите его в списке счетов.')
                created[key] = self.one('INSERT INTO mt_accounts (name,name_key,kind,opening_minor,user_id) '
                                        'VALUES (%s,%s,%s,%s,%s) RETURNING id',
                                        (name, name.casefold(), spec['kind'], spec['opening'], user['id']))['id']
            owned = {r['id']: r['currency'] for r in self.rows('SELECT id,currency FROM mt_accounts WHERE user_id=%s', (user['id'],))}
            active = {(r['id'], r['kind']) for r in self.rows('SELECT id,kind FROM mt_categories WHERE active')}

            def account(value):
                found = created.get(value) if isinstance(value, str) else value
                if found not in owned:
                    raise UserError('Выберите свои счета для выписки.')
                if owned[found] != 'KZT':
                    raise UserError('Для этого выберите счёт в тенге: цели, регулярные платежи, импорт выписки и быстрый ввод ведутся в тенге.')
                return found

            operations, transfers = [], []
            for row in rows:
                if not 0 < row['amount'] <= MAX_MINOR or not isinstance(row['day'], date):
                    raise UserError('Проверьте суммы и даты в выписке.')
                memo = check_memo(row['memo'])
                if row['kind'] == 'transfer':
                    source, destination = account(row['source']), account(row['destination'])
                    if source == destination:
                        raise UserError('Счёт карты и счёт для банкомата или депозита должны быть разными.')
                    transfers.append((user['id'], source, destination, row['amount'], row['day'], memo))
                elif row['kind'] in KINDS and (row['category_id'], row['kind']) in active:
                    operations.append((user['id'], account(row['account']), row['category_id'], row['kind'],
                                       row['amount'], row['day'], memo))
                else:
                    raise UserError('У каждой строки дохода или расхода должна быть активная категория своего типа.')
            cursor = self.db.cursor()
            cursor.executemany('INSERT INTO mt_operations (user_id,account_id,category_id,kind,amount_minor,happened_on,memo) '
                               'VALUES (%s,%s,%s,%s,%s,%s,%s)', operations)
            cursor.executemany('INSERT INTO mt_transfers (user_id,source_id,destination_id,amount_minor,happened_on,memo) '
                               'VALUES (%s,%s,%s,%s,%s,%s)', transfers)
            for rule in rules:
                pattern = str(rule['pattern']).strip()[:200]
                if pattern and (rule['category_id'], rule['kind']) in active:
                    self.db.execute('INSERT INTO mt_import_rules (user_id,pattern,kind,category_id) VALUES (%s,%s,%s,%s) '
                                    'ON CONFLICT (user_id,pattern,kind) DO UPDATE SET category_id=excluded.category_id',
                                    (user['id'], pattern, rule['kind'], rule['category_id']))
            for source in {t[1] for t in transfers}:
                if self._account_balance(user['id'], source) < 0:
                    name = self.one('SELECT name FROM mt_accounts WHERE id=%s', (source,))['name']
                    raise UserError(f'После импорта на счёте «{name}» получится минус. '
                                    'Проверьте его начальный остаток или выберите другой счёт.')
            if inbox:
                self.db.execute('DELETE FROM mt_inbox WHERE user_id=%s AND id = ANY(%s)', (user['id'], inbox))
            return {'operations': len(operations), 'transfers': len(transfers), 'accounts': created}

    # --- Входящие: черновики с телефона -----------------------------------------------------------

    INBOX_LIMIT = 300
    INBOX_SOURCES = ('telegram', 'wifi')

    @staticmethod
    def _inbox_ids(ids, allow_empty=False):
        ids = sorted(set(ids))
        if len(ids) > 3000 or (not ids and not allow_empty) or not all(isinstance(i, int) and not isinstance(i, bool) and i > 0 for i in ids):
            raise UserError('Выберите записи из входящих.')
        return ids

    def inbox(self):
        user = self.profile()
        return self.rows('SELECT id,kind,amount_minor,happened_on,memo,source,created_at FROM mt_inbox WHERE user_id=%s '
                         'ORDER BY happened_on,id', (user['id'],))

    def inbox_count(self):
        user = self.profile()
        return self.one('SELECT count(*) AS n FROM mt_inbox WHERE user_id=%s', (user['id'],))['n']

    def add_inbox(self, kind, amount, day, memo='', source='wifi', ref=None):
        """Черновик с телефона. Повтор с тем же ref (сообщение Telegram) не записывается второй раз."""
        if kind not in KINDS or source not in self.INBOX_SOURCES or not isinstance(day, date):
            raise UserError('Проверьте запись: тип, дату и источник.')
        if not isinstance(amount, int) or not 0 < amount <= MAX_MINOR:
            raise UserError('Сумма должна быть больше нуля.')
        memo = check_memo(memo)
        with self.db.transaction():
            user = self.profile()
            self.db.execute('SELECT pg_advisory_xact_lock(188210451, %s::int)', (user['id'],))
            count = self.one('SELECT count(*) AS n FROM mt_inbox WHERE user_id=%s', (user['id'],))['n']
            if count >= self.INBOX_LIMIT:
                raise UserError(f'Во входящих уже {self.INBOX_LIMIT} записей. Разберите их на компьютере.')
            row = self.one('INSERT INTO mt_inbox (user_id,kind,amount_minor,happened_on,memo,source,ref) '
                           'VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (user_id,ref) DO NOTHING RETURNING id',
                           (user['id'], kind, amount, day, memo, source, ref))
            return {'id': row['id'] if row else None, 'count': count + (1 if row else 0)}

    def delete_inbox(self, ids):
        ids = self._inbox_ids(ids)
        user = self.profile()
        self.db.execute('DELETE FROM mt_inbox WHERE user_id=%s AND id = ANY(%s)', (user['id'], ids))

    def telegram(self):
        """Telegram-бот работает только с облачными аккаунтами: сообщения принимает облачная функция."""
        return {'available': False, 'bot': None, 'linked': False}

    def phone_app(self):
        """Уведомления Kaspi с Android тоже приходят только в облачный аккаунт."""
        return {'linked': False, 'device': None, 'linked_at': None, 'last_at': None}

    # --- Изменение сразу многих операций ------------------------------------------------------

    def update_operations(self, ids, category_id=None, account_id=None, day=None):
        """Одна транзакция: у выбранных доходов и расходов меняются категория, счёт и (или) дата."""
        ids = sorted(set(ids))
        if not 0 < len(ids) <= 1000 or not all(isinstance(i, int) and i > 0 for i in ids):
            raise UserError('Выберите от 1 до 1000 операций.')
        if category_id is None and account_id is None and day is None:
            raise UserError('Выберите, что изменить: категорию, счёт или дату.')
        if day is not None and not isinstance(day, date):
            raise UserError('Проверьте дату.')
        with self.db.transaction():
            user = self.profile()
            records = self.rows('SELECT id,kind,goal_id FROM mt_operations WHERE user_id=%s AND id = ANY(%s) FOR UPDATE',
                                (user['id'], ids))
            if len(records) != len(ids) or any(r['goal_id'] is not None for r in records):
                raise UserError('Изменить сразу можно только свои доходы и расходы. Обновите список.')
            if category_id is not None:
                category = self.one('SELECT kind,active FROM mt_categories WHERE id=%s', (category_id,))
                if not category or not category['active'] or {r['kind'] for r in records} != {category['kind']}:
                    raise UserError('Категорию можно сменить, только если все выбранные записи одного типа, '
                                    'а категория этого типа активна.')
            if account_id is not None:
                target = self._currency(user['id'], account_id)
                sources = {r['currency'] for r in self.rows('SELECT DISTINCT a.currency FROM mt_operations o JOIN mt_accounts a '
                                                            'ON a.id=o.account_id WHERE o.user_id=%s AND o.id = ANY(%s)', (user['id'], ids))}
                if sources != {target}:
                    raise UserError('Перенести записи можно только на счёт в той же валюте.')
            self.db.execute('UPDATE mt_operations SET category_id=COALESCE(%s,category_id),account_id=COALESCE(%s,account_id),'
                            'happened_on=COALESCE(%s,happened_on) WHERE user_id=%s AND id = ANY(%s)',
                            (category_id, account_id, day, user['id'], ids))
            return len(ids)

    # --- Резервная копия --------------------------------------------------------------------------

    def backup(self):
        """Все записи пользователя для резервной копии (moneytwin/backup.py). Счета и цели — по ключам (id),
        категории — по названию; в goals.saved — накопления до учёта в MoneyTwin."""
        uid = self.profile()['id']
        return {
            'accounts': self.rows('SELECT id AS key,name,kind,opening_minor AS opening,currency,shared FROM mt_accounts '
                                  'WHERE user_id=%s ORDER BY id', (uid,)),
            'goals': self.rows('SELECT id AS key,name,target_minor AS target,saved_minor AS saved,due_on AS due '
                               'FROM mt_goals WHERE user_id=%s ORDER BY id', (uid,)),
            'operations': self.rows('SELECT o.kind,o.amount_minor AS amount,o.foreign_minor AS foreign,o.happened_on AS day,c.name AS category,'
                                    'o.account_id AS account,o.goal_id AS goal,o.memo FROM mt_operations o '
                                    'LEFT JOIN mt_categories c ON c.id=o.category_id WHERE o.user_id=%s ORDER BY o.id', (uid,)),
            'transfers': self.rows('SELECT source_id AS source,destination_id AS destination,amount_minor AS amount,received_minor AS received,'
                                   'happened_on AS day,memo FROM mt_transfers WHERE user_id=%s ORDER BY id', (uid,)),
            'budgets': self.rows('SELECT c.name AS category,b.month,b.limit_minor AS amount FROM mt_budgets b '
                                 'JOIN mt_categories c ON c.id=b.category_id WHERE b.user_id=%s ORDER BY b.month,c.name', (uid,)),
            'recurring': self.rows('SELECT r.name,r.kind,r.amount_minor AS amount,c.name AS category,r.account_id AS account,'
                                   'r.cadence,r.next_on,r.anchor_day FROM mt_recurring r JOIN mt_categories c ON c.id=r.category_id '
                                   'WHERE r.user_id=%s ORDER BY r.id', (uid,)),
            'rules': self.rows('SELECT r.pattern,r.kind,c.name AS category FROM mt_import_rules r '
                               'JOIN mt_categories c ON c.id=r.category_id WHERE r.user_id=%s ORDER BY r.pattern,r.kind', (uid,)),
        }

    def restore_backup(self, data):
        """Заменяет все записи пользователя данными копии одной транзакцией: при любой ошибке ничего не меняется.
        Категории ищутся по названию и типу (в том числе архивные); отсутствующие заранее заменяет adapt_categories."""
        backup = parse_backup(data)
        with self.db.transaction():
            uid = self.profile()['id']
            known = {(r['name'].casefold(), r['kind']): r['id'] for r in self.rows('SELECT id,name,kind FROM mt_categories')}

            def category(name, kind):
                if (name.casefold(), kind) not in known:
                    raise UserError(f'Категории «{name}» нет в этой базе.')
                return known[(name.casefold(), kind)]

            for table in ('mt_recurring', 'mt_import_rules', 'mt_transfers', 'mt_operations', 'mt_goals', 'mt_budgets', 'mt_accounts'):
                self.db.execute(f'DELETE FROM {table} WHERE user_id=%s', (uid,))
            accounts = {key: self.one('INSERT INTO mt_accounts (name,name_key,kind,opening_minor,currency,shared,user_id) '
                                      'VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id',
                                      (a['name'], a['name'].casefold(), a['kind'], a['opening'], a['currency'], a['shared'], uid))['id']
                        for key, a in backup['accounts'].items()}
            goals = {key: self.one('INSERT INTO mt_goals (name,target_minor,saved_minor,due_on,user_id) VALUES (%s,%s,%s,%s,%s) '
                                   'RETURNING id', (g['name'], g['target'], g['saved'], g['due'], uid))['id']
                     for key, g in backup['goals'].items()}
            cursor = self.db.cursor()
            cursor.executemany('INSERT INTO mt_operations (user_id,kind,amount_minor,foreign_minor,happened_on,category_id,account_id,'
                               'goal_id,memo) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                               [(uid, o['kind'], o['amount'], o['foreign'], o['day'], category(o['category'], o['kind']) if o['category'] else None,
                                 accounts[o['account']], goals.get(o['goal']), o['memo']) for o in backup['operations']])
            cursor.executemany('INSERT INTO mt_transfers (user_id,source_id,destination_id,amount_minor,received_minor,happened_on,memo) '
                               'VALUES (%s,%s,%s,%s,%s,%s,%s)',
                               [(uid, accounts[t['source']], accounts[t['destination']], t['amount'], t['received'], t['day'], t['memo'])
                                for t in backup['transfers']])
            cursor.executemany('INSERT INTO mt_budgets (user_id,category_id,month,limit_minor) VALUES (%s,%s,%s,%s)',
                               [(uid, category(b['category'], 'expense'), b['month'], b['amount']) for b in backup['budgets']])
            cursor.executemany('INSERT INTO mt_recurring (user_id,name,kind,amount_minor,category_id,account_id,cadence,next_on,anchor_day) '
                               'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                               [(uid, r['name'], r['kind'], r['amount'], category(r['category'], r['kind']), accounts[r['account']],
                                 r['cadence'], r['next_on'], r['anchor_day']) for r in backup['recurring']])
            cursor.executemany('INSERT INTO mt_import_rules (user_id,pattern,kind,category_id) VALUES (%s,%s,%s,%s)',
                               [(uid, r['pattern'], r['kind'], category(r['category'], r['kind'])) for r in backup['rules']])
            return {name: len(items) for name, items in backup.items()}

    # --- Семейный бюджет ---------------------------------------------------------------------------
    # Участник видит только счета других участников, отмеченные «Видно семье», и операции по ним.
    # Чужие записи нельзя изменить: раздел «Семья» только читает их. Общие лимиты семьи может менять любой участник.

    FAMILY_LIMIT = 10

    def _family_of(self, user_id):
        return self.one('SELECT f.id,f.name,f.owner_id FROM mt_family_members m JOIN mt_families f ON f.id=m.family_id '
                        'WHERE m.user_id=%s', (user_id,))

    def _my_family(self, user_id, owner=False):
        family = self._family_of(user_id)
        if not family:
            raise UserError('Вы не состоите в семье.')
        if owner and family['owner_id'] != user_id:
            raise UserError('Это может сделать только создатель семьи.')
        return family

    def family(self):
        """Семья пользователя: участники, отправленные приглашения; без семьи — входящие приглашения."""
        user = self.profile()
        family = self._family_of(user['id'])
        if not family:
            return {'family': None, 'members': [], 'pending': [],
                    'invites': self.rows('SELECT f.id AS family_id,f.name,o.name AS owner FROM mt_family_invites i '
                                         'JOIN mt_families f ON f.id=i.family_id JOIN mt_users o ON o.id=f.owner_id '
                                         'WHERE i.user_id=%s ORDER BY i.created_at', (user['id'],))}
        members = self.rows('SELECT u.id,u.name,u.login,(u.id=%s) AS owner,(SELECT COUNT(*) FROM mt_accounts a '
                            'WHERE a.user_id=u.id AND a.shared) AS shared_accounts FROM mt_family_members m '
                            'JOIN mt_users u ON u.id=m.user_id WHERE m.family_id=%s ORDER BY (u.id=%s) DESC,m.joined_at,u.id',
                            (family['owner_id'], family['id'], family['owner_id']))
        for row in members:
            row['shared_accounts'] = int(row['shared_accounts'])
        pending = self.rows('SELECT u.id,u.name,u.login FROM mt_family_invites i JOIN mt_users u ON u.id=i.user_id '
                            'WHERE i.family_id=%s ORDER BY i.created_at', (family['id'],))
        return {'family': {'id': family['id'], 'name': family['name'], 'owner': family['owner_id'] == user['id']},
                'members': members, 'pending': pending, 'invites': []}

    def create_family(self, name):
        name = clean(name, 'Название семьи')
        with self.db.transaction():
            user = self.profile()
            self.db.execute('SELECT pg_advisory_xact_lock(188210450, %s::int)', (user['id'] % 2**31,))
            if self._family_of(user['id']):
                raise UserError('Вы уже состоите в семье.')
            family = self.one('INSERT INTO mt_families (name,owner_id) VALUES (%s,%s) RETURNING id', (name, user['id']))['id']
            self.db.execute('INSERT INTO mt_family_members (family_id,user_id) VALUES (%s,%s)', (family, user['id']))
            self.db.execute('DELETE FROM mt_family_invites WHERE user_id=%s', (user['id'],))
            return family

    def invite_family_member(self, login):
        login = str(login).strip().lower()
        with self.db.transaction():
            user = self.profile()
            family = self._my_family(user['id'], owner=True)
            target = self.one('SELECT id FROM mt_users WHERE login=%s AND active', (login,))
            if not target or target['id'] == user['id']:
                raise UserError('Пользователь с таким логином не найден.')
            if self._family_of(target['id']):
                raise UserError('Этот пользователь уже состоит в семье.')
            count = self.one('SELECT (SELECT COUNT(*) FROM mt_family_members WHERE family_id=%s) + '
                             '(SELECT COUNT(*) FROM mt_family_invites WHERE family_id=%s) AS n', (family['id'], family['id']))['n']
            if count >= self.FAMILY_LIMIT:
                raise UserError(f'В семье может быть до {self.FAMILY_LIMIT} человек вместе с приглашёнными.')
            if not self.db.execute('INSERT INTO mt_family_invites (family_id,user_id,invited_by) VALUES (%s,%s,%s) '
                                   'ON CONFLICT DO NOTHING', (family['id'], target['id'], user['id'])).rowcount:
                raise UserError('Приглашение этому пользователю уже отправлено.')

    def answer_family_invite(self, family_id, accept):
        with self.db.transaction():
            user = self.profile()
            if not self.one('SELECT 1 FROM mt_family_invites WHERE family_id=%s AND user_id=%s FOR UPDATE', (family_id, user['id'])):
                raise UserError('Приглашение не найдено или отозвано.')
            if not accept:
                self.db.execute('DELETE FROM mt_family_invites WHERE family_id=%s AND user_id=%s', (family_id, user['id']))
                return
            self.db.execute('SELECT id FROM mt_families WHERE id=%s FOR UPDATE', (family_id,))
            if self._family_of(user['id']):
                raise UserError('Вы уже состоите в семье. Сначала выйдите из неё.')
            if self.one('SELECT COUNT(*) AS n FROM mt_family_members WHERE family_id=%s', (family_id,))['n'] >= self.FAMILY_LIMIT:
                raise UserError('В этой семье уже нет мест.')
            self.db.execute('INSERT INTO mt_family_members (family_id,user_id) VALUES (%s,%s)', (family_id, user['id']))
            self.db.execute('DELETE FROM mt_family_invites WHERE user_id=%s', (user['id'],))

    def cancel_family_invite(self, user_id):
        with self.db.transaction():
            family = self._my_family(self.profile()['id'], owner=True)
            if not self.db.execute('DELETE FROM mt_family_invites WHERE family_id=%s AND user_id=%s', (family['id'], user_id)).rowcount:
                raise UserError('Приглашение не найдено.')

    def remove_family_member(self, user_id):
        with self.db.transaction():
            user = self.profile()
            family = self._my_family(user['id'], owner=True)
            if user_id == user['id']:
                raise UserError('Чтобы выйти самому, нажмите «Выйти из семьи».')
            if not self.db.execute('DELETE FROM mt_family_members WHERE family_id=%s AND user_id=%s', (family['id'], user_id)).rowcount:
                raise UserError('Участник не найден.')

    def leave_family(self):
        """Участник выходит из семьи. Если выходит создатель, семья распускается: общие лимиты и приглашения удаляются."""
        with self.db.transaction():
            user = self.profile()
            family = self._my_family(user['id'])
            if family['owner_id'] == user['id']:
                self.db.execute('DELETE FROM mt_families WHERE id=%s', (family['id'],))
            else:
                self.db.execute('DELETE FROM mt_family_members WHERE family_id=%s AND user_id=%s', (family['id'], user['id']))

    def family_overview(self, month):
        """Общий месяц семьи по счетам «Видно семье»: остатки, доходы и расходы участников, расходы по категориям,
        общие лимиты и операции. Суммы операций — в тенге, остатки счетов — в их валюте."""
        user = self.profile()
        family = self._family_of(user['id'])
        if not family:
            return None
        start, end = month_bounds(month)
        shared = ('SELECT a.id FROM mt_accounts a JOIN mt_family_members m ON m.user_id=a.user_id '
                  'WHERE m.family_id=%s AND a.shared')
        accounts = self.rows('SELECT a.id,a.name,a.currency,u.name AS member,a.opening_minor + COALESCE((SELECT SUM(x.change_minor) '
                             'FROM mt_account_moves x WHERE x.account_id=a.id AND x.user_id=a.user_id),0) AS balance '
                             'FROM mt_accounts a JOIN mt_family_members m ON m.user_id=a.user_id JOIN mt_users u ON u.id=a.user_id '
                             'WHERE m.family_id=%s AND a.shared ORDER BY (a.user_id=%s) DESC,m.joined_at,a.user_id,a.id',
                             (family['id'], family['owner_id']))
        members = self.rows("SELECT u.id,u.name,COALESCE(SUM(o.amount_minor) FILTER (WHERE o.kind='income'),0) AS income,"
                            "COALESCE(SUM(o.amount_minor) FILTER (WHERE o.kind='expense'),0) AS expense "
                            'FROM mt_family_members m JOIN mt_users u ON u.id=m.user_id LEFT JOIN mt_operations o ON o.user_id=u.id '
                            'AND o.account_id IN (' + shared + ') AND o.happened_on >= %s AND o.happened_on < %s '
                            'WHERE m.family_id=%s GROUP BY u.id,u.name,m.joined_at ORDER BY (u.id=%s) DESC,m.joined_at,u.id',
                            (family['id'], start, end, family['id'], family['owner_id']))
        categories = self.rows("SELECT c.id AS category_id,c.name AS category,SUM(o.amount_minor) AS total FROM mt_operations o "
                               'JOIN mt_categories c ON c.id=o.category_id WHERE o.kind=%s AND o.account_id IN (' + shared + ') '
                               'AND o.happened_on >= %s AND o.happened_on < %s GROUP BY c.id,c.name ORDER BY total DESC,c.name',
                               ('expense', family['id'], start, end))
        budgets = self.rows('SELECT b.category_id,c.name AS category,b.limit_minor,COALESCE((SELECT SUM(o.amount_minor) '
                            "FROM mt_operations o WHERE o.kind='expense' AND o.category_id=b.category_id AND o.account_id IN (" + shared +
                            ') AND o.happened_on >= %s AND o.happened_on < %s),0) AS spent FROM mt_family_budgets b '
                            'JOIN mt_categories c ON c.id=b.category_id WHERE b.family_id=%s AND b.month=%s ORDER BY c.name',
                            (family['id'], start, end, family['id'], start))
        operations = self.rows('SELECT o.id,o.kind,o.amount_minor,o.foreign_minor,o.happened_on,o.memo,c.name AS category,'
                               'a.name AS account,a.currency,u.name AS member FROM mt_operations o '
                               'JOIN mt_categories c ON c.id=o.category_id JOIN mt_accounts a ON a.id=o.account_id '
                               'JOIN mt_users u ON u.id=o.user_id WHERE o.account_id IN (' + shared + ') '
                               'AND o.happened_on >= %s AND o.happened_on < %s ORDER BY o.happened_on DESC,o.id DESC LIMIT 300',
                               (family['id'], start, end))
        for row in accounts:
            row['balance'] = int(row['balance'])
        for rows, fields in ((members, ('income', 'expense')), (categories, ('total',)), (budgets, ('spent',))):
            for row in rows:
                for field in fields:
                    row[field] = int(row[field])
        return {'accounts': accounts, 'members': members, 'categories': categories, 'budgets': budgets, 'operations': operations}

    def save_family_budget(self, category_id, month, limit):
        if not 0 < limit <= MAX_MINOR:
            raise UserError('Введите положительный лимит.')
        with self.db.transaction():
            family = self._my_family(self.profile()['id'])
            if not self.one("SELECT 1 FROM mt_categories WHERE id=%s AND kind='expense' AND active", (category_id,)):
                raise UserError('Выберите активную категорию расходов.')
            self.db.execute('INSERT INTO mt_family_budgets (family_id,category_id,month,limit_minor) VALUES (%s,%s,%s,%s) '
                            'ON CONFLICT (family_id,category_id,month) DO UPDATE SET limit_minor=EXCLUDED.limit_minor',
                            (family['id'], category_id, month.replace(day=1), limit))

    def delete_family_budget(self, category_id, month):
        family = self._my_family(self.profile()['id'])
        self.db.execute('DELETE FROM mt_family_budgets WHERE family_id=%s AND category_id=%s AND month=%s',
                        (family['id'], category_id, month.replace(day=1)))

    # --- Регулярные платежи ---------------------------------------------------------------------

    def recurring(self):
        user = self.profile()
        return self.rows('SELECT r.id,r.name,r.kind,r.amount_minor,r.category_id,c.name AS category,r.account_id,'
                         'a.name AS account,r.cadence,r.next_on,r.anchor_day FROM mt_recurring r '
                         'JOIN mt_categories c ON c.id=r.category_id JOIN mt_accounts a ON a.id=r.account_id AND a.user_id=r.user_id '
                         'WHERE r.user_id=%s ORDER BY r.next_on,r.id', (user['id'],))

    def save_recurring(self, name, kind, amount, category_id, account_id, cadence, next_on, recurring_id=None):
        name = clean(name, 'Название платежа')
        if kind not in KINDS or cadence not in CADENCES or not 0 < amount <= MAX_MINOR or not isinstance(next_on, date):
            raise UserError('Проверьте тип, сумму, периодичность и дату платежа.')
        with self.db.transaction():
            user = self.profile()
            previous = None
            if recurring_id is not None:
                previous = self.one('SELECT category_id FROM mt_recurring WHERE id=%s AND user_id=%s FOR UPDATE',
                                    (recurring_id, user['id']))
                if not previous:
                    raise UserError('Платёж не найден.')
            category = self.one('SELECT active FROM mt_categories WHERE id=%s AND kind=%s FOR SHARE', (category_id, kind))
            if not category or (not category['active'] and (not previous or previous['category_id'] != category_id)):
                raise UserError('Выберите активную категорию выбранного типа.')
            self._tenge_account(user['id'], account_id)
            values = (name, kind, amount, category_id, account_id, cadence, next_on, next_on.day, user['id'])
            if recurring_id is None:
                return self.one('INSERT INTO mt_recurring (name,kind,amount_minor,category_id,account_id,cadence,next_on,anchor_day,user_id) '
                                'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id', values)['id']
            self.db.execute('UPDATE mt_recurring SET name=%s,kind=%s,amount_minor=%s,category_id=%s,account_id=%s,cadence=%s,'
                            'next_on=%s,anchor_day=%s WHERE user_id=%s AND id=%s', (*values, recurring_id))
            return recurring_id

    def delete_recurring(self, recurring_id):
        if not self.db.execute('DELETE FROM mt_recurring WHERE user_id=%s AND id=%s', (self.profile()['id'], recurring_id)).rowcount:
            raise UserError('Платёж не найден.')

    def _recurring_due(self, user_id, recurring_id, due):
        item = self.one('SELECT r.*,c.active FROM mt_recurring r JOIN mt_categories c ON c.id=r.category_id '
                        'WHERE r.id=%s AND r.user_id=%s FOR UPDATE OF r', (recurring_id, user_id))
        if not item:
            raise UserError('Платёж не найден.')
        if item['next_on'] != due:
            raise UserError('Этот срок уже отмечен. Обновите экран «Платежи».')
        return item

    def pay_recurring(self, recurring_id, due, amount, day, account_id):
        """Записывает платёж в операции и переносит срок на следующий период. Всё в одной транзакции."""
        if not 0 < amount <= MAX_MINOR or not isinstance(day, date) or not isinstance(due, date):
            raise UserError('Проверьте сумму и дату платежа.')
        with self.db.transaction():
            user = self.profile()
            item = self._recurring_due(user['id'], recurring_id, due)
            if not item['active']:
                raise UserError('Категория платежа в архиве. Выберите другую категорию в настройках платежа.')
            self._tenge_account(user['id'], account_id)
            operation = self.one('INSERT INTO mt_operations (kind,amount_minor,happened_on,category_id,account_id,memo,user_id) '
                                 'VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id',
                                 (item['kind'], amount, day, item['category_id'], account_id, item['name'], user['id']))['id']
            self.db.execute('UPDATE mt_recurring SET next_on=%s WHERE id=%s',
                            (next_due(due, item['cadence'], item['anchor_day']), recurring_id))
            return operation

    def skip_recurring(self, recurring_id, due):
        if not isinstance(due, date):
            raise UserError('Проверьте дату платежа.')
        with self.db.transaction():
            user = self.profile()
            item = self._recurring_due(user['id'], recurring_id, due)
            self.db.execute('UPDATE mt_recurring SET next_on=%s WHERE id=%s',
                            (next_due(due, item['cadence'], item['anchor_day']), recurring_id))

    def monthly_totals(self, month, count=3):
        """Доходы и расходы по месяцам за count завершённых месяцев перед month."""
        if not 1 <= count <= 24:
            raise UserError('Можно взять от 1 до 24 месяцев.')
        user = self.profile()
        end = month.replace(day=1)
        index = end.year * 12 + end.month - 1 - count
        start = date(index // 12, index % 12 + 1, 1)
        rows = self.rows("SELECT date_trunc('month',happened_on)::date AS month,"
                         "COALESCE(SUM(amount_minor) FILTER (WHERE kind='income'),0) AS income,"
                         "COALESCE(SUM(amount_minor) FILTER (WHERE kind='expense'),0) AS expense "
                         'FROM mt_operations WHERE user_id=%s AND happened_on >= %s AND happened_on < %s '
                         'GROUP BY 1 ORDER BY 1', (user['id'], start, end))
        return [{'month': r['month'], 'income': int(r['income']), 'expense': int(r['expense'])} for r in rows]

    def category_months(self, month, count=6):
        """Суммы доходов и расходов по категориям за count месяцев, последний из них — month."""
        if not 1 <= count <= 24:
            raise UserError('Можно взять от 1 до 24 месяцев.')
        user = self.profile()
        start, end = month_bounds(month)
        index = start.year * 12 + start.month - count
        start = date(index // 12, index % 12 + 1, 1)
        rows = self.rows("SELECT date_trunc('month',o.happened_on)::date AS month,o.kind,o.category_id,c.name AS category,"
                         'SUM(o.amount_minor) AS total FROM mt_operations o JOIN mt_categories c ON c.id=o.category_id '
                         "WHERE o.user_id=%s AND o.kind IN ('income','expense') AND o.happened_on >= %s AND o.happened_on < %s "
                         'GROUP BY 1,2,3,4 ORDER BY 1,4', (user['id'], start, end))
        for row in rows:
            row['total'] = int(row['total'])
        return rows

    def summary(self, month):
        user = self.profile()
        start, end = month_bounds(month)
        totals = self.one("SELECT COALESCE(SUM(amount_minor) FILTER (WHERE kind='income' AND happened_on >= %s AND happened_on < %s),0) AS income,"
                          "COALESCE(SUM(amount_minor) FILTER (WHERE kind='expense' AND happened_on >= %s AND happened_on < %s),0) AS expense,"
                          'COALESCE(SUM(' + SIGNED.replace('o.', '') + '),0) AS net,'
                          "COALESCE(SUM(CASE WHEN kind='to_goal' THEN amount_minor WHEN kind='from_goal' THEN -amount_minor ELSE 0 END),0) AS in_goals "
                          'FROM mt_operations WHERE user_id=%s', (start, end, start, end, user['id']))
        totals = {key: int(value) for key, value in totals.items()}
        balances = {r['currency']: int(r['balance']) for r in self.rows(
            'SELECT a.currency,SUM(a.opening_minor + COALESCE((SELECT SUM(m.change_minor) FROM mt_account_moves m '
            'WHERE m.account_id=a.id AND m.user_id=a.user_id),0)) AS balance FROM mt_accounts a WHERE a.user_id=%s '
            'GROUP BY a.currency', (user['id'],))}
        samples = {r['currency']: r for r in self.rows(
            'SELECT DISTINCT ON (a.currency) a.currency,o.amount_minor AS tenge,o.foreign_minor AS units FROM mt_operations o '
            'JOIN mt_accounts a ON a.id=o.account_id WHERE o.user_id=%s AND o.foreign_minor IS NOT NULL '
            'ORDER BY a.currency,o.happened_on DESC,o.id DESC', (user['id'],))}
        totals['free'] = balances.pop('KZT', 0)
        totals['foreign'] = [{'currency': code, 'balance': value, 'tenge': int(samples[code]['tenge']) if code in samples else None,
                              'units': int(samples[code]['units']) if code in samples else None}
                             for code, value in sorted(balances.items())]
        return value_summary(totals, self.rates()[1])

    def goals(self):
        """Цели с накоплениями и тем, сколько отложено с каждого счёта (sources)."""
        user = self.profile()
        rows = self.rows('SELECT g.id,g.name,g.target_minor,g.due_on,g.saved_minor AS initial_minor,'
                         "COALESCE(SUM(CASE WHEN o.kind='to_goal' THEN o.amount_minor ELSE -o.amount_minor END),0) AS moved_minor "
                         'FROM mt_goals g LEFT JOIN mt_operations o ON o.goal_id=g.id AND o.user_id=g.user_id '
                         'WHERE g.user_id=%s GROUP BY g.id ORDER BY g.due_on,g.id', (user['id'],))
        sources = {}
        for row in self.rows("SELECT o.goal_id,a.name,SUM(CASE WHEN o.kind='to_goal' THEN o.amount_minor ELSE -o.amount_minor END) AS amount "
                             'FROM mt_operations o JOIN mt_accounts a ON a.id=o.account_id AND a.user_id=o.user_id '
                             'WHERE o.user_id=%s AND o.goal_id IS NOT NULL GROUP BY o.goal_id,a.id,a.name ORDER BY a.id',
                             (user['id'],)):
            if row['amount']:
                sources.setdefault(row['goal_id'], []).append({'name': row['name'], 'amount': int(row['amount'])})
        for row in rows:
            row['moved_minor'] = int(row['moved_minor'])
            row['saved_minor'] = row['initial_minor'] + row['moved_minor']
            row['sources'] = sources.get(row['id'], [])
        return rows

    def _goal_saved(self, user_id, goal_id):
        row = self.one("SELECT g.saved_minor + COALESCE((SELECT SUM(CASE WHEN kind='to_goal' THEN amount_minor ELSE -amount_minor END) "
                       'FROM mt_operations WHERE goal_id=g.id AND user_id=g.user_id),0) AS saved '
                       'FROM mt_goals g WHERE g.id=%s AND g.user_id=%s', (goal_id, user_id))
        if row is None:
            raise UserError('Цель не найдена.')
        return int(row['saved'])

    def _account_balance(self, user_id, account_id):
        row = self.one('SELECT a.opening_minor + COALESCE((SELECT SUM(m.change_minor) FROM mt_account_moves m '
                       'WHERE m.account_id=a.id AND m.user_id=a.user_id),0) AS balance '
                       'FROM mt_accounts a WHERE a.id=%s AND a.user_id=%s',
                       (account_id, user_id))
        if row is None:
            raise UserError('Выберите свой счёт.')
        return int(row['balance'])

    def save_goal(self, name, target, due, goal_id=None):
        user = self.profile()
        name = clean(name, 'Название цели')
        if not 0 < target <= MAX_MINOR or not isinstance(due, date):
            raise UserError('Проверьте целевую сумму и срок.')
        if goal_id is None:
            self.db.execute('INSERT INTO mt_goals (name,target_minor,saved_minor,due_on,user_id) VALUES (%s,%s,0,%s,%s)',
                            (name, target, due, user['id']))
        elif not self.db.execute('UPDATE mt_goals SET name=%s,target_minor=%s,due_on=%s WHERE user_id=%s AND id=%s',
                                 (name, target, due, user['id'], goal_id)).rowcount:
            raise UserError('Цель не найдена.')

    def save_goal_move(self, goal_id, kind, amount, day, account_id, memo, operation_id=None):
        """Отложить деньги со счёта в цель (to_goal) или вернуть их из цели на счёт (from_goal)."""
        if kind not in GOAL_KINDS or not 0 < amount <= MAX_MINOR or not isinstance(day, date):
            raise UserError('Проверьте направление, сумму и дату.')
        memo = check_memo(memo)
        with self.db.transaction():
            user = self.profile()
            if not self.one('SELECT id FROM mt_goals WHERE id=%s AND user_id=%s FOR UPDATE', (goal_id, user['id'])):
                raise UserError('Цель не найдена.')
            if not self.one('SELECT id FROM mt_accounts WHERE id=%s AND user_id=%s FOR UPDATE', (account_id, user['id'])):
                raise UserError('Выберите свой счёт.')
            self._tenge_account(user['id'], account_id)
            values = (kind, amount, day, goal_id, account_id, memo, user['id'])
            if operation_id is None:
                operation_id = self.one('INSERT INTO mt_operations (kind,amount_minor,happened_on,goal_id,account_id,memo,user_id) '
                                        'VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id', values)['id']
                previous = None
            else:
                previous = self.one('SELECT goal_id FROM mt_operations WHERE id=%s AND user_id=%s AND goal_id IS NOT NULL FOR UPDATE',
                                    (operation_id, user['id']))
                if not previous:
                    raise UserError('Перевод не найден.')
                self.db.execute('UPDATE mt_operations SET kind=%s,amount_minor=%s,happened_on=%s,goal_id=%s,account_id=%s,memo=%s '
                                'WHERE user_id=%s AND id=%s', (*values, operation_id))
            for touched in {goal_id, previous and previous['goal_id']} - {None}:
                if self._goal_saved(user['id'], touched) < 0:
                    raise UserError('В цели недостаточно денег для снятия.')
            if kind == 'to_goal' and self._account_balance(user['id'], account_id) < 0:
                raise UserError('На выбранном счёте недостаточно свободных денег.')
            return operation_id

    def delete_goal(self, goal_id):
        """Удаляет цель; её переводы удаляются каскадом, и деньги возвращаются на счета."""
        self.db.execute('DELETE FROM mt_goals WHERE user_id=%s AND id=%s', (self.profile()['id'], goal_id))

    def rates(self):
        row = self.one('SELECT MAX(rate_date) AS day FROM mt_rates')
        if not row['day']:
            return None, {}
        values = self.rows('SELECT code,rate FROM mt_rates WHERE rate_date=%s', (row['day'],))
        return row['day'], {r['code']: r['rate'] for r in values}

    def save_rates(self, day, rates):
        with self.db.transaction():
            for code, rate in rates.items():
                self.db.execute('INSERT INTO mt_rates (rate_date,code,rate) VALUES (%s,%s,%s) '
                                'ON CONFLICT (rate_date,code) DO UPDATE SET rate=EXCLUDED.rate', (day, code, rate))

    def budgets(self, month):
        user = self.profile()
        start, end = month_bounds(month)
        return self.rows('SELECT b.category_id,c.name AS category,b.limit_minor,COALESCE(SUM(o.amount_minor),0) AS spent '
                         'FROM mt_budgets b JOIN mt_categories c ON c.id=b.category_id LEFT JOIN mt_operations o '
                         "ON o.user_id=b.user_id AND o.category_id=b.category_id AND o.kind='expense' "
                         'AND o.happened_on >= %s AND o.happened_on < %s WHERE b.user_id=%s AND b.month=%s '
                         'GROUP BY b.category_id,c.name,b.limit_minor ORDER BY c.name', (start, end, user['id'], start))

    def save_budget(self, category_id, month, limit):
        user = self.profile()
        if not 0 < limit <= MAX_MINOR:
            raise UserError('Введите положительный лимит.')
        with self.db.transaction():
            category = self.one("SELECT active FROM mt_categories WHERE id=%s AND kind='expense' FOR SHARE", (category_id,))
            start, _ = month_bounds(month)
            prior = self.one('SELECT 1 FROM mt_budgets WHERE user_id=%s AND category_id=%s AND month=%s', (user['id'], category_id, start))
            if not category or (not category['active'] and not prior):
                raise UserError('Выберите активную категорию расходов.')
            self.db.execute('INSERT INTO mt_budgets (user_id,category_id,month,limit_minor) VALUES (%s,%s,%s,%s) '
                            'ON CONFLICT (user_id,category_id,month) DO UPDATE SET limit_minor=EXCLUDED.limit_minor',
                            (user['id'], category_id, start, limit))

    def delete_budget(self, category_id, month):
        self.db.execute('DELETE FROM mt_budgets WHERE user_id=%s AND category_id=%s AND month=%s',
                        (self.profile()['id'], category_id, month.replace(day=1)))

    def _admin(self):
        user = self.profile()
        if user['role'] != 'admin':
            raise UserError('Эта операция доступна администратору.')
        return user

    def _log(self, actor, action, subject):
        self.db.execute('INSERT INTO mt_admin_log (actor_id,actor_name,action,subject) VALUES (%s,%s,%s,%s)',
                        (actor['id'], actor['name'], action, subject))

    def users(self):
        self._admin()
        return self.rows('SELECT id,name,login,email,role,active FROM mt_users ORDER BY id')

    def admin_create_user(self, name, login, password, email, role):
        with self.db.transaction():
            actor = self._admin()
            self._insert_user(name, login, password, email, role)
            self._log(actor, 'Создан пользователь', login_name(login))

    def admin_edit_user(self, user_id, name, email, role, active):
        if role not in ROLES:
            raise UserError('Укажите допустимую роль.')
        try:
            with self.db.transaction():
                self.db.execute('LOCK TABLE mt_users IN SHARE ROW EXCLUSIVE MODE')
                actor = self._admin()
                target = self.one('SELECT id,login,role,active FROM mt_users WHERE id=%s', (user_id,))
                if not target:
                    raise UserError('Пользователь не найден.')
                if actor['id'] == user_id and (not active or role != 'admin'):
                    raise UserError('Нельзя заблокировать себя или снять свою роль администратора.')
                if target['role'] == 'admin' and target['active'] and (role != 'admin' or not active):
                    if self.one("SELECT COUNT(*) AS n FROM mt_users WHERE role='admin' AND active")['n'] <= 1:
                        raise UserError('Должен остаться хотя бы один активный администратор.')
                self.db.execute('UPDATE mt_users SET name=%s,email=%s,role=%s,active=%s WHERE id=%s',
                                (clean(name, 'Имя'), email_address(email), role, active, user_id))
                action = 'Разблокирован аккаунт' if active else 'Заблокирован аккаунт'
                if active == target['active']:
                    action = 'Изменена роль' if role != target['role'] else 'Изменён пользователь'
                self._log(actor, action, target['login'])
        except errors.UniqueViolation as error:
            raise UserError('Эта электронная почта уже занята.') from error

    def admin_save_category(self, name, kind, category_id=None, active=True):
        name = clean(name, 'Название категории')
        if kind not in KINDS:
            raise UserError('Выберите тип категории.')
        try:
            with self.db.transaction():
                actor = self._admin()
                if category_id is None:
                    self.db.execute('INSERT INTO mt_categories (name,name_key,kind) VALUES (%s,%s,%s)', (name, name.casefold(), kind))
                    action = 'Создана категория'
                else:
                    old = self.one('SELECT * FROM mt_categories WHERE id=%s FOR UPDATE', (category_id,))
                    if not old:
                        raise UserError('Категория не найдена.')
                    if kind != old['kind'] and self.one('SELECT 1 FROM mt_budgets WHERE category_id=%s LIMIT 1', (category_id,)):
                        raise UserError('У категории с лимитом нельзя изменить тип.')
                    self.db.execute('UPDATE mt_categories SET name=%s,name_key=%s,kind=%s,active=%s WHERE id=%s',
                                    (name, name.casefold(), kind, active, category_id))
                    action = 'Восстановлена категория' if active else 'Архивирована категория'
                    if active == old['active']:
                        action = 'Изменена категория'
                self._log(actor, action, name)
        except errors.UniqueViolation as error:
            raise UserError('Категория с таким названием уже существует.') from error
        except errors.ForeignKeyViolation as error:
            raise UserError('У категории с операциями нельзя изменить тип.') from error

    def admin_log(self):
        self._admin()
        return self.rows('SELECT * FROM mt_admin_log ORDER BY id DESC')
