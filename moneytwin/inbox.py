"""«Входящие»: черновики доходов и расходов с телефона и их разбор на компьютере.

С телефона записи приходят тремя путями: Telegram-бот (облачный аккаунт, сообщения принимает функция server/inbox.js),
приложение для Android с уведомлениями Kaspi (папка android, server/phone.js) и форма по Wi-Fi (phone.py, работает и с личной базой). На компьютере черновики открываются таблицей быстрого ввода:
категория подставлена по описанию, «Сохранить» превращает строки в операции одной транзакцией."""
import json
import logging
import re
import secrets
import urllib.error
import urllib.request
from datetime import date

import qrcode
from PySide6.QtCore import QObject, QRectF, Qt, Signal, Slot
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLineEdit, QListWidget, QTableWidgetItem, QVBoxLayout, QWidget

from .finance import KINDS, UserError, money
from .phone import SESSION_LIMIT, PhoneServer, describe, parse_entry
from .quick_entry import ACCOUNT, AMOUNT, CATEGORY, DAY, KIND, MEMO, QuickEntryDialog
from .statement import KEYWORDS, pattern_key
from .widgets import Form, button, card, field, label

INBOX_ID = Qt.ItemDataRole.UserRole + 1
TELEGRAM_API = 'https://api.telegram.org'
TOKEN = re.compile(r'\d{5,12}:[A-Za-z0-9_-]{30,60}')

# Короткие записи с телефона: «кофе», «такси», «зп». Сначала правило пользователя, затем слова выписки Kaspi, затем эти.
EXPENSE_WORDS = [
    ('Продукты', ['продукт', 'хлеб', 'молоко', 'овощ', 'фрукт', 'мясо', 'супермаркет', 'кофе', 'обед', 'еда', 'перекус']),
    ('Транспорт', ['такси', 'автобус', 'проезд', 'метро', 'бензин', 'заправк', 'парковк', 'каршеринг']),
    ('Связь и подписки', ['связь', 'интернет', 'мобильн', 'подписк']),
    ('Здоровье', ['аптек', 'лекарств', 'врач', 'анализ', 'стоматолог']),
    ('Развлечения', ['кино', 'ресторан', 'кафе', 'бар ', 'концерт', 'театр']),
    ('Жильё', ['аренд', 'квартплат', 'коммунал']),
    ('Переводы людям', ['перевод', 'долг', 'подарок']),
]
INCOME_WORDS = [
    ('Зарплата', ['зарплат', 'зп', 'аванс', 'преми']),
    ('Подработка', ['подработ', 'фриланс', 'заказ']),
    ('Переводы от людей', ['перевод', 'вернул', 'долг', 'подар']),
]
HINT = ('Записи с телефона: из Telegram-бота, уведомлений Kaspi и формы по Wi-Fi. Категория подставлена по описанию — проверьте её и счёт. '
        '«Сохранить» превращает строки в операции, а строки, удалённые из таблицы, убирает из входящих. «Отмена» ничего не меняет. '
        'Выбранная категория запоминается для того же описания.')


def guess_category(memo, kind, rules, names):
    """Название категории для черновика. rules: {(pattern, kind): category_id}; names: {(kind, name): id} активных."""
    by_id = {value: name for (k, name), value in names.items() if k == kind}
    own = rules.get((pattern_key(memo), kind))
    if own in by_id:
        return by_id[own]
    text = f' {memo.casefold()} '
    words = (KEYWORDS + EXPENSE_WORDS) if kind == 'expense' else INCOME_WORDS
    for title, keys in words:
        if (kind, title) in names and any(key in text for key in keys):
            return title
    fallback = 'Другое' if kind == 'expense' else 'Переводы от людей'
    return fallback if (kind, fallback) in names else next(iter(by_id.values()), '')


def amount_cell(value):
    return money(value, currency=False)


class InboxDialog(QuickEntryDialog):
    def __init__(self, window, categories, accounts, default_account, entries, rules):
        super().__init__(window, categories, accounts, date.today(), default_account, 'Входящие', 'Входящие с телефона', HINT)
        self.setObjectName('inboxDialog')
        self.rules = rules
        self.names = {(c['kind'], c['name']): c['id'] for c in categories if c['active']}
        self.removed = 0
        self.loaded = []
        self.actions.insertWidget(1, button('С телефона по Wi-Fi', lambda: window.safe(self.phone), name='inboxPhone'))
        self.actions.insertWidget(2, button('Обновить', lambda: window.safe(self.refresh), name='inboxRefresh'))
        self.table.setRowCount(0)
        self.append(entries)
        if not self.table.rowCount():
            self.add_row()
        self.table.setCurrentCell(0, CATEGORY)

    def append(self, entries):
        fresh = [e for e in entries if e['id'] not in self.loaded]
        for entry in fresh:
            last = self.table.rowCount() - 1
            row = last if last >= 0 and self.blank(last) and self.table.item(last, DAY).data(INBOX_ID) is None else self.add_row()
            values = {DAY: f"{entry['happened_on']:%d.%m.%Y}", KIND: KINDS[entry['kind']],
                      CATEGORY: guess_category(entry['memo'], entry['kind'], self.rules, self.names),
                      ACCOUNT: self.default_account, AMOUNT: amount_cell(entry['amount_minor']), MEMO: entry['memo']}
            self.table.blockSignals(True)
            for column, value in values.items():
                self.table.item(row, column).setText(value)
            self.table.item(row, DAY).setData(INBOX_ID, entry['id'])
            self.table.setVerticalHeaderItem(row, self.header_item(entry['source']))
            self.table.blockSignals(False)
            self.loaded.append(entry['id'])
        self.validate()
        return len(fresh)

    @staticmethod
    def header_item(source):
        short, full = {'telegram': ('TG', 'из Telegram'), 'kaspi': ('Kaspi', 'из уведомления Kaspi')}.get(source, ('Wi-Fi', 'через Wi-Fi'))
        item = QTableWidgetItem(short)
        item.setToolTip('Пришло ' + full)
        return item

    def refresh(self):
        added = self.append(self.window.store.inbox())
        self.status.setText(f'Новых записей: {added}.' if added else 'Новых записей нет.')

    def phone(self):
        PhoneDialog(self.window, self).exec()
        self.refresh()

    def inbox_rows(self):
        return [row for row in range(self.table.rowCount())
                if self.table.item(row, DAY).data(INBOX_ID) is not None and not self.blank(row)]

    def validate(self):
        ok = super().validate()
        if ok and not self.records and getattr(self, 'loaded', None):
            self.save_button.setEnabled(True)
            self.save_button.setText('Очистить входящие')
            self.status.setText('В таблице не осталось записей: входящие будут очищены.')
        return ok

    def save(self):
        if not self.validate() or not (self.records or self.loaded):
            return
        kept = len(self.inbox_rows())
        try:
            if self.records:
                rules = {(pattern_key(r['memo']), r['kind']): r['category_id'] for r in self.records if r['memo'].strip()}
                rules = [{'pattern': p, 'kind': k, 'category_id': c} for (p, k), c in rules.items()]
                self.saved = self.window.store.import_statement(self.records, rules, None, inbox=list(self.loaded))['operations']
            else:
                self.window.store.delete_inbox(self.loaded)
        except UserError as error:
            self.status.setText(str(error))
            self.status.setStyleSheet(f"color:{self.window.colors['danger']};")
            return
        self.removed = len(self.loaded) - kept
        self.accept()


# --- QR-код и ввод по Wi-Fi -----------------------------------------------------------------------

class QrCode(QWidget):
    """QR-код всегда чёрным по белому с полем в 4 модуля: так его читают все камеры, и в тёмной теме тоже."""

    def __init__(self, text, size=232):
        super().__init__()
        code = qrcode.QRCode(border=0, error_correction=qrcode.constants.ERROR_CORRECT_M)
        code.add_data(text)
        code.make(fit=True)
        self.matrix = code.get_matrix()
        self.text = text
        self.setFixedSize(size, size)
        self.setAccessibleName('QR-код: ' + text)
        self.setObjectName('qrCode')

    def paintEvent(self, event):
        count = len(self.matrix)
        cell = self.width() / (count + 8)
        with QPainter(self) as painter:
            painter.fillRect(self.rect(), QColor('#ffffff'))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor('#000000'))
            for y, line in enumerate(self.matrix):
                for x, dark in enumerate(line):
                    if dark:
                        painter.drawRect(QRectF((x + 4) * cell, (y + 4) * cell, cell + 0.4, cell + 0.4))


class Bridge(QObject):
    """Запросы телефона приходят в потоке сервера, а база и окно доступны только из главного потока."""
    request = Signal(object)

    def __init__(self, handle, parent):
        super().__init__(parent)
        self.handle = handle
        self.request.connect(self.run, Qt.ConnectionType.BlockingQueuedConnection)

    @Slot(object)
    def run(self, job):
        try:
            job['result'] = self.handle(job['action'], job['payload'])
        except Exception:
            logging.exception('Phone entry failed')
            job['result'] = {'error': 'Не удалось сохранить запись на компьютере.'}

    def __call__(self, action, payload):
        job = {'action': action, 'payload': payload}
        self.request.emit(job)
        return job.get('result') or {'error': 'Окно «Ввод с телефона» на компьютере закрыто.'}


class PhoneDialog(QDialog):
    def __init__(self, window, parent=None):
        super().__init__(parent or window)
        self.window, self.ids, self.closed = window, [], False
        self.setWindowTitle('Ввод с телефона')
        self.setObjectName('phoneDialog')
        body = QVBoxLayout(self)
        body.setContentsMargins(24, 22, 24, 22)
        body.setSpacing(12)
        body.addWidget(label('Ввод с телефона по Wi-Fi', 'heading'))
        self.bridge = Bridge(self.handle, self)
        self.server = None
        try:
            self.server = PhoneServer(self.bridge)
        except (UserError, OSError) as error:
            body.addWidget(label(str(error) if isinstance(error, UserError) else
                                 'Не удалось открыть форму для телефона: сетевой порт недоступен.', 'error', True))
        if self.server:
            body.addWidget(label('Телефон и компьютер должны быть в одной сети Wi-Fi. Наведите камеру телефона на код и откройте '
                                 'ссылку. Записи сразу попадают во «Входящие». Форма работает, пока открыто это окно. Если Windows '
                                 'спросит разрешение для MoneyTwin, разрешите доступ в частных сетях.', 'caption', True))
            row = QHBoxLayout()
            row.setSpacing(18)
            row.addWidget(QrCode(self.server.url), 0, Qt.AlignmentFlag.AlignTop)
            side = QVBoxLayout()
            address = label(self.server.url, 'muted', True)
            address.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            address.setObjectName('phoneAddress')
            side.addWidget(label('Адрес для браузера телефона', 'caption'))
            side.addWidget(address)
            self.count = label('Получено: 0', 'heading')
            self.count.setObjectName('phoneCount')
            side.addWidget(self.count)
            self.list = QListWidget()
            self.list.setObjectName('phoneList')
            self.list.setMinimumWidth(300)
            side.addWidget(self.list, 1)
            row.addLayout(side, 1)
            body.addLayout(row)
        actions = QHBoxLayout()
        actions.addStretch()
        done = button('Готово', self.accept, 'primary', 'phoneDone')
        done.setAutoDefault(False)
        actions.addWidget(done)
        body.addLayout(actions)
        self.resize(640, 380)

    def handle(self, action, payload):
        if self.closed:
            return {'error': 'Окно «Ввод с телефона» на компьютере закрыто.'}
        today = date.today()
        try:
            if action == 'add':
                if len(self.ids) >= SESSION_LIMIT:
                    raise UserError('Слишком много записей подряд. Закройте и снова откройте окно на компьютере.')
                entry = parse_entry(payload, today)
                saved = self.window.store.add_inbox(entry['kind'], entry['amount'], entry['day'], entry['memo'], 'wifi')
                self.ids.append(saved['id'])
                text = describe(entry, today)
                self.list.insertItem(0, text)
                self.count.setText(f'Получено: {len(self.ids)}')
                return {'ok': True, 'text': text, 'count': saved['count']}
            if not self.ids:
                raise UserError('Отменять нечего.')
            self.window.store.delete_inbox([self.ids.pop()])
            self.list.takeItem(0)
            self.count.setText(f'Получено: {len(self.ids)}')
            return {'ok': True, 'message': 'Запись удалена из входящих.'}
        except UserError as error:
            return {'error': str(error)}

    def done(self, result):
        self.closed = True
        if self.server:
            self.server.stop()
            self.server = None
        super().done(result)


# --- Telegram ----------------------------------------------------------------------------------

def telegram_request(token, method, **params):
    """Запрос к Bot API. Токен есть только в адресе запроса и не попадает в сообщения об ошибках и журнал."""
    request = urllib.request.Request(f'{TELEGRAM_API}/bot{token}/{method}', data=json.dumps(params).encode('utf-8'),
                                     headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            data = json.loads(response.read(1_000_000))
    except urllib.error.HTTPError as error:
        if error.code in (401, 404):
            raise UserError('Telegram не принял токен. Скопируйте его из сообщения BotFather целиком.') from None
        try:
            description = json.loads(error.read(100_000)).get('description', '')
        except (ValueError, OSError):
            description = ''
        raise UserError(f'Telegram ответил ошибкой {error.code}. {description}'.strip()) from None
    except (urllib.error.URLError, OSError, ValueError):
        raise UserError('Не удалось связаться с Telegram. Проверьте подключение к интернету.') from None
    if not isinstance(data, dict) or not data.get('ok'):
        raise UserError('Telegram не выполнил запрос. Попробуйте ещё раз.')
    return data.get('result')


class TelegramLinkDialog(QDialog):
    def __init__(self, window, code):
        super().__init__(window)
        self.setWindowTitle('Подключить Telegram')
        self.setObjectName('telegramLink')
        body = QVBoxLayout(self)
        body.setContentsMargins(24, 22, 24, 22)
        body.setSpacing(12)
        body.addWidget(label('Подключить Telegram', 'heading'))
        row = QHBoxLayout()
        row.setSpacing(18)
        row.addWidget(QrCode(code['link']), 0, Qt.AlignmentFlag.AlignTop)
        side = QVBoxLayout()
        side.addWidget(label(f"Наведите камеру телефона на код — откроется бот @{code['bot']}. Нажмите «Запустить» (Start), "
                             'и чат привяжется к вашему аккаунту.', None, True))
        side.addWidget(label(f"Или найдите @{code['bot']} в Telegram и отправьте:", 'caption', True))
        command = label(f"/start {code['code']}", 'heading')
        command.setObjectName('telegramCommand')
        command.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        side.addWidget(command)
        side.addWidget(label('Код действует 15 минут. Потом пишите боту траты одной строкой: «кофе 1500», «такси 2400 вчера», '
                             '«+250000 зарплата».', 'caption', True))
        side.addStretch()
        row.addLayout(side, 1)
        body.addLayout(row)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(button('Готово', self.accept, 'primary', 'telegramDone'))
        body.addLayout(actions)
        self.resize(620, 320)


class AndroidLinkDialog(QDialog):
    """Одноразовый код для приложения «MoneyTwin Kaspi» на Android."""

    def __init__(self, window, code):
        super().__init__(window)
        self.window = window
        self.setWindowTitle('Подключить Android')
        self.setObjectName('androidLink')
        body = QVBoxLayout(self)
        body.setContentsMargins(24, 22, 24, 22)
        body.setSpacing(12)
        body.addWidget(label('Уведомления Kaspi с телефона Android', 'heading'))
        body.addWidget(label('1. Установите на телефон MoneyTwin_Kaspi.apk из папки «Android» рядом с программой.\n'
                             '2. Откройте приложение, введите код и нажмите «Подключить».\n'
                             '3. Разрешите приложению доступ к уведомлениям — оно подскажет, где это.', None, True))
        shown = label(f'{code[:5]} {code[5:]}', 'money')
        shown.setObjectName('androidCode')
        shown.setAlignment(Qt.AlignmentFlag.AlignCenter)
        shown.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.addWidget(shown)
        body.addWidget(label('Код действует 15 минут. Приложение читает уведомления только Kaspi.kz, разбирает их на телефоне и '
                             'отправляет тип, сумму, дату и описание. Записи ждут вашей проверки во «Входящих».', 'caption', True))
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(button('Готово', self.accept, 'primary', 'androidDone'))
        body.addLayout(actions)
        self.resize(560, 320)


class InboxPages:
    """Методы окна MoneyTwin для «Входящих», ввода по Wi-Fi и Telegram."""

    def open_inbox(self):
        accounts = self.tenge_accounts()
        rules = {(r['pattern'], r['kind']): r['category_id'] for r in self.store.import_rules()}
        dialog = InboxDialog(self, self.store.categories(), accounts, self.op_filters['account_id'], self.store.inbox(), rules)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        self.build_shell()
        if accepted:
            parts = [f'добавлено операций: {dialog.saved}'] + ([f'удалено черновиков: {dialog.removed}'] if dialog.removed else [])
            self.notify('Входящие разобраны: ' + ', '.join(parts) + '.')

    def phone_entry(self):
        PhoneDialog(self).exec()
        self.build_shell()

    def phone_card(self):
        status, android = self.store.telegram(), self.store.phone_app()
        linked = bool(self.in_cloud and status['available'] and status['linked'])
        connected = [name for name, on in (('Telegram', linked), ('Kaspi', android['linked'])) if on]
        state = ' и '.join(connected) + (' подключены' if len(connected) > 1 else ' подключён') if connected else ''
        box, panel = self.settings_card('Ввод с телефона', 'smartphone', state, bool(connected))
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(button('Ввод по Wi-Fi', lambda: self.safe(self.phone_entry), name='phoneEntry'))
        if not self.in_cloud:
            text = ('Форма по Wi-Fi: откройте её здесь или во «Входящих» в разделе «Операции» и наведите камеру телефона на QR-код. '
                    'Telegram-бот работает с облачным аккаунтом MoneyTwin.')
        elif not status['available']:
            text = 'Форма по Wi-Fi работает уже сейчас. Telegram-бота подключает администратор: пока он не подключён.'
        elif status['linked']:
            text = (f"Telegram подключён. Пишите боту @{status['bot']} траты одной строкой: «кофе 1500», «такси 2400 вчера», "
                    '«+250000 зарплата». Записи ждут во «Входящих» раздела «Операции».')
            buttons.insertWidget(1, button('Отвязать Telegram', lambda: self.safe(self.unlink_telegram), name='unlinkTelegram'))
        else:
            text = (f"Привяжите Telegram и пишите боту @{status['bot']} траты прямо на кассе: «кофе 1500». "
                    'На компьютере они появятся во «Входящих».')
            buttons.addWidget(button('Подключить Telegram', lambda: self.safe(self.link_telegram), 'primary', 'linkTelegram'))
        panel.addWidget(label(text, 'caption', True))
        panel.addLayout(buttons)
        if self.in_cloud:
            row = QHBoxLayout()
            row.addStretch()
            if android['linked']:
                last = str(android['last_at'] or '')[:10]
                when = f'Последняя запись: {last[8:10]}.{last[5:7]}.{last[:4]}.' if last else 'Записей пока не было.'
                text = f"Уведомления Kaspi приходят с телефона {android['device']}. {when}"
                row.addWidget(button('Отключить Android', lambda: self.safe(self.unlink_android), name='unlinkAndroid'))
            else:
                text = 'Уведомления Kaspi: приложение для Android само передаёт покупки и пополнения во «Входящие».'
                row.addWidget(button('Подключить Android', lambda: self.safe(self.link_android), name='linkAndroid'))
            panel.addWidget(label(text, 'caption', True))
            panel.addLayout(row)
        panel.addStretch()
        return box

    def link_android(self):
        AndroidLinkDialog(self, self.store.phone_code()).exec()
        self.build_shell()

    def unlink_android(self):
        if self.confirm('Отключить Android', 'Телефон перестанет передавать уведомления Kaspi. Записи во «Входящих» останутся.',
                        'Отключить'):
            self.store.unlink_phone()
            self.build_shell()
            self.notify('Телефон отключён.')

    def link_telegram(self):
        TelegramLinkDialog(self, self.store.telegram_code()).exec()
        self.build_shell()

    def unlink_telegram(self):
        if self.confirm('Отвязать Telegram', 'Бот перестанет принимать записи из этого чата. Записи во «Входящих» останутся.',
                        'Отвязать'):
            self.store.unlink_telegram()
            self.build_shell()
            self.notify('Telegram отвязан.')

    # --- Администратор: подключение бота ------------------------------------------------------------

    def telegram_bot_card(self, layout):
        info = self.store.telegram_bot()
        box, panel = card('Telegram-бот для «Входящих»', padding=16)
        if info['bot']:
            text = (f"Подключён бот @{info['bot']}. Привязанных чатов: {info['linked']}. Пользователи привязывают Telegram "
                    'в своём профиле. Токен бота MoneyTwin не хранит.')
        else:
            text = ('Бот не подключён. Создайте бота в Telegram через @BotFather и подключите его здесь: пользователи смогут '
                    'записывать траты с телефона сообщением «кофе 1500».')
        panel.addWidget(label(text, 'caption', True))
        buttons = QHBoxLayout()
        buttons.addStretch()
        if info['bot']:
            buttons.addWidget(button('Отключить', lambda: self.safe(self.clear_telegram_bot), name='clearTelegramBot'))
        buttons.addWidget(button('Заменить бота' if info['bot'] else 'Подключить бота', lambda: self.safe(self.telegram_bot_form),
                                 'primary', 'telegramBotForm'))
        panel.addLayout(buttons)
        layout.addWidget(box)

    def telegram_bot_form(self):
        form = Form(self, 'Подключить Telegram-бота',
                    'В Telegram откройте @BotFather, отправьте /newbot и придумайте имя и адрес бота (он должен оканчиваться на bot). '
                    'BotFather пришлёт токен — вставьте его сюда. Токен нужен один раз: MoneyTwin сообщит Telegram адрес облака, '
                    'а сам токен не сохраняет ни на компьютере, ни в облаке.', 'Подключить')
        token = form.add('Токен бота', field(name='telegramToken', placeholder='123456789:AA…'))
        token.setEchoMode(QLineEdit.EchoMode.Password)
        done = {}

        def save():
            value = token.text().strip()
            if not TOKEN.fullmatch(value):
                raise UserError('Токен выглядит как 123456789:AAE… — скопируйте его из сообщения BotFather целиком.')
            me = telegram_request(value, 'getMe')
            username = (me or {}).get('username', '')
            if not (me or {}).get('is_bot') or not username:
                raise UserError('Telegram не узнал бота по этому токену.')
            secret = secrets.token_urlsafe(32)
            self.store.set_telegram_bot(secret, username)
            telegram_request(value, 'setWebhook', url=self.store.webhook_url(), secret_token=secret,
                             allowed_updates=['message'], drop_pending_updates=True)
            try:
                telegram_request(value, 'setMyCommands', commands=[
                    {'command': 'list', 'description': 'Что во входящих'},
                    {'command': 'undo', 'description': 'Удалить последнюю запись'},
                    {'command': 'help', 'description': 'Как записывать траты'}])
            except UserError:
                pass  # меню команд — удобство, бот работает и без него
            done['bot'] = username

        if form.run(save):
            self.build_shell()
            self.notify(f"Бот @{done['bot']} подключён.")

    def clear_telegram_bot(self):
        if self.confirm('Отключить Telegram-бота', 'Бот перестанет принимать записи. Черновики во «Входящих» останутся. '
                        'Чтобы удалить бота совсем, отправьте /deletebot в @BotFather.', 'Отключить'):
            self.store.clear_telegram_bot()
            self.build_shell()
            self.notify('Telegram-бот отключён.')
