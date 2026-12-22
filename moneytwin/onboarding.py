"""Знакомство с MoneyTwin для нового пользователя: приветствие, настройка первого счёта, тур по главной
с подсветкой (Spotlight), чек-лист на главной и подсказки в сложных разделах.

Состояние хранится на этом компьютере (QSettings), отдельно для каждого логина и базы — облачной, личной
и демонстрационной: `onboarding/<база>/<логин>` = done | skipped | existing, `checklist/…` = hidden,
`hints/…` — закрытые подсказки через запятую. Финансовые записи знакомство не трогает, кроме тех,
что пользователь сам вводит; деморежим открывает отдельную демобазу."""
import logging
from functools import partial

import psycopg
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from .demo import DEMO_PASSWORD
from .finance import ACCOUNT_KINDS, CURRENCIES, UserError, minor, money
from .widgets import FlipCard, ProgressBar, Shell, button, card, combo, field, icon, label, rise_in

INNER = 536  # ширина содержимого карточки знакомства (600 − поля 2 × 32)

# Подсказки в сложных разделах: ключ → (заголовок, текст).
HINTS = {
    'goals': ('Как работают цели', 'Кнопка «Отложить» переводит деньги со счёта в цель: общий баланс не меняется, '
              'а свободных денег становится меньше. «Снять» возвращает деньги на счёт. Срок цели помогает понять, '
              'сколько откладывать в месяц.'),
    'payments': ('Как читать прогноз', 'Линия показывает, сколько свободных денег останется в каждый день. Красные точки — '
                 'платежи, зелёные — поступления. Если остаток уходит ниже нуля, сверху появится предупреждение о кассовом '
                 'разрыве. Наведите курсор на линию, чтобы увидеть остаток дня.'),
    'budget': ('Лимиты по категориям', 'Задайте лимит на месяц для категории — полоса покажет, сколько уже потрачено. '
               'При превышении сумма станет красной, а колокольчик в шапке напомнит об этом.'),
    'pivot': ('Как читать сводную', 'Строки — категории, столбцы — месяцы, цвет ячейки — величина суммы. Отметка у суммы '
              'значит, что она отличается от обычного уровня больше чем на 20 % и 1 000 ₸. Двойной щелчок по сумме '
              'открывает операции этой категории за месяц.'),
    'decisions': ('Как пользоваться калькуляторами', 'Расчёт обновляется сразу при вводе и берёт ваши остатки, платежи и цели. '
                  'Это оценка для сравнения вариантов, а не банковское предложение. Начните с «Могу ли я купить?»: '
                  'введите цену и день покупки.'),
    'family': ('Что видит семья', 'Участники видят только счета с отметкой «Видно семье» и операции по ним, и только для '
               'чтения. Отметка ставится у счёта в «Профиле». Общие лимиты на месяц может задать любой участник.'),
}


class OnboardingPages:
    # --- Состояние ----------------------------------------------------------------------------

    def onboarding_key(self, kind):
        base = 'demo' if self.demo else 'cloud' if self.in_cloud else 'local'
        return f"{kind}/{base}/{self.user['login']}"

    def onboarding_state(self):
        return str(self.settings.value(self.onboarding_key('onboarding'), '') or '')

    def set_onboarding_state(self, state):
        self.settings.setValue(self.onboarding_key('onboarding'), state)
        self.settings.sync()

    @staticmethod
    def is_fresh(accounts, goals):
        """Новый пользователь: на счетах ни остатков, ни движений, целей нет."""
        return not goals and all(not a['opening_minor'] and not a['balance'] for a in accounts)

    def maybe_onboard(self):
        """После входа: новому пользователю — приветствие. Решение запоминается, повторно оно не проверяется."""
        if self.demo or self.onboarding_state():
            return False
        if self.in_cloud:
            store, user = self.store, self.user

            def checked(result, error):
                # Пока шёл запрос, главная могла загрузиться и заменить словарь профиля новым (load_cloud_shell),
                # поэтому тот же ли это вход, проверяется по id, а не по объекту: иначе знакомство после
                # регистрации в облаке молча не открывалось.
                if error or self.store is not store or not self.user or self.user['id'] != user['id']:
                    return
                if self.is_fresh(*result):
                    self.show_onboarding()
                else:
                    self.set_onboarding_state('existing')

            self.cloud_request(lambda: (store.accounts(), store.goals()), checked, quiet=True)
            return False
        if self.is_fresh(self.store.accounts(), self.store.goals()):
            self.show_onboarding()
            return True
        self.set_onboarding_state('existing')
        return False

    # --- Экраны знакомства ----------------------------------------------------------------------

    def show_onboarding(self, step=0):
        """Приветствие (step=0) и настройка счёта (step=1), дальше — тур. Загрузки облака для прежнего экрана отменяются."""
        self.spotlight.stop()
        self._cloud_token += 1
        self.shell_ready = False
        self.onboarding_step = step
        self.statusBar().clearMessage()
        shell = Shell()
        root = QVBoxLayout(shell)
        root.setContentsMargins(0, 0, 0, 0)
        area = QScrollArea()  # в окне 1080×690 длинный шаг прокручивается, а не обрезается
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        canvas = QWidget()
        canvas.setObjectName('canvas')
        area.setWidget(canvas)
        root.addWidget(area)
        outer = QVBoxLayout(canvas)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.addStretch()
        panel, layout = card(padding=32)
        panel.setObjectName('onboardingCard')
        panel.setProperty('step', step)
        panel.setFixedWidth(600)
        layout.setSpacing(12)
        error = label('', 'error', True)
        error.setObjectName('onboardingError')
        [self.welcome_step, self.account_step][step](layout, error)
        outer.addWidget(panel, alignment=Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch()
        self.shell = shell
        self.setCentralWidget(shell)
        shell.set_theme_button(self.theme_button(), corner=True)
        rise_in([panel], distance=18, duration=360)

    def step_header(self, layout, title, text):
        top = QHBoxLayout()
        top.addWidget(label('Настройка', 'caption'))
        top.addStretch()
        top.addWidget(button('Пропустить знакомство', lambda: self.safe(self.skip_onboarding), 'link', 'onboardSkip'))
        layout.addLayout(top)
        heading = label(title, 'title')
        heading.setObjectName('onboardingTitle')
        layout.addWidget(heading)
        layout.addWidget(self.wrapped(text, 'muted'))

    def step_buttons(self, layout, error, back, forward, forward_text, later_text=None):
        layout.addWidget(error)
        row = QHBoxLayout()
        if back is not None:
            row.addWidget(button('Назад', lambda: self.safe(lambda: self.show_onboarding(back)), name='onboardBack'))
        row.addStretch()
        if later_text:
            row.addWidget(button(later_text, lambda: self.safe(self.start_tour), 'link', 'onboardLater'))

        def go_on():
            try:
                forward()
            except UserError as exc:
                error.setText(str(exc))
            except psycopg.Error:
                logging.exception('Onboarding step was not saved')
                error.setText('Сохранение не выполнено. Проверьте соединение с базой.')

        row.addWidget(button(forward_text, go_on, 'primary', 'onboardNext'))
        layout.addLayout(row)

    def feature_row(self, layout, icon_name, title, text):
        row = QHBoxLayout()
        row.setSpacing(12)
        mark = QLabel()
        mark.setObjectName('emptyIcon')
        mark.setFixedSize(40, 40)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setPixmap(icon(icon_name, self.colors['accent']).pixmap(QSize(20, 20)))
        row.addWidget(mark, alignment=Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.setSpacing(2)
        column.addWidget(label(title, 'heading'))
        note = label(text, 'muted', True)
        note.setFixedWidth(INNER - 52)
        note.setMinimumHeight(note.heightForWidth(INNER - 52))
        column.addWidget(note)
        row.addLayout(column, 1)
        layout.addLayout(row)

    @staticmethod
    def field_rows(layout, rows):
        """Поля по два в строке, подпись над полем. Высота поля берётся после применения стиля:
        иначе подписи наезжают на поля с внутренними отступами из QSS."""
        for pair in rows:
            row = QHBoxLayout()
            row.setSpacing(12)
            for caption, control in pair:
                column = QVBoxLayout()
                column.setSpacing(4)
                column.addWidget(label(caption, 'muted') if isinstance(caption, str) else caption)
                control.ensurePolished()
                control.setMinimumHeight(control.sizeHint().height())
                column.addWidget(control)
                row.addLayout(column, 1)
            layout.addLayout(row)
            layout.addSpacing(4)

    @staticmethod
    def wrapped(text, role):
        """Многострочная подпись известной ширины: высота считается сразу, без обрезки последней строки."""
        widget = label(text, role, True)
        widget.setFixedWidth(INNER)
        widget.setMinimumHeight(widget.heightForWidth(INNER))
        return widget

    def welcome_step(self, layout, error):
        layout.addWidget(self.brand('Твой финансовый двойник'))
        layout.addSpacing(6)
        heading = label(f"Добро пожаловать, {self.user['name'].split()[0]}!", 'title')
        heading.setObjectName('onboardingTitle')
        layout.addWidget(heading)
        layout.addWidget(self.wrapped('MoneyTwin помогает видеть, сколько денег свободно сейчас и сколько останется через '
                                      'месяц. Укажите первый счёт, а дальше покажем главное прямо на экране.', 'muted'))
        layout.addSpacing(4)
        self.feature_row(layout, 'wallet', 'Счета и операции', 'Остатки на картах и наличных, доходы и расходы по категориям.')
        self.feature_row(layout, 'target', 'Цели', 'Отпуск, ноутбук, подушка безопасности — сколько откладывать в месяц.')
        self.feature_row(layout, 'calendar', 'Прогноз', 'Регулярные платежи и остаток свободных денег на 30–90 дней вперёд.')
        layout.addSpacing(6)
        layout.addWidget(error)
        row = QHBoxLayout()
        if self.demo_available and not self.demo:
            demo = button('Посмотреть демо', lambda: self.safe(self.open_demo_from_onboarding), name='onboardDemo')
            demo.setToolTip('Отдельная база с вымышленными данными. Ваши записи она не затрагивает.')
            row.addWidget(demo)
        row.addStretch()
        row.addWidget(button('Пропустить', lambda: self.safe(self.skip_onboarding), 'link', 'onboardSkip'))
        row.addWidget(button('Начать настройку', lambda: self.safe(lambda: self.show_onboarding(1)), 'primary', 'onboardStart'))
        layout.addLayout(row)

    def account_step(self, layout, error):
        self.step_header(layout, 'Ваш первый счёт', 'Укажите, где лежат деньги и сколько на счёте сейчас. '
                         'С этого остатка MoneyTwin начнёт считать баланс.')
        accounts = self.store.accounts()
        main = next((a for a in accounts if a['kind'] == 'bank'), accounts[0] if accounts else None)
        cash = next((a for a in accounts if a['kind'] == 'cash' and a is not main and a['currency'] == 'KZT'), None)
        name = field(main['name'] if main else 'Основная карта', 'onboardAccountName')
        kind = combo([(v, k) for k, v in ACCOUNT_KINDS.items()], main['kind'] if main else 'bank')
        kind.setObjectName('onboardAccountKind')
        currency = combo([(f'{title} ({code})', code) for code, (title, _) in CURRENCIES.items()],
                         main['currency'] if main else 'KZT')
        currency.setObjectName('onboardCurrency')
        amount = field(money(main['opening_minor'], currency=False) if main and main['opening_minor'] else '',
                       'onboardOpening', '0')
        amount_label = label('', 'muted')
        note = label('', 'caption', True)
        note.setFixedWidth(INNER)

        def currency_changed():
            code = currency.currentData()
            amount_label.setText(f'Сколько на счёте сейчас, {CURRENCIES[code][1]}')
            note.setText('Итоги MoneyTwin считает в тенге. Валютный счёт пересчитывается по курсу Нацбанка РК; '
                         'цели и регулярные платежи ведутся по счетам в тенге.' if code != 'KZT' else
                         'Итоги и отчёты — в тенге. Счета в долларах, евро, рублях и юанях можно добавить позже в «Профиле».')
            note.setMinimumHeight(note.heightForWidth(INNER))

        currency.currentIndexChanged.connect(lambda _: currency_changed())
        currency_changed()
        rows = [(('Название', name), ('Где хранятся деньги', kind)), (('Валюта', currency), (amount_label, amount))]
        cash_amount = None
        if cash:
            cash_amount = field(money(cash['opening_minor'], currency=False) if cash['opening_minor'] else '',
                                'onboardCash', '0')
            rows.append(((f"«{cash['name']}», ₸ — если есть", cash_amount), ('', QWidget())))
        self.field_rows(layout, rows[:2])
        layout.addWidget(note)
        layout.addSpacing(4)
        if cash:
            self.field_rows(layout, rows[2:])

        def save():
            opening = minor(amount.text() or '0', zero=True)
            if main:
                self.store.save_account(name.text(), kind.currentData(), opening, main['id'], currency.currentData(), main['shared'])
            else:
                self.store.save_account(name.text(), kind.currentData(), opening, None, currency.currentData())
            if cash_amount is not None:
                self.store.save_account(cash['name'], cash['kind'], minor(cash_amount.text() or '0', zero=True),
                                        cash['id'], 'KZT', cash['shared'])
            self.forget_screens()
            self.start_tour()

        self.step_buttons(layout, error, 0, save, 'Сохранить и дальше', 'Пропустить шаг')
        name.setFocus()

    # --- Тур с подсветкой ------------------------------------------------------------------------

    def tour_steps(self):
        """Места на главной и в меню, которые показывает знакомство. Чего нет на экране, то пропускается."""
        def flip():
            self.centralWidget().findChild(FlipCard, 'balanceCard').flip()

        return [
            {'targets': ['balanceCard'], 'title': 'Общий баланс', 'click': flip,
             'text': 'Все ваши деньги: на счетах и в целях. Щёлкните по карточке — она перевернётся и покажет, сколько '
                     'свободно и на каких счетах лежит.'},
            {'targets': ['incomeValueCard', 'expenseValueCard'], 'title': 'Доходы и расходы за месяц',
             'text': 'Считаются по вашим записям. Когда накопится прошлый месяц, здесь появится сравнение с ним.'},
            {'targets': ['addOperation'], 'title': 'Запишите операцию', 'action': ('Записать сейчас', self.tour_action(self.operation_form)),
             'text': 'Отсюда добавляется доход или расход: сумма, категория, счёт. Быстрее — сочетанием Ctrl+N.'},
            {'targets': ['flowCard', 'categoriesCard'], 'title': 'Куда уходят деньги',
             'text': 'Слева — доходы и расходы по неделям, справа — на какие категории вы тратите больше всего.'},
            {'targets': ['nav_operations'], 'side': 'right', 'title': 'Операции',
             'text': 'Все записи с поиском и фильтрами. Здесь же загрузка выписки Kaspi и быстрый ввод таблицей, как в Excel.'},
            {'targets': ['nav_goals'], 'side': 'right', 'title': 'Цели',
             'action': ('Создать цель', self.tour_action(self.goal_form)),
             'text': 'Отпуск, ноутбук, подушка безопасности. Отложенное не смешивается со свободными деньгами, а MoneyTwin '
                     'считает, сколько откладывать в месяц.'},
            {'targets': ['nav_payments'], 'side': 'right', 'title': 'Платежи и прогноз',
             'action': ('Добавить платёж', self.tour_action(self.recurring_form)),
             'text': 'Добавьте аренду, связь, кредит и зарплату — график покажет остаток на 30–90 дней вперёд и заранее '
                     'предупредит, если денег не хватит.'},
            {'targets': ['nav_analytics', 'nav_decisions'], 'side': 'right', 'title': 'Аналитика и решения',
             'text': 'Аналитика сравнивает месяцы, следит за лимитами и собирает отчёт PDF. «Решения» подскажут, хватит '
                     'ли денег на покупку, какая цель важнее и что выгоднее — кредит или накопления.'},
            {'targets': ['firstSteps'], 'title': 'Первые шаги',
             'text': 'Короткий список того, с чего начать. Выполненное отмечается само, а список можно скрыть.'},
            {'targets': ['profileMenu'], 'title': 'Профиль и помощь',
             'text': 'Счета, оформление и резервная копия — в «Профиле». В этом же меню можно пройти знакомство ещё раз.'},
        ]

    def tour_action(self, action):
        return lambda: self.safe(action)

    def start_tour(self):
        """Тур идёт по главной: открывает её, если нужно, и ждёт, пока экран загрузится из облака."""
        self.onboarding_step = None
        if self.route != 'home' or not self.shell_ready:
            self.route = 'home'
            self.build_shell(navigate=True)
        self.spotlight.start(self.tour_steps())

    def open_guidance(self):
        """«Знакомство» из меню, «Профиля» и чек-листа: кто пропустил настройку, начинает с приветствия, остальные — с тура."""
        if not self.demo and self.onboarding_state() not in ('done', 'existing'):
            self.show_onboarding(0)
        else:
            self.start_tour()

    def tour_finished(self, done):
        if self.demo:
            self.notify('Это демо: все суммы вымышлены. Вернуться к своей базе — «Выйти», затем «Личная база».')
            return
        state = self.onboarding_state()
        if done or state not in ('done', 'existing'):
            self.set_onboarding_state('done' if done else 'skipped')
            self.build_shell(reuse=True)  # отметка в чек-листе
        self.notify('Готово! Повторить знакомство можно в меню под вашим именем.' if done else
                    'Вернуться к знакомству можно в «Профиле» или в меню под вашим именем.')

    # --- Завершение, пропуск, демо --------------------------------------------------------------

    def leave_onboarding(self, state, message):
        self.set_onboarding_state(state)
        self.route = 'home'
        self.forget_screens()
        self.build_shell()
        self.notify(message)

    def skip_onboarding(self):
        state = self.onboarding_state()
        self.leave_onboarding('done' if state == 'done' else 'skipped',
                              'Вернуться к знакомству можно в «Профиле» или в меню под вашим именем.')

    def open_demo_from_onboarding(self):
        """Демо — отдельная база с вымышленными данными. Своя база не меняется; знакомство предложим при следующем входе."""
        if self.in_cloud:
            self.logout()
        else:
            self.store.logout()
            self.user = None
        self.switch_store(True)
        self.authenticate('olzhas', DEMO_PASSWORD)
        self.start_tour()

    # --- Чек-лист на главной -------------------------------------------------------------------

    def checklist_items(self, accounts, records, goals, recurring):
        return [
            ('Указать остатки счетов', any(a['opening_minor'] or a['balance'] for a in accounts),
             lambda: self.go('profile'), 'checkAccounts'),
            ('Записать первую операцию', bool(records) or any(a['balance'] != a['opening_minor'] for a in accounts),
             self.operation_form, 'checkOperation'),
            ('Поставить цель', bool(goals), self.goal_form, 'checkGoal'),
            ('Добавить регулярный платёж для прогноза', bool(recurring), self.recurring_form, 'checkRecurring'),
            ('Пройти знакомство с MoneyTwin', self.onboarding_state() in ('done', 'existing'),
             self.open_guidance, 'checkTour'),
        ]

    def first_steps(self, layout, accounts, records, goals, recurring):
        """Небольшой чек-лист первых действий. Скрывается кнопкой или сам, когда всё сделано."""
        if self.demo or self.settings.value(self.onboarding_key('checklist')) == 'hidden':
            return
        items = self.checklist_items(accounts, records, goals, recurring)
        done = sum(1 for _, ready, _, _ in items if ready)
        if done == len(items):
            return
        panel, box = card(padding=16)
        panel.setObjectName('firstSteps')
        top = QHBoxLayout()
        top.addWidget(label('Первые шаги', 'heading'))
        count = label(f'{done} из {len(items)}', 'pill')
        count.setObjectName('checklistCount')
        top.addWidget(count)
        top.addStretch()
        top.addWidget(button('Скрыть', lambda: self.safe(self.hide_checklist), 'link', 'checklistHide'))
        box.addLayout(top)
        box.addWidget(ProgressBar(done * 1000 // len(items)))
        box.setSpacing(4)
        for text, ready, action, name in items:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(10)
            mark = QLabel()
            mark.setFixedSize(20, 20)
            mark.setPixmap(icon('circle-check' if ready else 'circle',
                                self.colors['good'] if ready else self.colors['control']).pixmap(QSize(20, 20)))
            row.addWidget(mark)
            caption = label(text, 'muted' if ready else None)
            if ready:
                font = caption.font()
                font.setStrikeOut(True)
                caption.setFont(font)
            row.addWidget(caption, 1)
            if not ready:
                go = button('Сделать', partial(self.safe, action), 'link', name)
                go.setStyleSheet('padding:4px 8px;')
                row.addWidget(go)
            holder = QWidget()
            holder.setMinimumHeight(30)
            holder.setObjectName(name + ('Done' if ready else ''))
            holder.setLayout(row)
            box.addWidget(holder)
        layout.addWidget(panel)

    def hide_checklist(self):
        self.settings.setValue(self.onboarding_key('checklist'), 'hidden')
        self.build_shell(reuse=True)
        self.notify('Чек-лист скрыт. Вернуть его можно в «Профиле» → «Знакомство».')

    # --- Подсказки в разделах -------------------------------------------------------------------

    def hidden_hints(self):
        value = self.settings.value(self.onboarding_key('hints'), '') or ''
        return set(str(value).split(',')) - {''}

    def section_hint(self, layout, key):
        """Подсказка над содержимым сложного раздела. «Понятно» закрывает её для этого логина на этом компьютере."""
        if key not in HINTS or key in self.hidden_hints():
            return
        title, text = HINTS[key]
        box = QFrame()
        box.setProperty('notice', True)
        box.setObjectName(f'hint_{key}')
        row = QHBoxLayout(box)
        row.setContentsMargins(14, 12, 10, 12)
        row.setSpacing(12)
        mark = QLabel()
        mark.setFixedSize(20, 20)
        mark.setPixmap(icon('lightbulb', self.colors['accent']).pixmap(QSize(20, 20)))
        row.addWidget(mark, alignment=Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.setSpacing(2)
        column.addWidget(label(title, 'heading'))
        column.addWidget(label(text, 'muted', True))
        row.addLayout(column, 1)
        close = button('Понятно', lambda: self.safe(lambda: self.dismiss_hint(key)), 'link', f'hintClose_{key}')
        row.addWidget(close, alignment=Qt.AlignmentFlag.AlignTop)
        layout.addWidget(box)

    def dismiss_hint(self, key):
        self.settings.setValue(self.onboarding_key('hints'), ','.join(sorted(self.hidden_hints() | {key})))
        box = self.centralWidget().findChild(QFrame, f'hint_{key}')
        if box is not None:
            box.hide()
            box.deleteLater()

    def reset_guidance(self):
        """«Показать подсказки снова»: подсказки и чек-лист возвращаются."""
        self.settings.remove(self.onboarding_key('hints'))
        self.settings.remove(self.onboarding_key('checklist'))
        self.build_shell(reuse=True)
        self.notify('Подсказки и чек-лист снова показываются.')

    def guidance_card(self):
        """Карточка «Знакомство» в «Профиле»."""
        widget, box = self.settings_card('Знакомство', 'lightbulb')
        row = QHBoxLayout()
        row.addWidget(label('Пройдите знакомство заново или верните подсказки в разделах и чек-лист на главной.',
                            'caption', True), 1)
        row.addWidget(button('Пройти знакомство', lambda: self.safe(self.open_guidance), name='restartTour'))
        row.addWidget(button('Показать подсказки снова', lambda: self.safe(self.reset_guidance), name='resetHints'))
        box.addLayout(row)
        return widget
