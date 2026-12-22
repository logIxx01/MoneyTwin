"""ИИ-помощник на бесплатном Gemini API (только облако): советник с вопросами о своих финансах, согласие пользователя,
план для цели и подбор категорий в «Быстром вводе» и «Входящих». Ключ Gemini хранится в облачной функции, в Google уходят
только обезличенные данные — см. server/ai.js."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from .finance import UserError, money
from .widgets import Form, TypingDots, button, card, field, icon, label, rise_in, scroll_smoothly

CONSENT = ('ИИ-помощник работает на бесплатном Gemini API от Google. По условиям бесплатного уровня Google может использовать '
           'отправленные данные для улучшения своих продуктов, и их могут читать сотрудники Google.\n\n'
           'MoneyTwin отправляет только обезличенные данные: суммы, категории, даты, типы счетов и цели. Имя, логин, почта, '
           'названия счетов и комментарии к переводам людям не отправляются, длинные номера скрываются. '
           'Не пишите в вопросах личные данные.\n\nВключить ИИ-помощника?')
EXAMPLES = ['Сколько я потратил в этом месяце и на что больше всего?', 'Сравни этот месяц с прошлым',
            'Успею накопить на цель к сроку?', 'Где я могу сократить расходы?']


class AssistantPages:
    ai_history = None
    ai_busy = False

    # --- Согласие ------------------------------------------------------------------------------

    def ai_enabled(self):
        return bool(self.in_cloud and self.user and self.user.get('ai_enabled'))

    def ai_consent(self, then=None):
        if not self.in_cloud:
            raise UserError('ИИ-помощник работает только в облачном режиме.')
        if not self.confirm('ИИ-помощник', CONSENT, 'Включить'):
            return False
        state = self.store.ai_settings(True)
        self.user['ai_enabled'] = bool(state.get('enabled'))
        self.notify('ИИ-помощник включён.' if state.get('configured') else
                    'ИИ-помощник включён, но ключ Gemini в облаке ещё не задан — сообщите администратору.')
        if then:
            then()
        else:
            self.build_shell()
        return True

    def ai_disable(self):
        self.store.ai_settings(False)
        self.user['ai_enabled'] = False
        self.build_shell()
        self.notify('ИИ-помощник выключен: данные в Google больше не отправляются.')

    def ai_profile_card(self):
        enabled = self.in_cloud and self.ai_enabled()
        box, panel = self.settings_card('ИИ-помощник', 'sparkles',
                                        'Только в облаке' if not self.in_cloud else 'Включён' if enabled else 'Выключен', enabled)
        if not self.in_cloud:
            panel.addWidget(label('Работает в облачном режиме: советник по вашим финансам, план для цели, подбор категорий и '
                                  'разбор сообщений Telegram на обычном языке.', 'caption', True))
            panel.addStretch()
            return box
        row = QHBoxLayout()
        row.addStretch()
        if enabled:
            row.addWidget(button('Выключить', lambda: self.safe(self.ai_disable), name='aiDisable'))
        else:
            row.addWidget(button('Включить', lambda: self.safe(self.ai_consent), 'primary', 'aiEnable'))
        panel.addWidget(label('Советник отвечает на вопросы о ваших финансах по данным MoneyTwin, составляет план для цели, '
                              'подбирает категории и разбирает сообщения Telegram вида «такси 2400 и кофе 1200». '
                              'Модель — бесплатный Gemini от Google; имя, почта, названия счетов и комментарии к переводам '
                              'людям не отправляются.', 'caption', True))
        panel.addStretch()
        panel.addLayout(row)
        return box

    # --- Советник ------------------------------------------------------------------------------

    def page_assistant(self, layout):
        self.screen_title(layout, 'ИИ-советник', 'Вопросы о ваших финансах: ответ по данным MoneyTwin')
        if not self.in_cloud:
            box, panel = card('Работает в облачном режиме', padding=16)
            panel.addWidget(label('Ключ ИИ хранится в облаке MoneyTwin, поэтому советник доступен после входа в облачную базу.',
                                  'muted', True))
            layout.addWidget(box)
            return
        if not self.ai_enabled():
            box, panel = card('Включите ИИ-помощника', padding=16)
            panel.addWidget(label(CONSENT.rsplit('\n\n', 1)[0], 'muted', True))
            row = QHBoxLayout()
            row.addWidget(button('Включить', lambda: self.safe(self.ai_consent), 'primary', 'aiEnablePage'))
            row.addStretch()
            panel.addLayout(row)
            layout.addWidget(box)
            return
        if self.ai_history is None:
            self.ai_history = []
        box, panel = card(padding=16)
        self.card_header(panel, 'Разговор', button('Новый разговор', lambda: self.safe(self.ai_reset), 'link', 'aiReset'))
        self.ai_scroll = QScrollArea()
        self.ai_scroll.setWidgetResizable(True)
        self.ai_scroll.setMinimumHeight(340)
        self.ai_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        holder.setObjectName('canvas')
        self.ai_list = QVBoxLayout(holder)
        self.ai_list.setContentsMargins(4, 4, 12, 4)
        self.ai_list.setSpacing(10)
        self.ai_list.addStretch()
        self.ai_scroll.setWidget(holder)
        panel.addWidget(self.ai_scroll, 1)
        if not self.ai_history:
            self.ai_bubble('model', 'Здравствуйте! Спросите о своих доходах, расходах, целях или платежах — я посмотрю данные '
                                    'MoneyTwin и отвечу. Например, «на что ушло больше всего в этом месяце?».')
        for turn in self.ai_history:
            self.ai_bubble(turn['role'], turn['text'])
        chips = QHBoxLayout()
        chips.setSpacing(6)
        for example in EXAMPLES:
            chips.addWidget(button(example, lambda *_, text=example: self.safe(lambda: self.ask_ai(text)), 'chip'))
        chips.addStretch()
        panel.addLayout(chips)
        row = QHBoxLayout()
        self.ai_input = field(name='aiQuestion', placeholder='Спросите о своих финансах…')
        self.ai_input.setMaxLength(1000)
        self.ai_input.returnPressed.connect(lambda: self.safe(lambda: self.ask_ai(self.ai_input.text())))
        row.addWidget(self.ai_input, 1)
        self.ai_send = button('Спросить', lambda: self.safe(lambda: self.ask_ai(self.ai_input.text())), 'primary', 'aiSend')
        self.ai_send.setIcon(icon('sparkles', self.colors['on_action']))
        row.addWidget(self.ai_send)
        panel.addLayout(row)
        panel.addWidget(label('Ответы ИИ могут ошибаться: суммы сверяйте в разделах программы. Это не инвестиционная консультация.',
                              'caption', True))
        layout.addWidget(box)
        QTimer.singleShot(0, self.ai_scroll_down)

    def ai_bubble(self, role, text, name=None, typing=False, appear=False):
        frame = QFrame()
        frame.setObjectName(name or f'aiBubble_{role}')
        mine = role == 'user'
        frame.setStyleSheet(f"QFrame#{frame.objectName()} {{ background:{self.colors['active' if mine else 'raised']}; "
                            f"border:1px solid {self.colors['border']}; border-radius:14px; }}")
        inner = QVBoxLayout(frame)
        inner.setContentsMargins(14, 10, 14, 10)
        body = QLabel(text)
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.setObjectName('aiText')
        if typing:  # ИИ ещё отвечает: подпись и бегущие точки
            line = QHBoxLayout()
            line.setSpacing(8)
            line.addWidget(body)
            line.addWidget(TypingDots(self.colors['muted']), 0, Qt.AlignmentFlag.AlignVCenter)
            line.addStretch()
            inner.addLayout(line)
        else:
            inner.addWidget(body)
        row = QHBoxLayout()
        if mine:
            row.addStretch(1)
            row.addWidget(frame, 4)
        else:
            row.addWidget(frame, 4)
            row.addStretch(1)
        self.ai_list.insertLayout(self.ai_list.count() - 1, row)
        if appear:
            rise_in([frame], distance=10, duration=300)
        return frame

    def ai_scroll_down(self, smooth=False):
        try:
            bar = self.ai_scroll.verticalScrollBar()
            scroll_smoothly(bar) if smooth else bar.setValue(bar.maximum())
        except (AttributeError, RuntimeError):
            pass

    def ai_reset(self):
        self.ai_history = []
        self.build_shell(reuse=True)

    def ask_ai(self, question):
        question = (question or '').strip()
        if not question or self.ai_busy:
            return
        history = list(self.ai_history or [])
        self.ai_history = history + [{'role': 'user', 'text': question}]
        self.ai_bubble('user', question, appear=True)
        thinking = self.ai_bubble('model', 'Смотрю ваши данные', 'aiThinking', typing=True, appear=True)
        self.ai_input.clear()
        self.ai_send.setEnabled(False)
        self.ai_busy = True
        QTimer.singleShot(0, lambda: self.ai_scroll_down(True))
        store = self.store

        def done(result, error):
            self.ai_busy = False
            try:
                thinking.deleteLater()
                self.ai_send.setEnabled(True)
            except RuntimeError:  # пользователь ушёл со страницы
                pass
            if error:
                self.ai_history = history  # неотвеченный вопрос не попадает в историю
                text = f'Не получилось: {error}'
            else:
                text = result['answer']
                self.ai_history = self.ai_history + [{'role': 'model', 'text': text}]
            try:
                self.ai_bubble('model', text, 'aiError' if error else None, appear=True)
                QTimer.singleShot(0, lambda: self.ai_scroll_down(True))
            except RuntimeError:
                pass

        self.cloud_request(lambda: store.ai_chat(question, history), done)

    # --- План для цели -------------------------------------------------------------------------

    def ai_goal_plan(self, goal):
        if not self.ai_enabled() and not self.ai_consent(then=lambda: None):
            return
        store = self.store
        self.statusBar().showMessage('ИИ составляет план…')

        def done(result, error):
            self.statusBar().clearMessage()
            if error:
                self.warning(error)
                return
            facts = result['facts']
            dialog = Form(self, f"План: {goal['name']}", 'Цифры посчитал MoneyTwin, выводы и советы — ИИ.', 'Готово')
            for caption, value in [('Осталось накопить', money(round(facts['need'] * 100))),
                                   ('До срока', f"{facts['months_left']} мес."),
                                   ('Нужно откладывать', f"{money(round(facts['required_monthly'] * 100))} в месяц"),
                                   ('В среднем остаётся', f"{money(round(facts['average_left'] * 100))} в месяц"),
                                   ('Свободно сейчас', money(round(facts['free'] * 100)))]:
                dialog.add(caption, label(value, 'heading'))
            dialog.fields.addRow(label('Вывод', 'muted'), label(result['verdict'] or '—', None, True))
            if result['tips']:
                dialog.fields.addRow(label('Советы', 'muted'), label('\n'.join('• ' + tip for tip in result['tips']), None, True))
            dialog.setMinimumWidth(560)
            dialog.run(lambda: None)

        self.cloud_request(lambda: store.ai_goal_plan(goal['id']), done)

    # --- Подбор категорий в «Быстром вводе» и «Входящих» ---------------------------------------

    def ai_fill_categories(self, dialog):
        """Строки без подходящей категории получают предложение ИИ; пользователь проверяет и сохраняет сам."""
        from .quick_entry import CATEGORY, KIND, MEMO  # здесь, чтобы не было циклического импорта
        if not self.ai_enabled() and not self.ai_consent(then=lambda: None):
            return 0
        rows, items = [], []
        for row in range(dialog.table.rowCount()):
            memo = dialog.text(row, MEMO).strip()
            kind = 'income' if dialog.text(row, KIND).strip().casefold().startswith('д') else 'expense'
            category = dialog.text(row, CATEGORY).strip()
            if memo and category not in dialog.categories[kind]:
                rows.append(row)
                items.append({'memo': memo, 'kind': kind})
        if not items:
            raise UserError('У всех строк с комментарием уже есть категория.')
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            found = self.store.ai_categories(items)
        finally:
            QApplication.restoreOverrideCursor()
        dialog.table.blockSignals(True)
        for hit in found:
            dialog.table.item(rows[hit['index']], CATEGORY).setText(hit['category'])
        dialog.table.blockSignals(False)
        if dialog.validate():
            dialog.table.blockSignals(True)  # подсказка тоже вызывает itemChanged, а с ним — новую проверку
            for hit in found:
                dialog.table.item(rows[hit['index']], CATEGORY).setToolTip('Предложено ИИ — проверьте')
            dialog.table.blockSignals(False)
            dialog.status.setText(f"ИИ подобрал категории: {len(found)} из {len(items)}. Проверьте их перед сохранением. "
                                  + dialog.status.text())
        return len(found)
