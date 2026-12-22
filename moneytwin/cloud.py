"""Облачный режим: тот же набор методов, что у Store, но данные хранит функция Supabase из папки server."""
import base64
import http.client
import inspect
import json
import os
import sys
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from .finance import UserError, value_summary


CONFIG_NAME = 'cloud.txt'
DATE_FIELDS = {'happened_on', 'due_on', 'month', 'next_on'}
NUMBER_FIELDS = {'id', 'user_id', 'category_id', 'account_id', 'destination_id', 'goal_id', 'opening_minor',
                 'amount_minor', 'target_minor', 'saved_minor', 'initial_minor', 'moved_minor', 'limit_minor',
                 'balance', 'in_goals', 'free', 'income', 'expense', 'net', 'spent', 'total', 'amount',
                 'operations', 'transfers', 'anchor_day', 'foreign_minor', 'received_minor', 'tenge', 'units',
                 'family_id', 'shared_accounts', 'count'}
# Чтения, которые можно собрать в один пакет. Имена совпадают с методами Store.
MAX_REPORT = 700_000  # байт файла в письме: после base64 запрос остаётся меньше 1 МБ
READS = ('profile', 'summary', 'operations', 'goals', 'accounts', 'categories', 'budgets', 'users', 'admin_log',
         'recurring', 'monthly_totals', 'category_months', 'family', 'family_overview', 'inbox', 'inbox_count', 'telegram',
         'telegram_bot', 'phone_app')
SERVER_NAMES = {'users': 'admin_users'}
MAX_RESPONSE = 32 * 1024 * 1024


class CloudSessionExpired(UserError):
    pass


def config_folder():
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def cloud_url():
    """Адрес облачной функции: MONEYTWIN_CLOUD_URL или первая строка cloud.txt рядом с программой."""
    value = os.environ.get('MONEYTWIN_CLOUD_URL', '').strip()
    path = config_folder() / CONFIG_NAME
    if not value and path.is_file():
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            line = line.strip()
            if line and not line.startswith('#'):
                value = line
                break
    if not value:
        return None
    parts = urlsplit(value)
    local = parts.scheme == 'http' and parts.hostname in ('127.0.0.1', 'localhost')  # только для проверки на своём ПК
    if not (parts.scheme == 'https' or local) or not parts.hostname or parts.query or parts.fragment:
        raise UserError(f'В {CONFIG_NAME} укажите адрес облака MoneyTwin вида https://<проект>.supabase.co/functions/v1/moneytwin')
    return value


def encode(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f'Unsupported value: {type(value).__name__}')


def decode_row(data):
    if isinstance(data, list):
        return [decode_row(row) for row in data]
    if not isinstance(data, dict):
        return data
    row = {}
    for field, value in data.items():
        if isinstance(value, (list, dict)):
            value = decode_row(value)
        elif value is None:
            pass
        elif field in DATE_FIELDS:
            value = date.fromisoformat(value[:10])
        elif field == 'created_at':
            value = datetime.fromisoformat(value)
        elif field in NUMBER_FIELDS:
            value = int(value)
        row[field] = value
    return row


def call_key(name, args=(), kwargs=None):
    """Одинаковый ключ для operations(month) и operations(month=month, kind=None, ...)."""
    bound = inspect.signature(getattr(CloudStore, name)).bind(None, *args, **(kwargs or {}))
    bound.apply_defaults()
    return name, tuple(list(bound.arguments.items())[1:])


class CloudStore:
    cloud = True

    def __init__(self, url):
        parts = urlsplit(url)
        self.host, self.port, self.path = parts.hostname, parts.port, parts.path or '/'
        self.connection_type = http.client.HTTPConnection if parts.scheme == 'http' else http.client.HTTPSConnection
        self.user_id = None
        self._token = None
        self._rates = (None, {})

    def configured(self):
        return True

    def _call(self, action, _timeout=15, **args):
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        if self._token:
            headers['Authorization'] = f'Bearer {self._token}'
        body = json.dumps({'action': action, 'args': args}, default=encode, ensure_ascii=False).encode('utf-8')
        connection = self.connection_type(self.host, self.port, timeout=_timeout)
        try:
            connection.request('POST', self.path, body, headers)
            response = connection.getresponse()
            raw = response.read(MAX_RESPONSE + 1)
            if response.status == 401:
                self._token = self.user_id = None
            if len(raw) > MAX_RESPONSE:
                raise UserError('Ответ слишком большой. Сузьте период или фильтры.')
            payload = json.loads(raw)
            if response.status == 401:
                raise CloudSessionExpired(payload.get('error', 'Сеанс завершён. Войдите снова.'))
            if response.status >= 400:
                raise UserError(payload.get('error', 'Не удалось выполнить запрос к облаку MoneyTwin.'))
            return decode_row(payload['data'])
        except UserError:
            raise
        except (OSError, http.client.HTTPException, ValueError, KeyError, AttributeError) as error:
            raise UserError('Нет соединения с облаком MoneyTwin. Проверьте интернет и повторите.') from error
        finally:
            connection.close()

    # --- Вход ---------------------------------------------------------------------------------

    def _sign_in(self, action, **args):
        result = self._call(action, **args)
        self._token = result['token']
        self.user_id = result['profile']['id']
        return result['profile']

    def login(self, identity, password, remember=False):
        # remember — сеанс для «Запомнить меня»: облако держит его дольше обычных 12 часов.
        return self._sign_in('login', login=identity.strip(), password=password, remember=bool(remember))

    def resume(self, token):
        """Вход по запомненному ключу сеанса: профиль или CloudSessionExpired, если сеанс уже закрыт."""
        self._token = token
        try:
            profile = self._call('profile')
        except UserError:
            self._token = self.user_id = None
            raise
        self.user_id = profile['id']
        return profile

    def activate(self, login, code, password):
        return self._sign_in('activate', login=login.strip(), code=code.strip(), password=password)

    def clear_session(self):
        self._token = self.user_id = None

    def logout(self):
        try:
            if self._token:
                self._call('logout')
        except UserError:
            pass
        finally:
            self.clear_session()

    def close(self):
        self.logout()

    def profile(self):
        return self._call('profile')

    def change_profile(self, name, email):
        self._call('change_profile', name=name, email=email)

    def set_theme(self, theme):
        self._call('set_theme', theme=theme)

    def change_password(self, previous, password):
        self._call('change_password', previous=previous, password=password)

    # --- Почта: регистрация, восстановление и подтверждение кодом из письма ---------------------

    def signup_request(self, name, login, email, password):
        self._call('signup_request', name=name, login=login.strip(), email=email.strip(), password=password)

    def signup_confirm(self, email, code):
        return self._sign_in('signup_confirm', email=email.strip(), code=code.strip())

    def reset_request(self, login, email):
        self._call('reset_request', login=login.strip(), email=email.strip())

    def reset_confirm(self, login, email, code, password):
        self._call('reset_confirm', login=login.strip(), email=email.strip(), code=code.strip(), password=password)

    def email_code(self):
        self._call('email_code')

    def confirm_email(self, code):
        self._call('confirm_email', code=code.strip())

    def send_report(self, path, title):
        """Отправляет файл PDF или Excel на подтверждённую почту аккаунта. Возвращает адрес."""
        content = path.read_bytes()
        if len(content) > MAX_REPORT:
            raise UserError('Отчёт слишком большой для письма. Сохраните его файлом или выберите период короче.')
        return self._call('send_report', _timeout=45, title=title, name=path.name,
                          content=base64.b64encode(content).decode('ascii'))['email']

    # --- ИИ-помощник (Gemini в облачной функции) --------------------------------------------------

    def ai_settings(self, enabled=None):
        return self._call('ai_settings', **({} if enabled is None else {'enabled': bool(enabled)}))

    def ai_chat(self, question, history=()):
        return self._call('ai_chat', _timeout=90, question=question, history=[dict(turn) for turn in history][-10:])

    def ai_categories(self, items):
        return self._call('ai_categories', _timeout=60, items=[{'memo': item['memo'], 'kind': item['kind']} for item in items])

    def ai_goal_plan(self, goal_id):
        return self._call('ai_goal_plan', _timeout=60, goal_id=goal_id)

    # --- Пакет чтений ---------------------------------------------------------------------------

    def batch(self, calls):
        """Несколько чтений одним запросом. calls: [(метод, kwargs)], ответ: {call_key: результат}."""
        keys = [call_key(name, kwargs=kwargs) for name, kwargs in calls]
        payload = [{'action': SERVER_NAMES.get(name, name), 'args': dict(args)} for name, args in keys]
        results = self._call('batch', calls=payload)
        return dict(zip(keys, results))

    # --- Записи пользователя ------------------------------------------------------------------

    def categories(self, kind=None, active_only=True):
        return self._call('categories', kind=kind, active_only=active_only)

    def accounts(self):
        return self._call('accounts')

    def save_account(self, name, kind, opening, account_id=None, currency='KZT', shared=False):
        self._call('save_account', name=name, kind=kind, opening=opening, account_id=account_id, currency=currency, shared=shared)

    def account_usage(self, account_id):
        return {key: int(value) for key, value in self._call('account_usage', account_id=account_id).items()}

    def delete_account(self, account_id):
        return {key: int(value) for key, value in self._call('delete_account', account_id=account_id).items()}

    def operations(self, month=None, kind=None, category_id=None, account_id=None, query=''):
        return self._call('operations', month=month, kind=kind, category_id=category_id, account_id=account_id, query=query)

    def save_operation(self, kind, amount, day, category_id, account_id, memo, operation_id=None, foreign=None):
        return self._call('save_operation', kind=kind, amount=amount, day=day, category_id=category_id,
                          account_id=account_id, memo=memo, operation_id=operation_id, foreign=foreign)

    def delete_operation(self, operation_id):
        self._call('delete_operation', operation_id=operation_id)

    def save_transfer(self, source, destination, amount, day, memo, transfer_id=None, received=None):
        return self._call('save_transfer', source=source, destination=destination, amount=amount, day=day,
                          memo=memo, transfer_id=transfer_id, received=received)

    def delete_transfer(self, transfer_id):
        self._call('delete_transfer', transfer_id=transfer_id)

    def summary(self, month):
        # Валютные счета оцениваются в тенге здесь, по курсам, которые загрузила программа.
        return value_summary(self._call('summary', month=month), self._rates[1])

    def goals(self):
        return self._call('goals')

    def save_goal(self, name, target, due, goal_id=None):
        self._call('save_goal', name=name, target=target, due=due, goal_id=goal_id)

    def save_goal_move(self, goal_id, kind, amount, day, account_id, memo, operation_id=None):
        return self._call('save_goal_move', goal_id=goal_id, kind=kind, amount=amount, day=day,
                          account_id=account_id, memo=memo, operation_id=operation_id)

    def delete_goal(self, goal_id):
        self._call('delete_goal', goal_id=goal_id)

    def budgets(self, month):
        return self._call('budgets', month=month)

    def save_budget(self, category_id, month, limit):
        self._call('save_budget', category_id=category_id, month=month, limit=limit)

    def delete_budget(self, category_id, month):
        self._call('delete_budget', category_id=category_id, month=month)

    def recurring(self):
        return self._call('recurring')

    def save_recurring(self, name, kind, amount, category_id, account_id, cadence, next_on, recurring_id=None):
        return self._call('save_recurring', name=name, kind=kind, amount=amount, category_id=category_id,
                          account_id=account_id, cadence=cadence, next_on=next_on, recurring_id=recurring_id)

    def delete_recurring(self, recurring_id):
        self._call('delete_recurring', recurring_id=recurring_id)

    def pay_recurring(self, recurring_id, due, amount, day, account_id):
        return self._call('pay_recurring', recurring_id=recurring_id, due=due, amount=amount, day=day, account_id=account_id)

    def skip_recurring(self, recurring_id, due):
        self._call('skip_recurring', recurring_id=recurring_id, due=due)

    def monthly_totals(self, month, count=3):
        return self._call('monthly_totals', month=month, count=count)

    def category_months(self, month, count=6):
        return self._call('category_months', month=month, count=count)

    def import_rules(self):
        return self._call('import_rules')

    # --- Семья ----------------------------------------------------------------------------------

    def family(self):
        return self._call('family')

    def create_family(self, name):
        return int(self._call('create_family', name=name))

    def invite_family_member(self, login):
        self._call('invite_family_member', login=login)

    def answer_family_invite(self, family_id, accept):
        self._call('answer_family_invite', family_id=family_id, accept=accept)

    def cancel_family_invite(self, user_id):
        self._call('cancel_family_invite', user_id=user_id)

    def remove_family_member(self, user_id):
        self._call('remove_family_member', user_id=user_id)

    def leave_family(self):
        self._call('leave_family')

    def family_overview(self, month):
        return self._call('family_overview', month=month)

    def save_family_budget(self, category_id, month, limit):
        self._call('save_family_budget', category_id=category_id, month=month, limit=limit)

    def delete_family_budget(self, category_id, month):
        self._call('delete_family_budget', category_id=category_id, month=month)

    def backup(self):
        return self._call('backup')

    def restore_backup(self, data):
        return self._call('restore_backup', data=data)

    def update_operations(self, ids, category_id=None, account_id=None, day=None):
        return self._call('update_operations', ids=list(ids), category_id=category_id, account_id=account_id, day=day)

    def import_statement(self, rows, rules=(), new_accounts=None, inbox=()):
        result = self._call('import_statement', rows=list(rows), rules=list(rules), new_accounts=new_accounts or {},
                            inbox=sorted(set(inbox)))
        result['accounts'] = {key: int(value) for key, value in result['accounts'].items()}
        return result

    # --- Входящие и Telegram-бот -------------------------------------------------------------------

    def inbox(self):
        return self._call('inbox')

    def inbox_count(self):
        return int(self._call('inbox_count'))

    def add_inbox(self, kind, amount, day, memo='', source='wifi', ref=None):
        if source != 'wifi' or ref is not None:
            raise UserError('Из программы во входящие пишет только форма по Wi-Fi.')
        return self._call('add_inbox', kind=kind, amount=amount, day=day, memo=memo, source=source)

    def delete_inbox(self, ids):
        self._call('delete_inbox', ids=sorted(set(ids)))

    def telegram(self):
        return self._call('telegram')

    def telegram_code(self):
        return self._call('telegram_code')

    def unlink_telegram(self):
        self._call('unlink_telegram')

    def phone_app(self):
        """Приложение для Android с уведомлениями Kaspi: подключён ли телефон и когда пришла последняя запись."""
        return self._call('phone_app')

    def phone_code(self):
        return self._call('phone_code')['code']

    def unlink_phone(self):
        self._call('unlink_phone')

    def telegram_bot(self):
        return self._call('telegram_bot')

    def set_telegram_bot(self, secret, username):
        self._call('set_telegram_bot', secret=secret, username=username)

    def clear_telegram_bot(self):
        self._call('clear_telegram_bot')

    def webhook_url(self):
        """Адрес вебхука Telegram: адрес функции + /telegram."""
        port = f':{self.port}' if self.port else ''
        scheme = 'http' if self.connection_type is http.client.HTTPConnection else 'https'
        return f"{scheme}://{self.host}{port}{self.path.rstrip('/')}/telegram"

    # Курсы НБ РК в облачном режиме хранятся только в памяти программы.
    def rates(self):
        return self._rates

    def save_rates(self, day, rates):
        self._rates = (day, dict(rates))

    # --- Администрирование --------------------------------------------------------------------

    def users(self):
        return self._call('admin_users')

    def admin_log(self):
        return self._call('admin_log')

    def admin_invite(self, name, login, email, role):
        return self._call('admin_invite', name=name, login=login, email=email, role=role)

    def admin_edit_user(self, user_id, name, email, role, active):
        self._call('admin_edit_user', user_id=user_id, name=name, email=email, role=role, active=active)

    def admin_save_category(self, name, kind, category_id=None, active=True):
        self._call('admin_save_category', name=name, kind=kind, category_id=category_id, active=active)


class CloudView:
    """Отдаёт чтения из ответа пакета, всё остальное передаёт настоящему CloudStore."""

    cloud = True

    def __init__(self, store, results):
        self._store = store
        self._results = results

    def __getattr__(self, name):
        attribute = getattr(self._store, name)
        if name not in READS:
            return attribute

        def read(*args, **kwargs):
            key = call_key(name, args, kwargs)
            if key in self._results:
                result = deepcopy(self._results[key])
                return value_summary(result, vars(self._store).get('_rates', (None, {}))[1]) if name == 'summary' else result
            return attribute(*args, **kwargs)

        return read
