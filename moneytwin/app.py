import logging
import os
from datetime import date

import psycopg
from PySide6.QtCore import QDate, QSettings, QSize, Qt, QThreadPool, QTimer
from PySide6.QtGui import QColor, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (QCalendarWidget, QCheckBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QMainWindow,
                               QMenu, QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget, QWidgetAction)

from .admin import AdminPages
from .decisions import DecisionPages
from .assistant import AssistantPages
from .family import FamilyPages
from .inbox import InboxPages
from .onboarding import OnboardingPages
from .background import CloudRequest, screen_plan
from . import remember
from .cloud import CloudSessionExpired, CloudView
from .demo import DEMO_PASSWORD, shift_month
from .finance import UserError
from .mail import mail_available, send_reset
from .pages import FinancePages
from .rates import CODES, RateLoader, rate_text
from .theme import ACCENTS, DEFAULT_ACCENT, LIGHT, palette, stylesheet
from .widgets import (RU, Form, LoadingLine, Shell, Spotlight, Toast, button, calm, card, count_up, crossfade, field, forget_numbers, icon,
                      keep_scroll, label,
                      layout_blocks, qdate, rise_in, settle, shake, slide_current, today_text, tune_calendar)


PERSONAL = [
    ('home', 'Главная', 'layout-dashboard'), ('operations', 'Операции', 'wallet'),
    ('goals', 'Цели', 'target'), ('payments', 'Платежи', 'calendar'), ('analytics', 'Аналитика', 'chart-column'),
    ('decisions', 'Решения', 'scale'), ('assistant', 'ИИ-советник', 'sparkles'), ('family', 'Семья', 'users'),
    ('profile', 'Профиль', 'user-round'),
]
# Группы бокового меню: подпись появляется перед первым пунктом группы.
NAV_GROUPS = {'home': 'Финансы', 'analytics': 'Анализ', 'family': 'Общее'}
ADMIN = [
    ('admin_home', 'Обзор', 'layout-dashboard'), ('admin_users', 'Пользователи', 'users'),
    ('admin_categories', 'Категории', 'tags'), ('admin_log', 'Журнал действий', 'scroll-text'),
]
# Уже этой ширины окна боковое меню сворачивается до значков, чтобы содержимое не обрезалось справа.
COMPACT_WIDTH = 1280

class MoneyTwinWindow(OnboardingPages, FinancePages, DecisionPages, AssistantPages, FamilyPages, InboxPages, AdminPages, QMainWindow):
    def __init__(self, app, store_factory, demo=False, demo_available=True, cloud_available=False):
        super().__init__()
        self.app = app
        self.store_factory = store_factory
        self.store = store_factory(demo)
        self.demo = demo
        self.demo_available = demo_available
        self.cloud_available = cloud_available
        self._jobs = {}
        self._cloud_token = 0
        self._screens = {}  # ответы облака по экранам: повторный переход показывает раздел сразу
        self._screens_gen = 0
        self._quiet = set()  # фоновые подгрузки, при которых линия загрузки не бежит
        self._prefetch_wanted = False
        self.shell_ready = False
        self.user = None
        self.theme_name = 'light'
        # MONEYTWIN_SETTINGS — путь к INI-файлу вместо реестра (тесты не трогают настройки пользователя).
        settings_path = os.environ.get('MONEYTWIN_SETTINGS')
        self.settings = (QSettings(settings_path, QSettings.Format.IniFormat) if settings_path
                         else QSettings('MoneyTwin', 'MoneyTwin'))
        self.onboarding_step = None
        self.held_scroll = None  # место прокрутки, запомненное до смены стилей
        self.screen_area = self.screen_key = None  # прокрутка построенного экрана и раздел, которому она принадлежит
        self.accent_name = str(self.settings.value('accent/last', DEFAULT_ACCENT))
        self.colors = LIGHT
        self.today = date.today()
        self.month = self.today.replace(day=1)
        self.route = 'home'
        self.analytics_tab = 'overview'
        self.forecast_days = 60
        self.pivot_kind = 'expense'
        self.decision_tab = 'afford'
        self.decision_inputs = {}
        self.why_open = False  # раскрыт ли расчёт «Почему такой вывод»
        self.balance_free = False  # карточка «Общий баланс» на главной показывает свободный баланс
        self.op_filters = self.default_filters()
        self.shell = None
        self.date_label = None
        self.rates_button = None
        self.rate_day, self.rates = None, {}
        self.rate_loader = RateLoader(self)
        self.rate_loader.loaded.connect(self.rates_loaded)
        self.rate_loader.failed.connect(self.rates_failed)
        self.rates_manual = False
        self.clock = QTimer(self)
        self.clock.timeout.connect(self.tick)
        self.clock.start(30_000)
        self.setWindowTitle('MoneyTwin')
        self.setMinimumSize(1080, 690)
        self.resize(1320, 860)
        self.setWindowIcon(icon('layout-dashboard', LIGHT['action']))
        self.statusBar().setSizeGripEnabled(False)
        self.toast = Toast(self)
        self.spotlight = Spotlight(self, self.tour_finished)  # знакомство с подсветкой
        self.compact = None  # свёрнуто ли боковое меню в построенном экране
        self.relayout_timer = QTimer(self)
        self.relayout_timer.setSingleShot(True)
        self.relayout_timer.setInterval(120)
        self.relayout_timer.timeout.connect(lambda: self.safe(self.relayout))
        self.add_shortcuts()
        self.apply_theme()
        self.load_rates()
        self.show_login()
        self.resume_remembered()

    @staticmethod
    def default_filters():
        return dict(query='', kind=None, category_id=None, account_id=None, all_time=False)

    def apply_theme(self):
        self.colors = palette(self.theme_name, self.accent_name)
        self.app.setStyleSheet(stylesheet(self.colors))
        self.statusBar().setStyleSheet(f"color:{self.colors['muted']};background:{self.colors['app']};")

    @property
    def in_cloud(self):
        return getattr(self.store, 'cloud', False)

    def cloud_request(self, work, done, quiet=False):
        """Выполняет запрос к облаку в фоне и вызывает done(result, error) в окне."""
        task = CloudRequest(work)
        self._jobs[task] = done
        if quiet:
            self._quiet.add(task)
        self.show_loading()
        task.signals.done.connect(self.cloud_finished, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(task)

    def cloud_finished(self, task, result, error):
        done = self._jobs.pop(task, None)
        self._quiet.discard(task)
        self.show_loading()
        if done is not None:
            done(result, error)

    def show_loading(self):
        """Линия под шапкой бежит, пока есть незавершённые запросы к облаку."""
        line = getattr(self, 'loading_line', None)
        try:
            if line is not None:
                line.start() if any(task not in self._quiet for task in self._jobs) else line.stop()
        except RuntimeError:  # окно уже перестроено
            self.loading_line = None

    def notify(self, message):
        self.toast.show_message(message)

    # --- Размер окна и горячие клавиши ------------------------------------------------------

    def compact_nav(self):
        return self.width() < COMPACT_WIDTH

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.toast.place()
        self.spotlight.follow()
        if self.shell_ready and self.user and self.compact is not None and self.compact != self.compact_nav():
            self.relayout_timer.start()

    def relayout(self):
        """Окно сузили или расширили через границу COMPACT_WIDTH: тот же экран с другим боковым меню, без анимаций."""
        if self.shell_ready and self.user and self.compact != self.compact_nav():
            calm()
            self.render_shell()

    def add_shortcuts(self):
        """Ctrl+1…9 — разделы меню, Ctrl+N — новая операция, Ctrl+F — поиск, Alt+←/→ — месяц, F5 — обновить."""
        def bind(keys, action):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.activated.connect(
                lambda: self.safe(action) if self.shell_ready and self.user and not self.spotlight.active else None)

        for index in range(9):
            bind(f'Ctrl+{index + 1}', lambda index=index: self.go_index(index))
        bind('Ctrl+N', lambda: None if self.route.startswith('admin_') else self.operation_form())
        bind('Ctrl+F', self.focus_search)
        bind('Alt+Left', lambda: self.click_control('previousMonth'))
        bind('Alt+Right', lambda: self.click_control('nextMonth'))
        bind('F5', self.refresh_screen)

    def nav_items(self):
        return ADMIN if self.route.startswith('admin_') and self.user['role'] == 'admin' else PERSONAL

    def go_index(self, index):
        items = self.nav_items()
        if index < len(items):
            self.go(items[index][0])

    def focus_search(self):
        shell = self.centralWidget()
        target = shell.findChild(QLineEdit, 'operationsSearch') or shell.findChild(QLineEdit, 'globalSearch')
        if target:
            target.setFocus(Qt.FocusReason.ShortcutFocusReason)
            target.selectAll()

    def click_control(self, name):
        control = self.centralWidget().findChild(QPushButton, name)
        if control and control.isVisible() and control.isEnabled():
            control.click()

    def refresh_screen(self):
        self.forget_screens()
        self.build_shell()
        self.notify('Обновляем данные…' if self.in_cloud else 'Данные обновлены.')

    def warning(self, message):
        QMessageBox.warning(self, 'MoneyTwin', str(message))

    def confirm(self, title, description, action='Подтвердить'):
        dialog = QMessageBox(QMessageBox.Icon.Question, title, description, parent=self)
        yes = dialog.addButton(action, QMessageBox.ButtonRole.AcceptRole)
        no = dialog.addButton('Отмена', QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(no)
        dialog.exec()
        return dialog.clickedButton() is yes

    def safe(self, action):
        try:
            return action()
        except UserError as error:
            self.warning(error)
            if self.user is not None and self.store.user_id is None:
                self.logout()
        except (psycopg.Error, OSError):
            logging.exception('MoneyTwin action failed')
            self.warning('Действие не выполнено. Проверьте соединение с PostgreSQL или доступ к файлу.')
        return None

    # --- Тема -------------------------------------------------------------------------------

    def toggle_theme(self):
        target = 'light' if self.theme_name == 'dark' else 'dark'
        snapshot = self.grab()
        self.held_scroll = self.scroll_position()
        if self.user:
            calm()
        if self.user and self.in_cloud:
            store = self.store
            self.cloud_request(lambda: store.set_theme(target),
                               lambda _result, error: error and self.notify('Тема изменена, но не сохранена в облаке.'))
        elif self.user:
            self.store.set_theme(target)
        self.theme_name = target
        self.apply_theme()
        if self.user:
            self.build_shell(reuse=True)
        elif self.shell is not None:
            self.shell.theme_button.deleteLater()
            self.shell.set_theme_button(self.theme_button(), corner=True)
        crossfade(self, snapshot)

    def saved_accent(self):
        """Акцентный цвет хранится на этом компьютере отдельно для каждого логина."""
        login = (self.user or {}).get('login')
        value = str(self.settings.value(f'accent/{login}', self.settings.value('accent/last', DEFAULT_ACCENT)))
        return value if value in ACCENTS else DEFAULT_ACCENT

    def set_accent(self, name):
        if name not in ACCENTS:
            return
        snapshot = self.grab()
        self.held_scroll = self.scroll_position()
        if self.user:
            calm()
        self.accent_name = name
        if self.user:
            self.settings.setValue(f"accent/{self.user['login']}", name)
        self.settings.setValue('accent/last', name)
        self.apply_theme()
        if self.user:
            self.build_shell(reuse=True)
        crossfade(self, snapshot)
        self.notify(f'Акцент: {ACCENTS[name][0].lower()}.')

    def set_theme_name(self, target):
        if target != self.theme_name:
            self.toggle_theme()

    def theme_button(self):
        dark = self.theme_name == 'dark'
        tip = 'Светлая тема' if dark else 'Тёмная тема'
        control = button('', lambda: self.safe(self.toggle_theme), 'icon', 'themeButton')
        control.setIcon(icon('sun' if dark else 'moon', self.colors['muted']))
        control.setToolTip(tip)
        control.setAccessibleName(tip)
        return control

    # --- Дата и курсы -----------------------------------------------------------------------

    def tick(self):
        """Держит интерфейс синхронным с системными часами: дата в шапке и смена суток."""
        now = date.today()
        if now != self.today:
            previous, self.today = self.today, now
            if self.month == previous.replace(day=1):
                self.month = now.replace(day=1)
            self.load_rates()
            if self.user:
                self.safe(self.build_shell)
                return
        self.set_text(self.date_label, today_text())

    @staticmethod
    def set_text(widget, text):
        try:
            if widget is not None:
                widget.setText(text)
        except RuntimeError:  # виджет уже удалён при перестройке окна
            pass

    def load_rates(self):
        try:
            self.rate_day, self.rates = self.store.rates()
        except psycopg.Error:
            logging.exception('Rates cache is unavailable')
        if self.rate_day != date.today():
            self.rate_loader.start()

    def refresh_rates(self):
        self.rates_manual = True
        self.rate_loader.start()
        self.notify('Запрашиваем курсы Национального банка РК…')

    def rates_loaded(self, day, rates):
        self.rate_day, self.rates = day, rates
        try:
            self.store.save_rates(day, rates)
        except psycopg.Error:
            logging.exception('Rates were not cached')
        self.update_rates_button()
        if getattr(self, 'rate_missing', False):  # валютный счёт не был оценён — пересчитать экран с новым курсом
            self.rate_missing = False
            self.build_shell()
        if self.rates_manual:
            self.notify(f'Курсы НБ РК обновлены на {day:%d.%m.%Y}.')
        self.rates_manual = False

    def rates_failed(self):
        if self.rates_manual:
            self.notify('Нет связи с nationalbank.kz. Показан последний сохранённый курс.')
        self.rates_manual = False
        self.update_rates_button()

    def rates_caption(self):
        if not self.rates:
            return 'Курсы недоступны'
        return '   '.join(f'{code} {rate_text(self.rates[code])}' for code in CODES[:3] if code in self.rates)

    def update_rates_button(self):
        if self.rates_button is None:
            return
        try:
            self.rates_button.setText(self.rates_caption())
            stale = '' if self.rate_day == date.today() else ' Сегодняшний курс ещё не загружен.'
            day = f' на {self.rate_day:%d.%m.%Y}' if self.rate_day else ''
            self.rates_button.setToolTip(f'Официальные курсы Национального банка РК{day}, ₸ за единицу.{stale}\n'
                                         'Нажмите, чтобы обновить.')
        except RuntimeError:
            self.rates_button = None

    def rates_widget(self):
        self.rates_button = button(self.rates_caption(), lambda: self.safe(self.refresh_rates), 'chip', 'ratesButton')
        self.rates_button.setIcon(icon('banknote', self.colors['muted']))
        self.update_rates_button()
        return self.rates_button

    # --- Вход -------------------------------------------------------------------------------

    def brand(self, subtitle, compact=False):
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        row = QHBoxLayout()
        row.setSpacing(8)
        if compact:  # узкое окно: только знак, по центру
            row.addStretch()
            row.addWidget(BrandMark(self.colors['accent']))
            row.addStretch()
            layout.addLayout(row)
            box.setToolTip(f'MoneyTwin · {subtitle}')
            return box
        row.addWidget(BrandMark(self.colors['accent']))
        row.addWidget(label('MoneyTwin', 'brand'))
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(label(subtitle, 'caption'))
        return box

    def show_login(self):
        self.statusBar().clearMessage()
        self.shell_ready = False
        self.rates_button = self.date_label = None
        online = self.in_cloud
        shell = Shell()
        center = QVBoxLayout(shell)
        center.setContentsMargins(28, 24, 28, 24)
        center.addStretch()
        panel, layout = card(padding=32)
        panel.setObjectName('authCard')
        panel.setFixedWidth(440)
        layout.setSpacing(12)
        layout.addWidget(self.brand('Твой финансовый двойник'))
        layout.addSpacing(8)
        layout.addWidget(label('Вход в MoneyTwin', 'title'))
        description = ('Облачная база MoneyTwin' if online else 'Демонстрационная база' if self.demo
                       else 'Личная база на этом компьютере')
        layout.addWidget(label(description, 'muted', True))
        caption = 'Логин' if online else 'Логин или почта'
        identity = field(name='login', placeholder=caption)
        identity.setAccessibleName(caption)
        identity.setMaxLength(32 if online else 200)
        password = field(name='password', placeholder='Пароль')
        password.setAccessibleName('Пароль')
        password.setMaxLength(128)
        password.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addWidget(identity)
        layout.addWidget(password)
        visibility = QCheckBox('Показать пароль')
        visibility.toggled.connect(lambda checked: password.setEchoMode(
            QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password))
        layout.addWidget(visibility)
        keep = QCheckBox('Запомнить меня на этом компьютере')
        keep.setObjectName('rememberMe')
        keep.setToolTip('Следующий запуск откроет MoneyTwin без пароля. «Выйти» отменяет запоминание.')
        if online and remember.available():
            layout.addWidget(keep)
        error = label('', 'error', True)
        error.setObjectName('loginError')
        layout.addWidget(error)

        def sign_in():
            if online:
                if not enter.isEnabled():
                    return
                enter.setEnabled(False)
                enter.setText('Входим…')
                error.setText('')
                store, login_text, password_text = self.store, identity.text(), password.text()
                keep_me = keep.isChecked() and remember.available()

                def signed_in(user, request_error):
                    if self.store is not store or self.user is not None:
                        return
                    if request_error:
                        try:
                            enter.setText('Войти')
                            enter.setEnabled(True)
                            error.setText(str(request_error))
                            shake(panel)
                        except RuntimeError:  # экран входа уже закрыт
                            pass
                        return
                    if keep_me:
                        remember.save(self.settings, store, user['login'])
                    else:
                        remember.forget(self.settings, store)
                    self.start_session(user)

                self.cloud_request(lambda: store.login(login_text, password_text, keep_me), signed_in)
                return
            try:
                self.authenticate(identity.text(), password.text())
            except UserError as exc:
                error.setText(str(exc))
                shake(panel)
            except psycopg.Error:
                logging.exception('Login connection failed')
                error.setText('Нет соединения с PostgreSQL.')
                shake(panel)

        enter = button('Войти', sign_in, 'primary', 'signIn')
        layout.addWidget(enter)
        if online:
            layout.addWidget(button('Создать аккаунт', lambda: self.safe(self.cloud_signup), name='signUp'))
        password.returnPressed.connect(sign_in)
        identity.returnPressed.connect(password.setFocus)
        links = QHBoxLayout()
        if online:
            links.addWidget(button('Активировать аккаунт', lambda: self.safe(self.activate_account), 'link', 'activateAccount'))
            links.addStretch()
            links.addWidget(button('Забыли пароль?', lambda: self.safe(self.recover_cloud_password), 'link', 'recoverCloud'))
        else:
            # Новые аккаунты создаются только в облаке; локальная база при первом запуске настраивает владельца.
            if not self.store.configured():
                links.addWidget(button('Настроить владельца базы', lambda: self.safe(self.registration), 'link', 'register'))
            links.addStretch()
            links.addWidget(button('Забыли пароль?', lambda: self.safe(self.recover_password), 'link'))
        layout.addLayout(links)
        if self.demo:
            demo_actions = QHBoxLayout()
            demo_actions.addWidget(button('Демо: Олжас', lambda: self.safe(lambda: self.authenticate('olzhas', DEMO_PASSWORD)), name='demoUser'))
            demo_actions.addWidget(button('Демо: Кайдар', lambda: self.safe(lambda: self.authenticate('kaidar', DEMO_PASSWORD)), name='demoAdmin'))
            layout.addLayout(demo_actions)
            back = 'Вход в облако' if self.cloud_available else 'Личная база'
            layout.addWidget(button(back, lambda: self.safe(lambda: self.switch_store(False)), 'link', 'leaveDemo'))
        elif self.demo_available:
            layout.addWidget(button('Открыть демонстрацию', lambda: self.safe(lambda: self.switch_store(True)), 'link', 'openDemo'))
        center.addWidget(panel, alignment=Qt.AlignmentFlag.AlignHCenter)
        center.addStretch()
        self.shell = shell
        self.setCentralWidget(shell)
        shell.set_theme_button(self.theme_button(), corner=True)
        identity.setFocus()
        rise_in([panel], distance=18, duration=420)

    def authenticate(self, identity, password):
        self.start_session(self.store.login(identity, password))

    def start_session(self, user):
        self.user = user
        forget_numbers()
        slide_current('nav', None)
        self.forget_screens()
        self.theme_name = self.user['theme']
        self.accent_name = self.saved_accent()
        self.apply_theme()
        self.op_filters = self.default_filters()
        self.today = date.today()
        self.month = self.today.replace(day=1)
        self.route = 'home'  # администратор тоже начинает со своих финансов, панель — по кнопке «Администрирование»
        self._prefetch_wanted = self.in_cloud
        if not self.maybe_onboard():
            self.build_shell()

    def switch_store(self, demo):
        replacement = self.store_factory(demo)
        self._cloud_token += 1
        self.store.close()
        self.store = replacement
        self.demo = demo
        self.month = date.today().replace(day=1)
        self.load_rates()
        self.show_login()

    def resume_remembered(self):
        """«Запомнить меня»: при запуске облака вход по сохранённому ключу сеанса, в фоне, пока виден экран входа.
        Сеанс закрыт или истёк — ключ забывается и остаётся обычный вход; нет сети — ключ остаётся до следующего запуска."""
        if not self.in_cloud or self.demo:
            return
        saved = remember.load(self.settings, self.store)
        if not saved:
            return
        store = self.store

        def resumed(profile, error):
            if self.store is not store or self.user is not None:
                return
            if isinstance(error, CloudSessionExpired):
                remember.forget(self.settings, store)
            if error:
                return
            self.start_session(profile)

        self.cloud_request(lambda: store.resume(saved['token']), resumed)

    def logout(self):
        self._cloud_token += 1
        self.forget_screens()
        if self.in_cloud:
            remember.forget(self.settings, self.store)  # «Выйти» — это и «забыть меня»
            store = self.store
            token, store._token = store._token, None
            store.user_id = None
            if token:
                def close_session():
                    store._token = token
                    store.logout()
                self.cloud_request(close_session, lambda *_: None)
        else:
            self.store.logout()
        self.user = None
        self.analytics_tab = 'overview'
        self.forecast_days = 60
        self.pivot_kind = 'expense'
        self.decision_tab = 'afford'
        self.decision_inputs = {}
        self.show_login()

    def registration(self):
        dialog = Form(self, 'Настройка владельца', 'Владелец этой базы получает права администратора.', 'Создать аккаунт')
        name = dialog.add('Имя', field())
        login = dialog.add('Логин', field(placeholder='Латинские буквы и цифры'))
        email = dialog.add('Электронная почта', field(placeholder='Необязательно'))
        password = dialog.add('Пароль', field())
        repeat = dialog.add('Повтор пароля', field())
        for control in (password, repeat):
            control.setEchoMode(QLineEdit.EchoMode.Password)
            control.setMaxLength(128)

        def save():
            if password.text() != repeat.text():
                raise UserError('Пароли не совпадают.')
            self.store.bootstrap_admin(name.text(), login.text(), password.text(), email.text())

        if dialog.run(save):
            self.authenticate(login.text(), password.text())

    def recover_password(self):
        if not mail_available():
            raise UserError('Восстановление по почте доступно после настройки SMTP.')
        request = Form(self, 'Восстановление доступа', 'Укажите почту, привязанную к аккаунту.', 'Отправить код')
        email = request.add('Электронная почта', field())
        if not request.run(lambda: self.store.request_reset(email.text(), send_reset)):
            return
        dialog = Form(self, 'Введите код из письма', 'Код действует 10 минут.', 'Изменить пароль')
        code = dialog.add('Код', field())
        code.setMaxLength(8)
        password = dialog.add('Новый пароль', field())
        repeat = dialog.add('Повтор пароля', field())
        for control in (password, repeat):
            control.setEchoMode(QLineEdit.EchoMode.Password)
            control.setMaxLength(128)

        def save():
            if password.text() != repeat.text():
                raise UserError('Пароли не совпадают.')
            self.store.reset_password(email.text(), code.text(), password.text())

        if dialog.run(save):
            self.notify('Пароль изменён. Войдите с новым паролем.')

    # --- Облачный вход ----------------------------------------------------------------------

    def activate_account(self):
        dialog = Form(self, 'Активация аккаунта', 'Введите логин и одноразовый код от администратора, затем придумайте пароль.',
                      'Активировать')
        login = dialog.add('Логин', field(name='activateLogin'))
        code = dialog.add('Код активации', field(name='activateCode'))
        password = dialog.add('Новый пароль', field(name='activatePassword'))
        repeat = dialog.add('Повтор пароля', field(name='activateRepeat'))
        login.setMaxLength(32)
        code.setMaxLength(100)
        for control in (code, password, repeat):
            control.setEchoMode(QLineEdit.EchoMode.Password)
        for control in (password, repeat):
            control.setMaxLength(128)
        profile = None

        def activate():
            nonlocal profile
            if password.text() != repeat.text():
                raise UserError('Пароли не совпадают.')
            profile = self.store.activate(login.text(), code.text(), password.text())

        if dialog.run(activate):
            self.start_session(profile)

    def ask_code(self, title, subtitle, action, confirm, resend=None, extra=()):
        """Окно для кода из письма. confirm(код) выполняет действие; resend() отправляет новый код.
        Возвращает (выполнено, результат confirm)."""
        dialog = Form(self, title, subtitle, action)
        code = dialog.add('Код из письма', field(name='mailCode', placeholder='6 цифр'))
        code.setMaxLength(12)
        for caption, control in extra:
            dialog.add(caption, control)
        if resend is not None:
            note = label('', 'caption', True)
            note.setObjectName('resendNote')

            def again():
                try:
                    resend()
                except UserError as error:
                    note.setText(str(error))
                else:
                    note.setText('Новый код отправлен. Предыдущий больше не действует.')

            dialog.layout.insertWidget(dialog.layout.count() - 1, note)
            dialog.layout.insertWidget(dialog.layout.count() - 1, button('Отправить код ещё раз', again, 'link', 'resendCode'),
                                       alignment=Qt.AlignmentFlag.AlignLeft)
        result = {}
        done = dialog.run(lambda: result.update(value=confirm(code.text())))
        return done, result.get('value')

    @staticmethod
    def password_fields(prefix):
        controls = [field(name=f'{prefix}Password', placeholder='Не меньше 8 символов'), field(name=f'{prefix}Repeat')]
        for control in controls:
            control.setEchoMode(QLineEdit.EchoMode.Password)
            control.setMaxLength(128)
        return controls

    def cloud_signup(self):
        dialog = Form(self, 'Регистрация в MoneyTwin',
                      'Аккаунт создаётся в облаке. На почту придёт код: без подтверждённой почты не восстановить пароль.',
                      'Получить код')
        name = dialog.add('Имя', field(name='signupName'))
        login = dialog.add('Логин', field(name='signupLogin', placeholder='Латинские буквы, цифры, . _ -'))
        email = dialog.add('Электронная почта', field(name='signupEmail'))
        password, repeat = self.password_fields('signup')
        dialog.add('Пароль', password)
        dialog.add('Повтор пароля', repeat)
        name.setMaxLength(100)
        login.setMaxLength(32)
        email.setMaxLength(200)

        def send():
            if password.text() != repeat.text():
                raise UserError('Пароли не совпадают.')
            self.store.signup_request(name.text(), login.text(), email.text(), password.text())

        if not dialog.run(send):
            return
        done, profile = self.ask_code('Подтвердите почту', f'Мы отправили 6-значный код на {email.text().strip()}. '
                                      'Он действует 15 минут. Если письма нет, проверьте папку «Спам».',
                                      'Создать аккаунт', lambda code: self.store.signup_confirm(email.text(), code), send)
        if done:
            self.start_session(profile)
            self.notify('Аккаунт создан, почта подтверждена.')

    def recover_cloud_password(self):
        request = Form(self, 'Восстановление доступа', 'Введите логин и почту, привязанную к аккаунту. На почту придёт код.',
                       'Получить код')
        login = request.add('Логин', field(name='recoveryLogin'))
        email = request.add('Электронная почта', field(name='recoveryEmail'))
        login.setMaxLength(32)
        email.setMaxLength(200)

        def send():
            self.store.reset_request(login.text(), email.text())

        if not request.run(send):
            return
        password, repeat = self.password_fields('recovery')

        def confirm(code):
            if password.text() != repeat.text():
                raise UserError('Пароли не совпадают.')
            self.store.reset_confirm(login.text(), email.text(), code, password.text())

        done, _ = self.ask_code('Новый пароль', 'Если логин и почта указаны верно и почта подтверждена, мы отправили код. '
                                'Проверьте и папку «Спам».', 'Сменить пароль', confirm, send,
                                [('Новый пароль', password), ('Повтор пароля', repeat)])
        if done:
            self.notify('Пароль изменён. Войдите с новым паролем.')

    def verify_email(self):
        self.store.email_code()
        done, _ = self.ask_code('Подтверждение почты', f"Мы отправили 6-значный код на {self.user['email']}. "
                                'Он действует 15 минут.', 'Подтвердить', self.store.confirm_email, self.store.email_code)
        if done:
            self.build_shell()
            self.notify('Почта подтверждена.')

    def show_one_time_code(self, title, description, code):
        dialog = Form(self, title, description, 'Готово')
        control = dialog.add('Код', field(code, 'oneTimeCode'))
        control.setReadOnly(True)
        control.selectAll()
        control.setFocus()
        dialog.run(lambda: None)

    # --- Каркас окна ------------------------------------------------------------------------

    def go(self, page):
        self.route = page
        self.build_shell(navigate=True)

    def nav_button(self, text, key, target, compact=False, hint=''):
        item = button('' if compact else text, lambda: self.safe(lambda: self.go(target)), 'nav', f'nav_{target}')
        active = target == self.route
        item.setProperty('current', active)
        item.setAccessibleName(text)
        item.setToolTip(f'{text}  ·  {hint}' if hint else text)
        if compact:
            item.setProperty('compact', True)
        item.setIcon(icon(key, self.colors['accent'] if active else self.colors['muted']))
        item.setIconSize(QSize(18, 18))
        return item

    def build_shell(self, reuse=False, navigate=False):
        if self.in_cloud:
            self.load_cloud_shell(reuse, navigate)
            return
        self.user = self.store.profile()
        self.render_shell()

    def load_cloud_shell(self, reuse=False, navigate=False):
        """Облако: все чтения экрана одним запросом в фоне, затем построение экрана из ответа.
        Переход в уже открытый раздел показывает его сразу по прежнему ответу, а свежие данные
        подменяют экран без анимации, только если что-то изменилось. После изменения данных
        (перестройка не из меню) прежние ответы забываются."""
        self._cloud_token += 1
        token, store = self._cloud_token, self.store
        calls = screen_plan(self.route, self.month, self.op_filters, self.analytics_tab, self.decision_tab)
        key = repr(calls)
        if not reuse and not navigate:
            self.forget_screens()

        def show(results):
            self._screens.pop(key, None)
            self._screens[key] = results
            while len(self._screens) > 24:
                self._screens.pop(next(iter(self._screens)))
            self.store = CloudView(store, results)
            try:
                self.user = self.store.profile()
                self.safe(self.render_shell)
            finally:
                self.store = store

        cached = self._screens.get(key)
        if reuse and cached is not None:
            show(cached)
            return
        if navigate and cached is not None:
            show(cached)

        def loaded(results, error):
            if token != self._cloud_token or self.store is not store or self.user is None:
                return
            if error:
                self.warning(error)
                if store.user_id is None or not self.shell_ready:
                    self.logout()
                return
            self.statusBar().clearMessage()
            if cached is not None and navigate:
                if results == cached:
                    return
                calm()
            show(results)
            if self._prefetch_wanted:
                self._prefetch_wanted = False
                QTimer.singleShot(300, self.prefetch_screens)

        if not (navigate and cached is not None):
            self.statusBar().showMessage('Загружаем данные из облака…')
        self.cloud_request(lambda: store.batch(calls), loaded)

    def forget_screens(self):
        self._screens.clear()
        self._screens_gen += 1

    def prefetch_screens(self):
        """После входа разделы меню подгружаются по одному в фоне, и первый переход в них тоже мгновенный."""
        if not self.in_cloud or self.user is None or self.route.startswith('admin_'):
            return
        store, generation = self.store, self._screens_gen
        plans = [calls for calls in (screen_plan(route, self.month, self.op_filters, self.analytics_tab, self.decision_tab)
                                     for route, _, _ in PERSONAL) if repr(calls) not in self._screens]

        def current():
            return self.store is store and self._screens_gen == generation and self.user is not None

        def next_plan():
            if not plans or not current():
                return
            calls = plans.pop(0)

            def done(results, error):
                if error is None and current():
                    self._screens.setdefault(repr(calls), results)
                    next_plan()

            self.cloud_request(lambda: store.batch(calls), done, quiet=True)

        next_plan()

    def render_shell(self):
        settle()
        admin_mode = self.route.startswith('admin_') and self.user['role'] == 'admin'
        if self.route.startswith('admin_') and not admin_mode:
            self.route = 'home'
        if not hasattr(self, f'page_{self.route}'):
            self.route = 'home'
        section, position = self.scroll_key(), self.scroll_position()
        self.held_scroll = None
        shell = Shell()
        columns = QHBoxLayout(shell)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(0)
        compact = self.compact = self.compact_nav()
        sidebar = QFrame()
        sidebar.setObjectName('sidebar')
        sidebar.setFixedWidth(72 if compact else 232)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(12 if compact else 16, 22, 12 if compact else 16, 20)
        side.setSpacing(4)
        side.addWidget(self.brand('Администрирование' if admin_mode else 'Твой финансовый двойник', compact))
        side.addSpacing(8)
        for index, (target, title, key) in enumerate(ADMIN if admin_mode else PERSONAL):
            if not admin_mode and target in NAV_GROUPS:
                if compact:
                    side.addSpacing(10)
                else:
                    side.addWidget(label(NAV_GROUPS[target], 'group'))
            side.addWidget(self.nav_button(title, key, target, compact, f'Ctrl+{index + 1}'))
        side.addStretch()
        if admin_mode:
            side.addWidget(self.nav_button('Мои финансы', 'wallet', 'home', compact))
        elif self.user['role'] == 'admin':
            side.addWidget(self.nav_button('Администрирование', 'shield-check', 'admin_home', compact))
        out = button('' if compact else 'Выйти', self.logout, 'nav', 'logout')
        out.setIcon(icon('log-out', self.colors['muted']))
        out.setIconSize(QSize(18, 18))
        out.setToolTip('Выйти')
        out.setAccessibleName('Выйти')
        if compact:
            out.setProperty('compact', True)
        side.addWidget(out)
        if self.demo and not compact:
            side.addSpacing(6)
            side.addWidget(label('Демо · все суммы вымышлены', 'caption', True))
        elif self.demo:
            mark = label('Демо', 'caption')
            mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
            mark.setToolTip('Демо · все суммы вымышлены')
            side.addWidget(mark)
        columns.addWidget(sidebar)
        area = QWidget()
        region = QVBoxLayout(area)
        region.setContentsMargins(0, 0, 0, 0)
        region.setSpacing(0)
        region.addWidget(self.header(admin_mode, shell))
        self.loading_line = LoadingLine(self.colors['accent'])
        region.addWidget(self.loading_line)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName('canvas')
        layout = QVBoxLayout(content)
        layout.setContentsMargins(24, 24, 24, 32)
        layout.setSpacing(16)
        getattr(self, f'page_{self.route}')(layout)
        layout.addStretch()
        scroll.setWidget(content)
        region.addWidget(scroll, 1)
        columns.addWidget(area, 1)
        self.shell = shell
        self.shell_ready = True
        self.setCentralWidget(shell)
        self.screen_area, self.screen_key = scroll, section
        keep_scroll(scroll, position)
        self.show_loading()
        self.animate_screen(layout, content, sidebar, admin_mode)

    def scroll_key(self):
        """Раздел вместе с вкладкой: вкладка «Аналитики» или «Решений» — другое содержимое и открывается сверху."""
        tab = {'analytics': self.analytics_tab, 'decisions': self.decision_tab}.get(self.route)
        return self.user['login'], self.route, tab

    def scroll_position(self):
        """Место прокрутки, если перестраивается тот же раздел (тема, акцент, «Оплачено», правка записи). Иначе 0."""
        if not self.shell_ready or self.screen_area is None or self.screen_key != self.scroll_key():
            return 0
        if self.held_scroll is not None:  # новые стили сбрасывают прокрутку ещё до перестройки
            return self.held_scroll
        try:
            return self.screen_area.verticalScrollBar().value()
        except RuntimeError:  # прежний экран уже удалён
            return 0

    def animate_screen(self, layout, content, sidebar, admin_mode):
        """Появление экрана: карточки по очереди, суммы досчитывают, подсветка меню и вкладок переезжает."""
        rise_in(layout_blocks(layout))
        for index, amount in enumerate(w for w in content.findChildren(QLabel) if w.property('role') == 'money'):
            count_up(amount, f"{self.route}:{amount.objectName() or index}")
        current = next((b for b in sidebar.findChildren(QPushButton) if b.property('variant') == 'nav' and b.property('current')), None)
        slide_current('nav_admin' if admin_mode else 'nav', current)
        tabs = [b for b in content.findChildren(QPushButton) if b.property('variant') == 'tab' and b.property('current')]
        for index, tab in enumerate(tabs):
            slide_current(f'tab:{self.route}:{index}', tab)

    def header(self, admin_mode, shell):
        box = QFrame()
        box.setObjectName('header')
        box.setFixedHeight(64)
        row = QHBoxLayout(box)
        row.setContentsMargins(24, 10, 24, 10)
        row.setSpacing(10)
        if admin_mode:
            row.addWidget(label('Управление MoneyTwin', 'muted'))
        else:
            search = field(name='globalSearch', placeholder='Поиск по операциям, категориям, целям…')
            search.setMaximumWidth(380)
            search.setAccessibleName('Глобальный поиск')
            search.addAction(icon('search', self.colors['muted']), QLineEdit.ActionPosition.LeadingPosition)
            search.returnPressed.connect(lambda: self.safe(lambda: self.global_search(search.text())))
            row.addWidget(search, 1)
        row.addStretch()
        self.date_label = label(today_text(), 'muted')
        self.date_label.setObjectName('todayLabel')
        row.addWidget(self.date_label)
        row.addWidget(self.rates_widget())
        theme = self.theme_button()
        shell.set_theme_button(theme)
        row.addWidget(theme)
        if not admin_mode:
            bell = button('', lambda: self.safe(self.notifications), 'icon', 'notifications')
            bell.setIcon(icon('bell', self.colors['muted']))
            bell.setToolTip('Лимиты и ближайшие платежи')
            bell.setAccessibleName('Уведомления')
            row.addWidget(bell)
        profile = button(f'{self.short_name()}  ▾', name='profileMenu')
        profile.setIcon(icon('user-round', self.colors['accent']))
        menu = QMenu(profile)
        menu.addAction('Профиль', lambda: self.safe(lambda: self.go('profile')))
        menu.addAction('Знакомство с MoneyTwin', lambda: self.safe(self.open_guidance))
        if self.user['role'] == 'admin':
            menu.addAction('Администрирование', lambda: self.safe(lambda: self.go('admin_home')))
        menu.addAction('Выйти', self.logout)
        profile.setMenu(menu)
        row.addWidget(profile)
        return box

    def short_name(self):
        if self.demo and self.user['login'] in ('olzhas', 'kaidar'):
            return self.user['name'].split()[-1]
        return self.user['name'].split()[0]

    def screen_title(self, layout, heading, subtitle, *controls):
        """Заголовок экрана. Если кнопок больше трёх, они переносятся во вторую строку: переключатель месяца слева,
        действия справа, — иначе подзаголовок сжимается в столбик, а в узком окне кнопки уходят за край."""
        row = QHBoxLayout()
        row.setSpacing(10)
        column = QVBoxLayout()
        column.setSpacing(4)
        title = label(heading, 'title')
        title.setObjectName('screenTitle')
        column.addWidget(title)
        if subtitle:
            column.addWidget(label(subtitle, 'muted', True))
        row.addLayout(column, 1)
        wide = len(controls) > 3
        for control in () if wide else controls:
            row.addWidget(control, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(row)
        if wide:
            tools = QHBoxLayout()
            tools.setSpacing(8)
            tools.addWidget(controls[0])
            tools.addStretch()
            for control in controls[1:]:
                tools.addWidget(control)
            layout.addLayout(tools)

    def month_picker(self, on_change=None):
        """Переключатель месяца: стрелки, календарь и возврат к текущему месяцу."""
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        name = RU.standaloneMonthName(self.month.month)
        selector = button(f'{name[:1].upper()}{name[1:]} {self.month.year}', name='monthPicker')
        selector.setIcon(icon('calendar', self.colors['accent']))
        selector.setAccessibleName('Месяц')
        selector.setToolTip('Откройте календарь или листайте месяцы стрелками')
        selector.setMinimumWidth(158)
        popup = QMenu(selector)
        calendar = QCalendarWidget()
        calendar.setSelectedDate(qdate(self.month) if self.month != date.today().replace(day=1) else QDate.currentDate())
        tune_calendar(calendar, self.colors)
        holder = QWidgetAction(popup)
        holder.setDefaultWidget(calendar)
        popup.addAction(holder)
        selector.setMenu(popup)

        def picked(value):
            popup.close()
            apply(value.toPython().replace(day=1))

        calendar.clicked.connect(picked)
        calendar.activated.connect(picked)

        def apply(month):
            if month != self.month:
                self.month = month
                self.safe(on_change or self.build_shell)

        def arrow(name, delta, tip):
            item = button('', lambda: apply(shift_month(self.month, delta)), 'icon', name)
            item.setIcon(icon('chevron-left' if delta < 0 else 'chevron-right', self.colors['muted']))
            item.setToolTip(tip)
            item.setAccessibleName(tip)
            return item

        row.addWidget(arrow('previousMonth', -1, 'Предыдущий месяц'))
        row.addWidget(selector)
        row.addWidget(arrow('nextMonth', 1, 'Следующий месяц'))
        current = date.today().replace(day=1)
        if self.month != current:
            row.addWidget(button('Текущий месяц', lambda: apply(current), 'chip', 'currentMonth'))
        return box

    def closeEvent(self, event):
        self.clock.stop()
        saved = remember.load(self.settings, self.store) if self.in_cloud else None
        if saved and saved['token'] == self.store._token:
            self.store.clear_session()  # запомненный сеанс не закрывается в облаке при выходе из программы
        self.store.close()
        super().closeEvent(event)


class BrandMark(QWidget):
    def __init__(self, color):
        super().__init__()
        self.color = QColor(color)
        self.setFixedSize(23, 25)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self.color)
            painter.drawRoundedRect(2, 6, 7, 15, 3, 3)
            painter.drawRoundedRect(12, 3, 7, 18, 3, 3)
