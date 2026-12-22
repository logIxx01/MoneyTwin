from collections import defaultdict
import json
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QProgressBar, QVBoxLayout, QWidget)

from .finance import (ACCURACY_START, WEEKS, forecast_accuracy, forecast_margin, ACCOUNT_KINDS, CADENCES, GOAL_KINDS, KINDS, OP_KINDS, ROLES, UserError, budget_status, cash_forecast,
                      export_operations, export_pivot, month_review, pivot_table, shift_month, goal_status, linear_forecast, minor, money, next_due, per_month, record_number,
                      signed_minor, week_totals, amount_text, rate_text, CURRENCIES, from_tenge, need_rate, to_tenge)
from .backup import TITLES, adapt_categories, counts, make_backup, read_backup, write_backup
from .cloud import CloudView
from .importer import StatementDialog, reconcile_text
from .mail import mail_available, send_mail
from .quick_entry import QuickEntryDialog
from .report import period_title, report_data, report_plan, write_report
from .statement import read_kaspi
from .theme import ACCENTS, palette
from .widgets import (BalanceChart, CategoryBars, DateField, FlipCard, FlowChart, Form, ProgressBar, ProgressRing, avatar, button, card, combo, empty_state, field,
                      fill_table, icon, label, selection, table)


OP_HEADERS = ['№', 'Дата', 'Тип', 'Категория или цель', 'Счёт', 'Комментарий', 'Сумма']


def signed_value(operation):
    return signed_minor(operation['kind'], operation['amount_minor'])


def plural(count, one, few, many):
    """Русская форма слова для числа: 1 перевод, 2 перевода, 5 переводов, 11 переводов."""
    if count % 10 == 1 and count % 100 != 11:
        return one
    return few if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14 else many


def account_option(account):
    """Счёт в списке формы: название и свободный остаток в его валюте."""
    return f"{account['name']} · свободно {money(account['balance'], code=account['currency'])}"


def operation_rows(operations):
    return [(o['id'], [(str(record_number(o)).rjust(3, '0'), abs(o['id'])), (o['happened_on'].strftime('%d.%m.%Y'), o['happened_on']),
                      OP_KINDS[o['kind']], o['category'], o['account'], o['memo'],
                      (amount_text(o), signed_value(o))]) for o in operations]


def rough(value):
    """Прогноз показывается в целых тенге: копейки в нём не точны."""
    return money(round(value / 100) * 100)


def progress(value, maximum):
    return ProgressBar(max(0, min(value * 1000 // maximum, 1000)))


# «к ноябрю», «в ноябре»: названия месяцев для подписей сравнения.
MONTH_DATIVE = ['январю', 'февралю', 'марту', 'апрелю', 'маю', 'июню', 'июлю', 'августу', 'сентябрю', 'октябрю', 'ноябрю', 'декабрю']
MONTH_LOCATIVE = ['январе', 'феврале', 'марте', 'апреле', 'мае', 'июне', 'июле', 'августе', 'сентябре', 'октябре', 'ноябре', 'декабре']


def month_trend(current, previous, kind, month, today=None):
    """Сравнение с прошлым месяцем для карточек доходов и расходов: (подпись, тон) или None.
    Текущий месяц ещё идёт, сравнивать его в процентах с целым прошлым месяцем нечестно — тогда показывается
    сумма прошлого месяца для ориентира. Для завершённого месяца — изменение в процентах; рост расходов красный."""
    if not previous:
        return None
    before = month.replace(day=1)
    before = date(before.year - (before.month == 1), (before.month - 2) % 12 + 1, 1)
    if month.replace(day=1) == (today or date.today()).replace(day=1):
        value = money(previous if kind == 'income' else -previous)
        return f'В {MONTH_LOCATIVE[before.month - 1]} {value}', None
    change = (current - previous) * 100 / previous
    if abs(change) < 0.5:
        return f'Как в {MONTH_LOCATIVE[before.month - 1]}', None
    higher = change > 0
    tone = ('danger' if higher else 'good') if kind == 'expense' else ('good' if higher else 'danger')
    return f"{'↑' if higher else '↓'} {abs(change):.0f} % к {MONTH_DATIVE[before.month - 1]}", tone


def goal_state(goal, today):
    """Состояние цели для её карточки: (подпись, тон). Прошедший срок виден сразу, в последний месяц счёт идёт на дни."""
    if goal['saved_minor'] >= goal['target_minor']:
        return 'Достигнута', 'good'
    days = (goal['due_on'] - today).days
    if days < 0:
        return 'Срок прошёл', 'danger'
    if not days:
        return 'Срок сегодня', 'danger'
    if days <= 31:
        return f"Ещё {days} {plural(days, 'день', 'дня', 'дней')}", ''
    months = (goal['due_on'].year - today.year) * 12 + goal['due_on'].month - today.month
    return f"Ещё {months} {plural(months, 'месяц', 'месяца', 'месяцев')}", ''


MONTH_SHORT = ['янв', 'фев', 'мар', 'апр', 'мая', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек']


def due_state(due, today):
    """Срок платежа словами: (подпись, тон). Просроченный и сегодняшний видны сразу."""
    days = (due - today).days
    if days < 0:
        return f"Просрочен на {-days} {plural(-days, 'день', 'дня', 'дней')}", 'danger'
    if days < 2:
        return ('Сегодня', 'danger') if not days else ('Завтра', '')
    return f"Через {days} {plural(days, 'день', 'дня', 'дней')}", ''


def whole_up(value):
    """Взнос вверх до целого тенге: копейки в плане накоплений только мешают."""
    return (value + 99) // 100 * 100


class FinancePages:
    # --- Общие блоки ------------------------------------------------------------------------

    def metric_card(self, title, value, detail='', tone=None, name=None, trend=None):
        """Карточка с суммой. Ноль показывается без цвета: красный «0 ₸» выглядит как ошибка.
        trend — (подпись, тон) сравнения с прошлым месяцем, заменяет подпись detail."""
        widget, box = card(padding=16)
        box.setSpacing(6)
        box.addWidget(self.metric_head(title))
        amount = label(value, 'money')
        if name:
            widget.setObjectName(name + 'Card')
            amount.setObjectName(name)
        if tone and str(value).lstrip('+−') != '0 ₸':
            amount.setStyleSheet(f"color:{self.colors[tone]};")
        box.addWidget(amount)
        if trend:
            detail, trend_tone = trend
        if detail:
            caption = label(detail, 'trend' if trend else 'caption', True)
            if trend and trend_tone:
                caption.setProperty('tone', trend_tone)
            if name:
                caption.setObjectName(name + 'Detail')
            box.addWidget(caption)
        box.addStretch()  # соседняя карточка может быть выше: строки остаются наверху, а не расползаются
        return widget, box

    @staticmethod
    def metric_head(title, *controls):
        """Верхняя строка карточки одной высоты у всех карточек ряда — со значком, кнопкой или без них."""
        head = QWidget()
        head.setFixedHeight(24)
        row = QHBoxLayout(head)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(label(title, 'muted'))
        row.addStretch()
        for control in controls:
            row.addWidget(control)
        return head

    def previous_totals(self):
        """Доходы и расходы прошлого месяца для сравнения на карточках."""
        rows = self.store.monthly_totals(self.month, 1)
        return rows[0] if rows else {'income': 0, 'expense': 0}

    def balance_card(self, summary, note):
        """«Общий баланс» на главной: щелчок плавно переворачивает карточку на «Свободный баланс» с разбивкой по счетам."""
        def side(title, value, name, lines):
            widget = QWidget()
            box = QVBoxLayout(widget)
            box.setContentsMargins(16, 16, 16, 16)
            box.setSpacing(6)
            mark = QLabel()
            mark.setPixmap(icon('refresh-cw', self.colors['muted']).pixmap(14, 14))
            box.addWidget(self.metric_head(title, mark))
            amount = label(value, 'money')
            amount.setObjectName(name)
            box.addWidget(amount)
            for i, line in enumerate(lines):
                caption = label(line, 'caption', True)
                if i == 0:
                    caption.setObjectName(name + 'Detail')
                box.addWidget(caption)
            box.addStretch()
            return widget

        accounts = self.store.accounts()
        rows = []
        for account in accounts:
            if account['currency'] == 'KZT':
                rows.append(f"{account['name']} — {money(account['balance'])}")
            else:
                rate = (self.rates or {}).get(account['currency'])
                own = money(account['balance'], code=account['currency'])
                rows.append(f"{account['name']} — {own}" + (f" ≈ {money(round(to_tenge(account['balance'], rate), -2))}" if rate else ''))
        extra = len(rows) - 3
        shown = rows[:3] + ([f'и ещё {extra} {plural(extra, "счёт", "счёта", "счетов")}'] if extra > 0 else [])
        front = side('Общий баланс', money(summary['balance']), 'balanceValue', [note])
        back = side('Свободный баланс', money(summary['free']), 'freeValue',
                    ['\n'.join(shown) or 'Счетов пока нет',
                     f"Без {money(summary['in_goals'])}, отложенных в цели"])
        flip = FlipCard(front, back, self.balance_free, 'balanceCard')
        flip.setToolTip('Нажмите, чтобы переключить общий и свободный баланс')
        flip.setAccessibleName('Общий баланс: нажмите, чтобы показать свободный')
        flip.flipped.connect(lambda free: setattr(self, 'balance_free', free))
        return flip

    def metric_row(self, layout, specs):
        row = QHBoxLayout()
        row.setSpacing(16)
        for spec in specs:
            widget, _ = self.metric_card(*spec)
            row.addWidget(widget, 1)
        layout.addLayout(row)

    def card_header(self, panel, title, *controls):
        top = QHBoxLayout()
        top.addWidget(label(title, 'heading'))
        top.addStretch()
        for control in controls:
            top.addWidget(control)
        panel.addLayout(top)

    def tint_amounts(self, view, operations, column=6):
        """Сумма дохода — зелёная со знаком «+», расхода — красная со знаком «−»; переводы и цели без цвета."""
        for i, operation in enumerate(operations):
            tone = {'income': 'good', 'expense': 'danger'}.get(operation['kind'])
            if tone and view.item(i, column) is not None:
                view.item(i, column).setForeground(QColor(self.colors[tone]))

    def charts(self, layout, operations):
        incomes, expenses, categories = week_totals(operations)
        row = QHBoxLayout()
        row.setSpacing(16)
        graph, g = card(padding=16)
        graph.setObjectName('flowCard')
        legend = []
        for caption, color in [('Доходы', self.colors['accent']), ('Расходы', self.colors['chart_other'])]:
            mark = label('●')
            mark.setStyleSheet(f'color:{color};')
            legend.extend([mark, label(caption, 'caption')])
        self.card_header(g, 'Доходы и расходы по неделям', *legend)
        g.addWidget(FlowChart(self.colors, WEEKS, [incomes, expenses]), 1)
        row.addWidget(graph, 6)
        donut, d = card(padding=16)
        donut.setObjectName('categoriesCard')
        self.card_header(d, 'Категории расходов')
        d.addWidget(CategoryBars(self.colors, categories.items()), 1)
        row.addWidget(donut, 4)
        layout.addLayout(row)

    # --- Главная ----------------------------------------------------------------------------

    def page_home(self, layout):
        summary = self.store.summary(self.month)
        records = self.store.operations(self.month)
        goals = self.store.goals()
        self.screen_title(layout, f'Привет, {self.short_name()}!', 'Ваши финансы под контролем', self.month_picker(),
                          button('+  Добавить операцию', lambda: self.safe(self.operation_form), 'primary', 'addOperation'))
        if not self.demo:
            self.first_steps(layout, self.store.accounts(), records, goals, self.store.recurring())
        top = QHBoxLayout()
        top.setSpacing(16)
        note = f"Свободно {money(summary['free'])} · в целях {money(summary['in_goals'])}"
        if summary.get('foreign'):
            note += f" · в валюте ≈ {money(sum(row['value'] for row in summary['foreign']))}"
        if summary.get('missing'):
            note += f" · без курса: {', '.join(summary['missing'])}"
        self.rate_missing = bool(summary.get('missing'))
        top.addWidget(self.balance_card(summary, note), 1)
        before = self.previous_totals()
        specs = [
            ('Доходы', money(summary['income'], signed=True), 'За выбранный месяц', 'good', 'incomeValue',
             month_trend(summary['income'], before['income'], 'income', self.month)),
            ('Расходы', money(-summary['expense']), 'За выбранный месяц', 'danger', 'expenseValue',
             month_trend(summary['expense'], before['expense'], 'expense', self.month)),
        ]
        for spec in specs:
            widget, _ = self.metric_card(*spec)
            top.addWidget(widget, 1)
        goal, panel = card(padding=16)
        goal.setObjectName('homeGoalCard')
        panel.setSpacing(6)
        next_goal = next((g for g in goals if g['saved_minor'] < g['target_minor']), None)
        if next_goal:
            move = button('Отложить', lambda: self.safe(lambda: self.goal_move_form(next_goal)), 'link', 'homeGoalMove')
            move.setStyleSheet('padding:0 8px;')
            move.setFixedHeight(24)
            panel.addWidget(self.metric_head('Ближайшая цель', move))
            name = label(next_goal['name'], 'heading')
            name.setObjectName('homeGoalName')
            sample = label('0', 'money')  # строка цели той же высоты, что суммы в соседних карточках
            sample.ensurePolished()
            name.setFixedHeight(sample.sizeHint().height())
            panel.addWidget(name)
            panel.addWidget(label(f"{money(next_goal['saved_minor'], currency=False)} / {money(next_goal['target_minor'])}", 'caption'))
            panel.addWidget(progress(next_goal['saved_minor'], next_goal['target_minor']))
        else:
            panel.addWidget(self.metric_head('Ближайшая цель'))
            create = button('Создать цель', lambda: self.safe(self.goal_form), 'link')
            create.setStyleSheet('padding:6px 0;')
            panel.addWidget(create, alignment=Qt.AlignmentFlag.AlignLeft)
        panel.addStretch()
        top.addWidget(goal, 1)
        layout.addLayout(top)
        self.charts(layout, records)
        recent, r = card(padding=16)
        self.card_header(r, 'Последние операции', button('Все операции  →', lambda: self.safe(lambda: self.go('operations')), 'link'))
        if records:
            t = table(OP_HEADERS, operation_rows(records[:5]), name='recentOperations', right=(6,), stretch=5)
            self.tint_amounts(t, records[:5])
            t.setFixedHeight(38 * min(5, len(records)) + 46)
            r.addWidget(t)
        else:
            r.addWidget(label('За выбранный месяц операций пока нет.', 'muted'))
        layout.addWidget(recent)

    def shown_operations(self):
        f = self.op_filters
        return self.store.operations(None if f['all_time'] else self.month, f['kind'], f['category_id'], f['account_id'], f['query'])

    def page_operations(self, layout):
        self.screen_title(layout, 'Операции', 'Доходы, расходы, переводы между счетами и в цели', self.month_picker(),
                          button('Быстрый ввод', lambda: self.safe(self.quick_entry), name='quickEntry'),
                          button('Импорт выписки', lambda: self.safe(self.import_statement), name='importKaspi'),
                          button('Перевод', lambda: self.safe(self.transfer_form), name='addTransfer'),
                          button('Отложить на цель', lambda: self.safe(self.goal_move_form), name='addGoalMove'),
                          button('+  Добавить', lambda: self.safe(self.operation_form), 'primary', 'addOperation'))
        panel, body = card(padding=16)
        body.setSpacing(12)
        search = field(self.op_filters['query'], 'operationsSearch', 'Поиск по комментарию, категории, цели или счёту')
        search.setAccessibleName('Поиск операций')
        search.addAction(icon('search', self.colors['muted']), QLineEdit.ActionPosition.LeadingPosition)
        type_filter = combo([('Все типы', None), *[(title, kind) for kind, title in OP_KINDS.items()]], self.op_filters['kind'])
        cat_filter = combo([('Все категории', None), *[(r['name'], r['id']) for r in self.store.categories(active_only=False)]], self.op_filters['category_id'])
        acc_filter = combo([('Все счета', None), *[(r['name'], r['id']) for r in self.store.accounts()]], self.op_filters['account_id'])
        period = combo([('Выбранный месяц', False), ('За всё время', True)], self.op_filters['all_time'])
        type_filter.setAccessibleName('Тип операции')
        cat_filter.setAccessibleName('Категория')
        acc_filter.setAccessibleName('Счёт')
        filters = QHBoxLayout()
        filters.setSpacing(8)
        filters.addWidget(search, 2)
        for item in (type_filter, cat_filter, acc_filter, period):
            filters.addWidget(item, 1)
        body.addLayout(filters)
        totals = label('', 'muted', True)
        totals.setObjectName('operationsSummary')
        actions = QHBoxLayout()
        actions.addWidget(button('Сбросить фильтры', lambda: self.safe(self.reset_filters), 'link'))
        actions.addStretch()
        waiting = self.store.inbox_count()  # черновики с телефона: Telegram-бот и форма по Wi-Fi
        actions.addWidget(button(f'Входящие с телефона · {waiting}' if waiting else 'Входящие с телефона',
                                 lambda: self.safe(self.open_inbox), 'accent' if waiting else None, 'openInbox'))
        actions.addWidget(button('Отчёт и экспорт', lambda: self.safe(lambda: self.report_preview(self.shown_operations())),
                                 name='previewReport'))
        actions.addWidget(button('Отправить отчёт', lambda: self.safe(lambda: self.email_report(self.shown_operations()))))
        body.addLayout(actions)
        body.addWidget(totals)
        view = table(OP_HEADERS, [], select=True, name='operationsTable', right=(6,), stretch=5)
        # Ctrl или Shift + щелчок выделяют несколько строк для «Изменить выбранные».
        view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        view.setMinimumHeight(380)
        body.addWidget(view)
        name = MONTH_LOCATIVE[self.month.month - 1]
        empty = empty_state(self.colors, 'wallet', f'В {name} {self.month.year} операций нет',
                            'Запишите доход или расход, вставьте строки из Excel в «Быстрый ввод» или загрузите выписку Kaspi.',
                            button('+  Добавить операцию', lambda: self.safe(self.operation_form), 'primary', 'emptyAdd'),
                            button('Быстрый ввод', lambda: self.safe(self.quick_entry), name='emptyQuick'))
        empty.setObjectName('operationsEmpty')
        nothing = empty_state(self.colors, 'search', 'Ничего не найдено', 'Измените условия поиска или сбросьте фильтры.',
                              button('Сбросить фильтры', lambda: self.safe(self.reset_filters), name='emptyReset'))
        nothing.setObjectName('operationsNothing')
        body.addWidget(empty)
        body.addWidget(nothing)
        row = QHBoxLayout()
        row.addStretch()

        def current():
            picked = selection(view)
            selected = next((r for r in self.shown_operations() if r['id'] == picked), None)
            if selected is None:
                raise UserError('Обновите список и выберите операцию.')
            return selected

        def chosen():
            ids = {view.item(index.row(), 0).data(Qt.ItemDataRole.UserRole) for index in view.selectionModel().selectedRows()}
            return [r for r in self.shown_operations() if r['id'] in ids]

        bulk = button('Изменить выбранные', lambda: self.safe(lambda: self.bulk_form(chosen())), name='bulkEdit')
        bulk.setVisible(False)
        detail = button('Подробнее', lambda: self.safe(lambda: self.operation_details(current())))
        change = button('Изменить', lambda: self.safe(lambda: self.edit_record(current())))
        remove = button('Удалить', lambda: self.safe(lambda: self.remove_operation(current())), 'danger')
        hint = label('Ctrl или Shift + щелчок — выделить несколько строк', 'caption')
        row.insertWidget(0, hint)
        for item in (bulk, detail, change, remove):
            row.addWidget(item)
            item.setEnabled(False)

        def selected_changed():
            count = len(view.selectionModel().selectedRows())
            for item in (detail, change, remove):
                item.setEnabled(count == 1)
            bulk.setVisible(count > 1)
            bulk.setEnabled(count > 1)
            bulk.setText(f'Изменить выбранные ({count})')

        view.itemSelectionChanged.connect(selected_changed)
        view.cellDoubleClicked.connect(lambda *_: self.safe(lambda: self.operation_details(current())))
        body.addLayout(row)
        layout.addWidget(panel)

        def refresh():
            self.op_filters.update(query=search.text(), kind=type_filter.currentData(), category_id=cat_filter.currentData(),
                                   account_id=acc_filter.currentData(), all_time=period.currentData())
            rows = self.shown_operations()
            fill_table(view, operation_rows(rows), (6,))
            self.tint_amounts(view, rows)
            view.horizontalHeader().setSortIndicator(1, Qt.SortOrder.DescendingOrder)
            view.setSortingEnabled(True)
            filtered = bool(search.text().strip() or type_filter.currentData() or cat_filter.currentData()
                            or acc_filter.currentData() or period.currentData())
            view.setVisible(bool(rows))
            empty.setVisible(not rows and not filtered)
            nothing.setVisible(not rows and filtered)
            for item in (hint, detail, change, remove):
                item.setVisible(bool(rows))
            inc = sum(o['amount_minor'] for o in rows if o['kind'] == 'income')
            exp = sum(o['amount_minor'] for o in rows if o['kind'] == 'expense')
            saved = sum(o['amount_minor'] if o['kind'] == 'to_goal' else -o['amount_minor'] for o in rows if o['kind'] in GOAL_KINDS)
            moved = sum(o['amount_minor'] for o in rows if o['kind'] == 'transfer')
            totals.setText(f'Найдено: {len(rows)}  ·  Доходы {money(inc, signed=True)}  ·  Расходы {money(-exp)}'
                           f'  ·  В цели {money(saved, signed=True)}  ·  Переводы между счетами {money(moved)}')

        search.textChanged.connect(lambda _: self.safe(refresh))
        for item in (type_filter, cat_filter, acc_filter, period):
            item.currentIndexChanged.connect(lambda _: self.safe(refresh))
        refresh()

    def bulk_form(self, records):
        eligible = [r for r in records if r['kind'] in KINDS]
        if not eligible:
            raise UserError('Среди выбранных нет доходов и расходов. Переводы и операции целей изменяются по одной.')
        kinds = {r['kind'] for r in eligible}
        skipped = len(records) - len(eligible)
        total = sum(signed_minor(r['kind'], r['amount_minor']) for r in eligible)
        note = f'Будет изменено записей: {len(eligible)} на сумму {money(total, signed=True)}.'
        if skipped:
            note += f' Переводы и операции целей ({skipped}) не изменятся.'
        form = Form(self, 'Изменить выбранные', note + ' Поля «Не менять» остаются как есть.', 'Применить')
        if len(kinds) == 1:
            kind = kinds.pop()
            category = combo([('Не менять', None), *[(c['name'], c['id']) for c in self.store.categories(kind)]])
        else:
            category = combo([('Не менять: выбраны и доходы, и расходы', None)])
            category.setEnabled(False)
        category.setObjectName('bulkCategory')
        form.add('Категория', category)
        account = form.add('Счёт', combo([('Не менять', None), *[(a['name'], a['id']) for a in self.store.accounts()]]))
        account.setObjectName('bulkAccount')
        moved = form.add('Дата', QCheckBox('Поставить всем одну дату'))
        moved.setObjectName('bulkMoveDay')
        day = form.add('', DateField(self.default_day(), self.colors))
        day.setEnabled(False)
        moved.toggled.connect(day.setEnabled)
        changed = {}

        def save():
            changed['count'] = self.store.update_operations([r['id'] for r in eligible], category.currentData(), account.currentData(),
                                                            day.date().toPython() if moved.isChecked() else None)

        if form.run(save):
            self.build_shell()
            self.notify(f"Изменено операций: {changed['count']}.")

    def tenge_accounts(self):
        """Счета в тенге: только они доступны целям, регулярным платежам, импорту выписки и быстрому вводу."""
        accounts = [a for a in self.store.accounts() if a['currency'] == 'KZT']
        if not accounts:
            raise UserError('Добавьте в профиле счёт в тенге.')
        return accounts

    def quick_entry(self):
        accounts = self.tenge_accounts()
        dialog = QuickEntryDialog(self, self.store.categories(), accounts, self.default_day(), self.op_filters['account_id'])
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.build_shell()
            self.notify(f'Добавлено операций: {dialog.saved}.')

    def reset_filters(self):
        self.op_filters = self.default_filters()
        self.build_shell()

    def edit_record(self, record):
        if record['kind'] in GOAL_KINDS:
            self.goal_move_form(record=record)
        elif record['kind'] == 'transfer':
            self.transfer_form(record)
        else:
            self.operation_form(record)

    def default_day(self):
        """Новая запись по умолчанию датируется сегодняшним днём, если смотрим текущий месяц."""
        today = date.today()
        return today if self.month == today.replace(day=1) else self.month

    def operation_form(self, record=None):
        dialog = Form(self, 'Изменить операцию' if record else 'Добавить операцию', 'Запишите доход или расход вручную.')
        kind = dialog.add('Тип операции', combo([(v, k) for k, v in KINDS.items()], record['kind'] if record else 'expense'))
        day = dialog.add('Дата', DateField(record['happened_on'] if record else self.default_day(), self.colors))
        shown = record['foreign_minor'] if record and record.get('foreign_minor') else record['amount_minor'] if record else None
        amount = dialog.add('Сумма, ₸', field(money(shown, currency=False) if record else '', 'operationAmount', 'Например, 2 500'))
        category = dialog.add('Категория', combo([]))
        accounts = {a['id']: a for a in self.store.accounts()}
        account = dialog.add('Счёт', combo([(a['name'], a['id']) for a in accounts.values()], record['account_id'] if record else None))
        memo = dialog.add('Комментарий', field(record['memo'] if record else '', 'operationMemo', 'Необязательно'))
        memo.setMaxLength(500)
        equivalent = label('', 'caption', True)
        equivalent.setObjectName('operationTenge')
        dialog.fields.insertRow(3, '', equivalent)  # сразу под суммой

        def currency():
            return accounts[account.currentData()]['currency'] if account.currentData() in accounts else 'KZT'

        def tenge():
            """Сумма в тенге: у валютного счёта — по курсу НБ РК (при правке без изменений сохраняется прежняя)."""
            code, value = currency(), minor(amount.text())
            if code == 'KZT':
                return value, None
            if record and record.get('foreign_minor') == value and record['account_id'] == account.currentData():
                return record['amount_minor'], value
            return to_tenge(value, need_rate(self.rates, code)), value

        def update_currency():
            code = currency()
            dialog.fields.labelForField(amount).setText(f'Сумма, {CURRENCIES[code][1]}')
            dialog.fields.setRowVisible(equivalent, code != 'KZT')
            if code != 'KZT':
                try:
                    equivalent.setText(f'≈ {money(tenge()[0])} по курсу НБ РК {rate_text(self.rates[code], code)}. '
                                       'В доходы, расходы и лимиты попадает сумма в тенге.')
                except (UserError, KeyError):
                    equivalent.setText(f'Сумма в {CURRENCIES[code][0].lower()}. Курс {code} нужен, чтобы учесть её в тенге.')

        account.currentIndexChanged.connect(update_currency)
        amount.textChanged.connect(update_currency)
        update_currency()

        def update_categories():
            category.clear()
            selected_kind = kind.currentData()
            for item in self.store.categories(selected_kind, active_only=False):
                if item['active'] or record and record['category_id'] == item['id']:
                    category.addItem(item['name'] + ('' if item['active'] else ' (архив)'), item['id'])
            if record:
                index = category.findData(record['category_id'])
                if index >= 0:
                    category.setCurrentIndex(index)

        kind.currentIndexChanged.connect(update_categories)
        update_categories()
        amount.setFocus()

        def save():
            if category.currentData() is None or account.currentData() is None:
                raise UserError('Выберите категорию и счёт.')
            value, foreign = tenge()
            self.store.save_operation(kind.currentData(), value, day.date().toPython(), category.currentData(),
                                      account.currentData(), memo.text(), record['id'] if record else None, foreign)

        if dialog.run(save):
            self.build_shell()
            self.notify('Операция сохранена. Баланс и бюджет обновлены.')

    def transfer_form(self, record=None):
        accounts = self.store.accounts()
        if len(accounts) < 2:
            raise UserError('Добавьте второй счёт в профиле, чтобы сделать перевод.')
        form = Form(self, 'Изменить перевод' if record else 'Перевод между счетами',
                    'Деньги переходят с одного вашего счёта на другой. Доходы, расходы и общий баланс не меняются.')
        codes = {a['id']: a['currency'] for a in accounts}
        options = [(account_option(a), a['id']) for a in accounts]
        source = form.add('Откуда', combo(options, record['account_id'] if record else accounts[0]['id']))
        source.setObjectName('transferSource')
        destination = form.add('Куда', combo(options, record['destination_id'] if record else accounts[1]['id']))
        destination.setObjectName('transferDestination')
        sent = (record.get('foreign_minor') or record['amount_minor']) if record else None
        amount = form.add('Сумма, ₸', field(money(sent, currency=False) if record else '', 'transferAmount', 'Например, 20 000'))
        received = form.add('Зачислено', field(money(record['received_minor'], currency=False) if record and record.get('received_minor')
                                               else '', 'transferReceived', 'Сколько пришло на счёт'))
        rate_note = label('', 'caption', True)
        rate_note.setObjectName('transferRate')
        form.fields.addRow('', rate_note)
        day = form.add('Дата', DateField(record['happened_on'] if record else self.default_day(), self.colors))
        memo = form.add('Комментарий', field(record['memo'] if record else '', 'transferMemo', 'Необязательно'))
        memo.setMaxLength(500)
        amount.setFocus()
        typed = {'received': bool(record and record.get('received_minor'))}
        received.textEdited.connect(lambda _: typed.update(received=True))

        def exchange():
            return codes.get(source.currentData()) != codes.get(destination.currentData())

        def update_exchange():
            """Обмен: сумма зачисления подставляется по курсу НБ РК, пока её не ввели вручную (курс банка обычно другой)."""
            pair = (codes.get(source.currentData(), 'KZT'), codes.get(destination.currentData(), 'KZT'))
            form.fields.labelForField(amount).setText(f'Списано, {CURRENCIES[pair[0]][1]}' if exchange() else
                                                      f'Сумма, {CURRENCIES[pair[0]][1]}')
            form.fields.labelForField(received).setText(f'Зачислено, {CURRENCIES[pair[1]][1]}')
            for widget in (received, rate_note):
                form.fields.setRowVisible(widget, exchange())
            if not exchange():
                return
            foreign = pair[1] if pair[0] == 'KZT' else pair[0]
            rate = (self.rates or {}).get(foreign)
            rate_note.setText(f'Курс НБ РК: {rate_text(rate, foreign)}. Укажите сумму зачисления по курсу вашего банка.' if rate
                              else f'Курс {foreign} не загружен — укажите сумму зачисления из чека банка.')
            if rate and not typed['received']:
                try:
                    value = minor(amount.text())
                except UserError:
                    return
                guess = from_tenge(value, rate) if pair[0] == 'KZT' else to_tenge(value, rate)
                received.setText(money(guess, currency=False))

        for widget in (source, destination):
            widget.currentIndexChanged.connect(update_exchange)
        amount.textChanged.connect(update_exchange)
        update_exchange()

        def save():
            self.store.save_transfer(source.currentData(), destination.currentData(), minor(amount.text()),
                                     day.date().toPython(), memo.text(), abs(record['id']) if record else None,
                                     minor(received.text()) if exchange() else None)

        if form.run(save):
            self.build_shell()
            self.notify('Перевод сохранён. Остатки счетов пересчитаны.')

    def import_statement(self, path=None):
        """Выписка Kaspi Gold в PDF → предпросмотр → загрузка одной транзакцией."""
        if path is None:
            path, _ = QFileDialog.getOpenFileName(self, 'Выписка Kaspi Gold', str(Path.home() / 'Documents'), 'PDF (*.pdf)')
            if not path:
                return
        statement = read_kaspi(path)
        dialog = StatementDialog(self, statement)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            message = reconcile_text(self.store, statement, dialog.result)
            self.op_filters.update(account_id=dialog.result['card'])
            self.month = statement.end.replace(day=1)
            self.build_shell()
            QMessageBox.information(self, 'Импорт выписки', message)

    def operation_details(self, record):
        dialog = QDialog(self)
        dialog.setWindowTitle('Подробности операции')
        dialog.setMinimumWidth(400)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(8)
        layout.addWidget(label(amount_text(record), 'money'))
        layout.addWidget(label(f"{OP_KINDS[record['kind']]} · {record['category']} · {record['happened_on']:%d.%m.%Y}", 'heading'))
        layout.addWidget(label(f"Счёт: {record['account']}", 'muted'))
        layout.addWidget(label(record['memo'] or 'Комментария нет', wrap=True))
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(button('Закрыть', dialog.reject))
        row.addWidget(button('Изменить', dialog.accept, 'primary'))
        layout.addLayout(row)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.edit_record(record)

    def remove_operation(self, record):
        note = '\nДеньги вернутся на счёт, сумма в цели уменьшится.' if record['kind'] == 'to_goal' else ''
        transfer = record['kind'] == 'transfer'
        title = 'Удалить перевод?' if transfer else 'Удалить операцию?'
        subject = record['account'] if transfer else record['category']
        if self.confirm(title, f"{subject} · {amount_text(record)}{note}", 'Удалить'):
            if transfer:
                self.store.delete_transfer(abs(record['id']))
            else:
                self.store.delete_operation(record['id'])
            self.build_shell()
            self.notify('Операция удалена. Итоги пересчитаны.')

    def export(self, operations):
        path, format_name = QFileDialog.getSaveFileName(self, 'Выгрузить операции', 'MoneyTwin-операции.xlsx',
                                                      'Книга Excel (*.xlsx);;CSV (*.csv)')
        if not path:
            return
        suffix = '.csv' if format_name.startswith('CSV') else '.xlsx'
        if Path(path).suffix.lower() not in ('.csv', '.xlsx'):
            path += suffix
        export_operations(path, operations)
        self.notify(f'Выгружено операций: {len(operations)}.')

    def report_preview(self, operations):
        dialog = QDialog(self)
        dialog.setWindowTitle('Предпросмотр отчёта')
        dialog.resize(940, 480)
        body = QVBoxLayout(dialog)
        body.setContentsMargins(20, 20, 20, 20)
        body.addWidget(label('Операции для выгрузки', 'heading'))
        body.addWidget(label(f'Записей по текущим фильтрам: {len(operations)}', 'muted'))
        listing = table(OP_HEADERS, operation_rows(operations), right=(6,), stretch=5)
        self.tint_amounts(listing, operations)
        body.addWidget(listing)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(button('Закрыть', dialog.reject))
        actions.addWidget(button('Сохранить CSV или Excel', dialog.accept, 'primary'))
        body.addLayout(actions)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.export(operations)

    def mail_ready(self):
        """Готова ли почта аккаунта к отправке отчётов: в облаке письмо уходит на неё без настроек у пользователя."""
        return self.in_cloud and bool(self.user['email']) and bool(self.user.get('email_verified'))

    def send_operations(self, operations):
        """Список операций в Excel на почту аккаунта: вводить ничего не нужно."""
        if not operations:
            raise UserError('В списке нет операций для отправки.')
        if not self.user['email']:
            raise UserError('Укажите почту в «Профиле» — отчёты будут приходить на неё.')
        if not self.mail_ready():
            self.verify_email()
            return
        count = len(operations)
        if not self.confirm('Отправить отчёт?', f"Таблица Excel ({count} {plural(count, 'операция', 'операции', 'операций')}) придёт на "
                            f"{self.user['email']}.", 'Отправить'):
            return
        with TemporaryDirectory(prefix='moneytwin-mail-') as folder:
            file = Path(folder) / f'MoneyTwin-{date.today():%Y-%m-%d}.xlsx'
            export_operations(file, operations)
            address = self.store.send_report(file, 'Операции MoneyTwin')
        self.notify(f'Отчёт отправлен на {address}.')

    def email_report(self, operations):
        if self.in_cloud:
            self.send_operations(operations)
            return
        if not mail_available():
            raise UserError('Отправка на почту работает в облачном аккаунте. Здесь отчёт можно сохранить кнопкой «Отчёт и экспорт».')
        dialog = Form(self, 'Отправить отчёт', f'В CSV будут включены {len(operations)} операций из текущего списка.', 'Отправить')
        recipient = dialog.add('Адрес получателя', field(self.user['email']))

        def send():
            with TemporaryDirectory(prefix='moneytwin-mail-') as folder:
                file = Path(folder) / 'MoneyTwin.csv'
                export_operations(file, operations)
                send_mail(recipient.text(), 'Отчёт MoneyTwin', 'Операции из выбранного списка во вложении.', file)

        if dialog.run(send):
            self.notify('Отчёт отправлен.')

    # --- Цели -------------------------------------------------------------------------------

    def page_goals(self, layout):
        today = date.today()
        goals = self.store.goals()
        active = [g for g in goals if g['saved_minor'] < g['target_minor']]
        controls = [button('Отложить на цель', lambda: self.safe(self.goal_move_form), name='goalMoveTop')] if goals else []
        if len(active) > 1:
            controls.insert(0, button('Какая важнее?', lambda: self.safe(lambda: self.open_decision('goals')), 'link', 'goalsCompare'))
        self.screen_title(layout, 'Цели', 'Откладывайте деньги со счетов и следите за прогрессом', *controls,
                          button('+  Создать цель', lambda: self.safe(self.goal_form), 'primary', 'addGoal'))
        self.section_hint(layout, 'goals')
        summary = self.store.summary(self.month)
        monthly = sum(whole_up(goal_status(g, today)[1]) for g in active if g['due_on'] >= today)
        self.metric_row(layout, [
            ('Отложено в целях', money(summary['in_goals']), 'Переведено со счетов', None, 'goalsTotal'),
            ('Свободно на счетах', money(summary['free']), 'Можно отложить или потратить', None, 'goalsFree'),
            ('Нужно в месяц', money(monthly), 'Чтобы успеть все цели в срок', None, 'goalsMonthly'),
            ('Целей достигнуто', f'{len(goals) - len(active)} из {len(goals)}', 'Накоплена вся сумма', None, 'goalsReached'),
        ])
        if not goals:
            widget, panel = card(padding=8)
            panel.addWidget(empty_state(self.colors, 'target', 'Целей пока нет',
                                        'Создайте первую цель, укажите сумму и срок — MoneyTwin посчитает, сколько откладывать в месяц.',
                                        button('+  Создать цель', lambda: self.safe(self.goal_form), 'primary', 'emptyGoal')))
            layout.addWidget(widget)
        grid = QGridLayout()
        grid.setSpacing(16)
        for i, goal in enumerate(active + [g for g in goals if g not in active]):  # достигнутые — в конце
            grid.addWidget(self.goal_card(goal, today), i // 2, i % 2)
            grid.setColumnStretch(i % 2, 1)
        layout.addLayout(grid)
        moves = self.store.operations(None, 'to_goal') + self.store.operations(None, 'from_goal')
        moves.sort(key=lambda o: (o['happened_on'], o['id']), reverse=True)
        if not goals and not moves:
            return
        history, h = self.settings_card('Движения по целям', 'refresh-cw')
        if moves:
            h.itemAt(0).layout().addWidget(button('Все в операциях  →', lambda: self.safe(self.open_goal_operations), 'link'))
            view = table(['Дата', 'Цель', 'Направление', 'Счёт', 'Комментарий', 'Сумма'],
                         [(m['id'], [(f"{m['happened_on']:%d.%m.%Y}", m['happened_on']), m['goal'], GOAL_KINDS[m['kind']],
                                     m['account'], m['memo'], money(-signed_value(m), signed=True)]) for m in moves[:8]],
                         select=True, name='goalMoves', right=(5,), stretch=4)
            view.setFixedHeight(38 * min(8, len(moves)) + 46)
            view.cellDoubleClicked.connect(lambda row, _: self.safe(
                lambda: self.goal_move_form(record=next(m for m in moves if m['id'] == selection(view)))))
            h.addWidget(view)
            h.addWidget(label('Двойной щелчок открывает перевод для изменения.', 'caption'))
        else:
            h.addWidget(label('Здесь появятся суммы, которые вы отложили на цели или сняли с них.', 'muted', True))
        layout.addWidget(history)

    def goal_card(self, goal, today):
        """Карточка цели: кольцо прогресса, сколько осталось и по сколько откладывать, действия."""
        remaining, installment = goal_status(goal, today)
        state, tone = goal_state(goal, today)
        widget, panel = card(padding=16)
        widget.setObjectName(f"goalCard{goal['id']}")
        panel.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(16)
        top.addWidget(ProgressRing(max(0, min(goal['saved_minor'] * 1000 // goal['target_minor'], 1000)), self.colors,
                                   'accent' if remaining else 'good'), alignment=Qt.AlignmentFlag.AlignTop)
        about = QVBoxLayout()
        about.setSpacing(4)
        head = QHBoxLayout()
        head.addWidget(label(goal['name'], 'heading', True), 1)
        pill = label(state, 'pill')
        pill.setProperty('tone', tone)
        pill.setFixedHeight(24)
        head.addWidget(pill, alignment=Qt.AlignmentFlag.AlignTop)
        about.addLayout(head)
        about.addWidget(label(money(goal['saved_minor']), 'money'))
        about.addWidget(label(f"из {money(goal['target_minor'])}", 'muted'))
        about.addStretch()
        top.addLayout(about, 1)
        panel.addLayout(top)
        overdue = goal['due_on'] < today
        facts = [('Срок', f"{goal['due_on']:%d.%m.%Y}")]
        if remaining:
            facts = [('Осталось', money(remaining)),
                     ('Откладывать в месяц', '—' if overdue else money(whole_up(installment)))] + facts
        row = QHBoxLayout()
        row.setSpacing(12)
        for title, value in facts:
            column = QVBoxLayout()
            column.setSpacing(1)
            column.addWidget(label(title, 'caption'))
            column.addWidget(label(value, 'strong'))
            row.addLayout(column, 1)
        panel.addLayout(row)
        parts = [f"{source['name']} {money(source['amount'])}" for source in goal['sources']]
        if goal['initial_minor']:
            parts.append(f"накоплено до учёта {money(goal['initial_minor'])}")
        note = 'Откуда: ' + ', '.join(parts) if parts else 'Пока ничего не отложено'
        if remaining and overdue:
            note += '. Перенесите срок, чтобы увидеть новый взнос.'
        source_row = QHBoxLayout()
        source_row.addWidget(label(note, 'caption', True), 1)
        if self.in_cloud and remaining:
            plan = button('План от ИИ', partial(self.safe, partial(self.ai_goal_plan, goal)), 'chip', f'goalPlan{goal["id"]}')
            plan.setIcon(icon('sparkles', self.colors['accent']))
            source_row.addWidget(plan)
        panel.addLayout(source_row)
        panel.addStretch()
        actions = QHBoxLayout()
        actions.setSpacing(6)
        actions.addWidget(button('Отложить', partial(self.safe, partial(self.goal_move_form, goal)), 'primary' if remaining else None,
                                 f'goalAdd{goal["id"]}'))
        take = button('Снять', partial(self.safe, partial(self.goal_move_form, goal, 'from_goal')), name=f'goalTake{goal["id"]}')
        take.setEnabled(goal['saved_minor'] > 0)
        actions.addWidget(take)
        actions.addStretch()
        actions.addWidget(button('Изменить', partial(self.safe, partial(self.goal_form, goal)), 'chip', f'goalEdit{goal["id"]}'))
        actions.addWidget(button('Удалить', partial(self.safe, partial(self.remove_goal, goal)), 'chip', f'goalDelete{goal["id"]}'))
        panel.addLayout(actions)
        return widget

    def open_goal_operations(self):
        self.op_filters = self.default_filters()
        self.op_filters.update(kind='to_goal', all_time=True)
        self.go('operations')

    def goal_form(self, goal=None, preset=None):
        """preset — подсказка для новой цели из калькулятора решений: name, target, due."""
        form = Form(self, 'Изменить цель' if goal else 'Создать цель',
                    'Деньги на цель откладываются со счетов кнопкой «Отложить». Они остаются в общем балансе.')
        preset = preset or {}
        title = form.add('Название', field(goal['name'] if goal else preset.get('name', ''), 'goalName', 'Например, новый ноутбук'))
        target_minor = goal['target_minor'] if goal else preset.get('target')
        target = form.add('Целевая сумма, ₸', field(money(target_minor, currency=False) if target_minor else '', 'goalTarget'))
        default_due = preset.get('due') or date(date.today().year + 1, date.today().month, 1)
        due = form.add('Срок', DateField(goal['due_on'] if goal else default_due, self.colors))
        if goal:
            form.fields.addRow('Накоплено', label(money(goal['saved_minor']), 'heading'))
        if form.run(lambda: self.store.save_goal(title.text(), minor(target.text()), due.date().toPython(),
                                                goal['id'] if goal else None)):
            self.build_shell()
            self.notify('Цель сохранена.')

    def goal_move_form(self, goal=None, kind='to_goal', record=None, amount=None):
        """amount — подсказка суммы из раздела «Решения»."""
        suggested = record['amount_minor'] if record else amount
        goals = self.store.goals()
        if not goals:
            raise UserError('Сначала создайте цель.')
        if record:
            kind = record['kind']
            goal_id = record['goal_id']
        else:
            goal_id = goal['id'] if goal else next((g['id'] for g in goals if g['saved_minor'] < g['target_minor']), goals[0]['id'])
        accounts = self.tenge_accounts()
        title = 'Изменить перевод' if record else ('Снять из цели' if kind == 'from_goal' else 'Отложить на цель')
        form = Form(self, title, 'Перевод сохраняется в операциях. Общий баланс не меняется: деньги переходят из свободных в цель.',
                    'Сохранить')
        target = form.add('Цель', combo([(f"{g['name']} · {money(g['saved_minor'])} из {money(g['target_minor'])}", g['id'])
                                         for g in goals], goal_id))
        target.setObjectName('moveGoal')
        direction = form.add('Направление', combo([('Отложить со счёта в цель', 'to_goal'), ('Вернуть из цели на счёт', 'from_goal')], kind))
        direction.setObjectName('moveKind')
        account = form.add('Счёт', combo([(f"{a['name']} · свободно {money(a['balance'])}", a['id']) for a in accounts],
                                         record['account_id'] if record else next((a['id'] for a in accounts if a['kind'] == 'bank'), None)))
        account.setObjectName('moveAccount')
        amount = form.add('Сумма, ₸', field(money(suggested, currency=False) if suggested else '', 'moveAmount', 'Например, 20 000'))
        hint = label('', 'caption', True)
        form.fields.addRow('', hint)
        day = form.add('Дата', DateField(record['happened_on'] if record else self.default_day(), self.colors))
        memo = form.add('Комментарий', field(record['memo'] if record else '', 'moveMemo', 'Необязательно'))
        memo.setMaxLength(500)

        def update_hint(*_):
            chosen = next(g for g in goals if g['id'] == target.currentData())
            left = max(chosen['target_minor'] - chosen['saved_minor'], 0)
            hint.setText(f"В цели {money(chosen['saved_minor'])}, до цели осталось {money(left)}.")

        target.currentIndexChanged.connect(update_hint)
        update_hint()
        amount.setFocus()

        def save():
            if account.currentData() is None:
                raise UserError('Выберите счёт.')
            self.store.save_goal_move(target.currentData(), direction.currentData(), minor(amount.text()),
                                      day.date().toPython(), account.currentData(), memo.text(), record['id'] if record else None)

        if form.run(save):
            self.build_shell()
            self.notify('Перевод сохранён. Цель и свободный остаток обновлены.')

    def remove_goal(self, goal):
        note = ''
        if goal['moved_minor'] > 0:
            note = f"\n{money(goal['moved_minor'])} вернутся на счета, с которых их откладывали, а переводы будут удалены."
        if self.confirm('Удалить цель?', goal['name'] + note, 'Удалить'):
            self.store.delete_goal(goal['id'])
            self.build_shell()
            self.notify('Цель удалена.')

    # --- Аналитика --------------------------------------------------------------------------

    # --- Регулярные платежи и прогноз --------------------------------------------------------

    def payment_forecast(self, items=None, days=None):
        today = date.today()
        items = self.store.recurring() if items is None else items
        free = self.store.summary(self.month)['free']
        history = [row['expense'] for row in self.store.monthly_totals(today.replace(day=1), 3) if row['expense']]
        return cash_forecast(free, items, history, today, days or self.forecast_days)

    def page_payments(self, layout):
        self.screen_title(layout, 'Платежи', 'Регулярные платежи и прогноз свободных денег',
                          button('+  Регулярный платёж', lambda: self.safe(self.recurring_form), 'primary', 'addRecurring'))
        self.section_hint(layout, 'payments')
        items = self.store.recurring()
        days = self.forecast_days
        plan = self.payment_forecast(items, days)
        today = date.today()
        low_day, low = plan['low']
        self.metric_row(layout, [
            ('Свободно сейчас', money(plan['points'][0][1]), 'На всех счетах, без денег в целях', None, 'paymentsFree'),
            ('Платежи в месяц', money(-plan['regular_expense']),
             f"Регулярных расходов: {sum(i['kind'] == 'expense' for i in items)}", 'danger', 'paymentsMonthly'),
            ('Поступления в месяц', money(plan['regular_income'], signed=True), 'Зарплата и другие регулярные доходы', 'good', 'paymentsIncome'),
            (f'Через {days} дней', rough(plan['end']), f'Минимум {rough(low)} — {low_day:%d.%m.%Y}',
             'danger' if plan['end'] < 0 else None, 'paymentsEnd'),
        ])
        gap = plan['gap']
        if items or gap:
            notice = QFrame()
            notice.setProperty('notice', True)
            row = QHBoxLayout(notice)
            row.setContentsMargins(14, 10, 14, 10)
            mark = label()
            mark.setPixmap(icon('circle-alert' if gap else 'circle-check', self.colors['danger' if gap else 'good']).pixmap(20, 20))
            row.addWidget(mark)
            if gap:
                reason = f"после «{gap['item']['name']}» " if gap['item'] else 'из-за обычных трат '
                text = (f"Кассовый разрыв {gap['day']:%d.%m.%Y}: {reason}свободных денег станет {rough(gap['after'])}. "
                        'Перенесите платёж, отложите меньше в цели или запланируйте поступление до этой даты.')
            else:
                text = (f'Денег хватает на все платежи в ближайшие {days} дней. '
                        f'Самый низкий остаток — {rough(low)} ({low_day:%d.%m.%Y}).')
            message = label(text, None, True)
            message.setObjectName('paymentsNotice')
            row.addWidget(message, 1)
            layout.addWidget(notice)
        if not items:
            widget, panel = card(padding=8)
            panel.addWidget(empty_state(self.colors, 'calendar', 'Регулярных платежей пока нет',
                                        'Добавьте аренду, связь, кредит и зарплату — MoneyTwin покажет, хватит ли денег до следующего поступления.',
                                        button('+  Регулярный платёж', lambda: self.safe(self.recurring_form), 'primary', 'emptyRecurring')))
            layout.addWidget(widget)

        chart, c = card(padding=16)
        tabs = []
        for value in (30, 60, 90):
            tab = button(f'{value} дней', lambda _=False, v=value: self.safe(lambda: self.set_forecast_days(v)), 'tab', f'forecast{value}')
            tab.setProperty('current', value == days)
            tabs.append(tab)
        self.card_header(c, 'Прогноз свободных денег', *tabs)
        c.addWidget(BalanceChart(self.colors, plan['points'], plan['events']))
        if plan['months'] and not plan['variable']:
            method = (f"Обычные траты не добавляются: регулярные платежи ({money(plan['regular_expense'])} в месяц) уже больше "
                      f"средних расходов за {plan['months']} заверш. мес. ({money(plan['average'])}).")
        elif plan['months']:
            method = (f"Обычные траты — {money(plan['daily'])} в день: средние расходы за {plan['months']} заверш. мес. "
                      f"({money(plan['average'])}) минус регулярные платежи ({money(plan['regular_expense'])}), × 12 / 365.")
        else:
            method = 'Завершённых месяцев с расходами ещё нет, поэтому учитываются только регулярные платежи.'
        c.addWidget(label('Остаток дня = остаток вчера − обычные траты за день ± платежи этого дня. ' + method, 'caption', True))
        layout.addWidget(chart)
        if items or plan['variable']:
            layout.addWidget(self.margin_card(plan, days))

        if items:
            layout.addWidget(self.payment_calendar(plan['events'], days, today))
            layout.addWidget(self.recurring_list(items, plan))

    def margin_card(self, plan, days):
        """Запас прочности: что выдержит прогноз, прежде чем появится кассовый разрыв."""
        margin = forecast_margin(plan)
        panel, box = card(padding=16)
        panel.setObjectName('marginCard')
        self.card_header(box, 'Запас прочности')
        if margin['growth'] is None:
            growth, growth_note = '—', 'Обычных трат в прогнозе нет'
        else:
            growth = 'Больше чем на 500 %' if margin['growth'] > 500 else f"На {margin['growth']} %"
            growth_note = f"Самый слабый день — {margin['growth_day']:%d.%m.%Y}"
        income, delay = margin['income'], margin['delay']
        if income is None:
            late, late_note = '—', 'Нет регулярного дохода'
        else:
            late = (f"Больше {delay} {plural(delay, 'дня', 'дней', 'дней')}" if margin['delay_open'] else
                    f"На {delay} {plural(delay, 'день', 'дня', 'дней')}")
            late_note = f"«{income['item']['name']}», {income['day']:%d.%m.%Y}"
        row = QHBoxLayout()
        row.setSpacing(16)
        for title, value, note, bad, name in (
                ('Обычные траты могут вырасти', growth, growth_note, margin['growth'] == 0, 'marginGrowth'),
                ('Доход может опоздать', late, late_note, delay == 0, 'marginDelay'),
                ('Внезапная трата сегодня', f"До {money(margin['shock'])}", f"Самый низкий остаток — {margin['shock_day']:%d.%m.%Y}",
                 not margin['shock'], 'marginShock')):
            column = QVBoxLayout()
            column.setSpacing(4)
            column.addWidget(label(title, 'muted'))
            amount = label(value, 'heading')
            amount.setObjectName(name)
            if bad:
                amount.setStyleSheet(f"color:{self.colors['danger']};")
            column.addWidget(amount)
            column.addWidget(label(note, 'caption', True))
            row.addLayout(column, 1)
        box.addLayout(row)
        if margin['broken']:
            text = 'Запаса нет: остаток уходит ниже нуля уже при обычных условиях. Сначала закройте кассовый разрыв.'
        else:
            text = (f'До каждой из этих границ остаток в ближайшие {days} дней не опускается ниже нуля. Меняется что-то одно: '
                    'если траты вырастут и доход опоздает одновременно, запас будет меньше.')
        box.addWidget(label(text, 'caption', True))
        return panel

    def payment_calendar(self, events, days, today, shown=8):
        """Сроки по порядку. Оплатить или пропустить можно только ближайший срок платежа, поэтому кнопки есть лишь у него."""
        overdue = sum(e['overdue'] for e in events)
        box, panel = self.settings_card('Ближайшие сроки', 'calendar', f'Просрочено: {overdue}' if overdue else f'На {days} дней')
        box.setObjectName('paymentCalendar')
        if overdue:
            panel.itemAt(0).layout().itemAt(3).widget().setProperty('tone', 'danger')
        for event in events[:shown]:
            panel.addWidget(self.due_row(event, today))
        if not events:
            panel.addWidget(label('В этом периоде сроков нет.', 'muted'))
        if len(events) > shown:
            rest = QWidget()
            rest.setObjectName('paymentsRest')
            column = QVBoxLayout(rest)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(8)
            for event in events[shown:]:
                column.addWidget(self.due_row(event, today))
            rest.hide()
            more = button(f'Показать ещё {len(events) - shown}', None, 'link', 'paymentsMore')

            def toggle():
                rest.setVisible(rest.isHidden())
                more.setText(f'Показать ещё {len(events) - shown}' if rest.isHidden() else 'Свернуть')

            more.clicked.connect(toggle)
            panel.addWidget(rest)
            panel.addWidget(more, alignment=Qt.AlignmentFlag.AlignLeft)
        panel.addWidget(label('«Останется» — прогноз свободных денег после платежа с учётом обычных трат.', 'caption', True))
        return box

    def due_row(self, event, today):
        item, due = event['item'], event['due']
        state, tone = due_state(due, today)
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 4, 0, 4)
        row.setSpacing(12)
        day = label(f'{due.day}\n{MONTH_SHORT[due.month - 1]}', 'tile')
        day.setFixedSize(44, 44)
        day.setAlignment(Qt.AlignmentFlag.AlignCenter)
        day.setToolTip(f'{due:%d.%m.%Y}')
        day.setStyleSheet(f"font-size:12px; font-weight:600; color:{self.colors[tone or 'text']};")
        row.addWidget(day)
        about = QVBoxLayout()
        about.setSpacing(1)
        about.addWidget(label(item['name'], 'strong', True))
        detail = label(f"{state} · {item['category']} · {item['account']}", 'caption', True)
        if tone:
            detail.setStyleSheet(f"color:{self.colors[tone]};")
        about.addWidget(detail)
        row.addLayout(about, 1)
        sums = QVBoxLayout()
        sums.setSpacing(1)
        amount = label(money(event['change'], signed=True), 'strong')
        amount.setStyleSheet(f"color:{self.colors['good' if event['change'] > 0 else 'danger']};")
        after = label(f"Останется {rough(event['after'])}", 'caption')
        if event['after'] < 0:
            after.setStyleSheet(f"color:{self.colors['danger']};")
        for value in (amount, after):
            sums.addWidget(value, alignment=Qt.AlignmentFlag.AlignRight)
        row.addLayout(sums)
        actions = QWidget()
        actions.setFixedWidth(216)  # одинаковая ширина и без кнопок: суммы стоят в одну колонку
        buttons = QHBoxLayout(actions)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(6)
        buttons.addStretch()
        if event['first']:
            buttons.addWidget(button('Пропустить', partial(self.ask_payment, self.skip_payment, item), 'chip', f"skipPayment{item['id']}"))
            buttons.addWidget(button('Получено' if item['kind'] == 'income' else 'Оплачено', partial(self.ask_payment, self.pay_form, item),
                                     'primary' if due <= today else None, f"payRecurring{item['id']}"))
        row.addWidget(actions)
        return holder

    def recurring_list(self, items, plan):
        box, panel = self.settings_card('Все регулярные платежи', 'refresh-cw')
        box.setObjectName('recurringList')
        for kind, title, total in (('expense', 'Расходы', -plan['regular_expense']), ('income', 'Поступления', plan['regular_income'])):
            group = sorted((i for i in items if i['kind'] == kind), key=lambda i: (i['next_on'], i['id']))
            if not group:
                continue
            head = QHBoxLayout()
            head.addWidget(label(title, 'muted'), 1)
            head.addWidget(label(f'{money(total, signed=True)} в месяц', 'muted'))
            panel.addLayout(head)
            for item in group:
                panel.addWidget(self.recurring_row(item))
        return box

    def recurring_row(self, item):
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 4, 0, 4)
        row.setSpacing(12)
        about = QVBoxLayout()
        about.setSpacing(1)
        about.addWidget(label(item['name'], 'strong', True))
        about.addWidget(label(f"{CADENCES[item['cadence']]} · следующий {item['next_on']:%d.%m.%Y} · {item['category']} · {item['account']}",
                              'caption', True))
        row.addLayout(about, 1)
        sums = QVBoxLayout()
        sums.setSpacing(1)
        sums.addWidget(label(money(item['amount_minor']), 'strong'), alignment=Qt.AlignmentFlag.AlignRight)
        if item['cadence'] != 'month':
            sums.addWidget(label(f'≈ {rough(per_month(item))} в месяц', 'caption'), alignment=Qt.AlignmentFlag.AlignRight)
        row.addLayout(sums)
        row.addWidget(button('Изменить', partial(self.ask_payment, self.recurring_form, item), 'chip', f"editRecurring{item['id']}"))
        row.addWidget(button('Удалить', partial(self.ask_payment, self.remove_recurring, item), 'chip', f"deleteRecurring{item['id']}"))
        return holder

    def ask_payment(self, action, item, _=False):
        self.safe(lambda: action(item))

    def set_forecast_days(self, days):
        self.forecast_days = days
        self.build_shell()

    def recurring_form(self, item=None):
        form = Form(self, 'Изменить платёж' if item else 'Регулярный платёж',
                    'Платёж попадёт в календарь и прогноз. Когда оплатите, отметьте его — MoneyTwin запишет операцию.')
        name = form.add('Название', field(item['name'] if item else '', 'recurringName', 'Например, аренда квартиры'))
        kind = form.add('Тип', combo([(v, k) for k, v in KINDS.items()], item['kind'] if item else 'expense'))
        amount = form.add('Сумма, ₸', field(money(item['amount_minor'], currency=False) if item else '', 'recurringAmount'))
        cadence = form.add('Периодичность', combo([(v, k) for k, v in CADENCES.items()], item['cadence'] if item else 'month'))
        due = form.add('Ближайший срок', DateField(item['next_on'] if item else date.today(), self.colors))
        category = form.add('Категория', combo([]))
        account = form.add('Счёт', combo([(a['name'], a['id']) for a in self.tenge_accounts()], item['account_id'] if item else None))

        def update_categories():
            category.clear()
            for row in self.store.categories(kind.currentData(), active_only=False):
                if row['active'] or item and item['category_id'] == row['id']:
                    category.addItem(row['name'] + ('' if row['active'] else ' (архив)'), row['id'])
            if item and (index := category.findData(item['category_id'])) >= 0:
                category.setCurrentIndex(index)

        kind.currentIndexChanged.connect(update_categories)
        update_categories()

        def save():
            if category.currentData() is None or account.currentData() is None:
                raise UserError('Выберите категорию и счёт.')
            self.store.save_recurring(name.text(), kind.currentData(), minor(amount.text()), category.currentData(),
                                      account.currentData(), cadence.currentData(), due.date().toPython(),
                                      item['id'] if item else None)

        if form.run(save):
            self.build_shell()
            self.notify('Регулярный платёж сохранён. Прогноз обновлён.')

    def pay_form(self, item):
        following = next_due(item['next_on'], item['cadence'], item['anchor_day'])
        word = 'доход' if item['kind'] == 'income' else 'расход'
        form = Form(self, 'Отметить оплату', f"«{item['name']}», срок {item['next_on']:%d.%m.%Y}. В операциях появится {word} "
                    f"в категории «{item['category']}», следующий срок — {following:%d.%m.%Y}.", 'Записать')
        form.setMinimumWidth(520)
        day = form.add('Дата оплаты', DateField(date.today(), self.colors))
        amount = form.add('Сумма, ₸', field(money(item['amount_minor'], currency=False), 'payAmount'))
        account = form.add('Счёт', combo([(a['name'], a['id']) for a in self.tenge_accounts()], item['account_id']))
        if form.run(lambda: self.store.pay_recurring(item['id'], item['next_on'], minor(amount.text()),
                                                     day.date().toPython(), account.currentData())):
            self.build_shell()
            self.notify(f"Оплата «{item['name']}» записана в операции. Следующий срок — {following:%d.%m.%Y}.")

    def skip_payment(self, item):
        following = next_due(item['next_on'], item['cadence'], item['anchor_day'])
        if self.confirm('Пропустить срок?', f"«{item['name']}» за {item['next_on']:%d.%m.%Y} не будет записан в операции. "
                        f"Следующий срок — {following:%d.%m.%Y}.", 'Пропустить'):
            self.store.skip_recurring(item['id'], item['next_on'])
            self.build_shell()
            self.notify('Срок пропущен.')

    def remove_recurring(self, item):
        if self.confirm('Удалить регулярный платёж?', f"«{item['name']}». Уже записанные оплаты останутся в операциях.", 'Удалить'):
            self.store.delete_recurring(item['id'])
            self.build_shell()
            self.notify('Регулярный платёж удалён.')

    def page_analytics(self, layout):
        # Точность считается по всем завершённым месяцам: выбор месяца и выгрузка к ней не относятся.
        controls = [] if self.analytics_tab == 'accuracy' else [
            self.month_picker(), button('Экспорт', lambda: self.safe(self.export_analytics), name='exportAnalytics')]
        self.screen_title(layout, 'Аналитика', 'Динамика расходов и контроль лимитов', *controls, self.report_button())
        tabs = QHBoxLayout()
        tabs.setSpacing(6)
        for key, caption, name in [('overview', 'Обзор', 'analyticsOverview'),
                                   ('review', 'Итоги месяца', 'analyticsReview'), ('budget', 'Бюджет', 'analyticsBudget'),
                                   ('pivot', 'Сводная', 'analyticsPivot'),
                                   ('accuracy', 'Точность прогноза', 'analyticsAccuracy')]:
            tab = button(caption, lambda _=False, k=key: self.safe(lambda: self.open_analytics(k)), 'tab', name)
            tab.setProperty('current', self.analytics_tab == key)
            tabs.addWidget(tab)
        tabs.addStretch()
        if self.analytics_tab == 'budget':
            tabs.addWidget(button('+  Установить лимит', lambda: self.safe(self.budget_form), 'primary', 'addBudget'))
        elif self.analytics_tab == 'pivot':
            for kind, caption in (('expense', 'Расходы'), ('income', 'Доходы')):
                tab = button(caption, lambda _=False, k=kind: self.safe(lambda: self.set_pivot_kind(k)), 'tab', f'pivot_{kind}')
                tab.setProperty('current', self.pivot_kind == kind)
                tabs.addWidget(tab)
        elif self.analytics_tab == 'review':
            if self.month == date.today().replace(day=1):  # текущий месяц ещё идёт, полные итоги есть у прошлого
                tabs.addWidget(button('Прошлый месяц', lambda: self.safe(self.review_previous), name='reviewPrevious'))
        elif self.analytics_tab == 'overview':
            tabs.addWidget(button('Прогноз расходов', lambda: self.safe(self.forecast), name='forecast'))
        layout.addLayout(tabs)
        if self.analytics_tab == 'budget':
            self.section_hint(layout, 'budget')
            self.budget_page(layout)
            return
        if self.analytics_tab == 'pivot':
            self.section_hint(layout, 'pivot')
            self.pivot_page(layout)
            return
        if self.analytics_tab == 'review':
            self.review_page(layout)
            return
        if self.analytics_tab == 'accuracy':
            self.accuracy_page(layout)
            return
        summary = self.store.summary(self.month)
        records = self.store.operations(self.month)
        moved = sum(o['amount_minor'] for o in records if o['kind'] == 'transfer')
        before = self.previous_totals()
        self.metric_row(layout, [('Доходы', money(summary['income'], signed=True), 'За выбранный месяц', 'good', 'analyticsIncome',
                                  month_trend(summary['income'], before['income'], 'income', self.month)),
                                 ('Расходы', money(-summary['expense']), 'За выбранный месяц', 'danger', 'analyticsExpense',
                                  month_trend(summary['expense'], before['expense'], 'expense', self.month)),
                                 ('Разница', money(summary['income'] - summary['expense']), 'Доходы минус расходы'),
                                 ('Переводы', money(moved), 'Между своими счетами', None, 'transfersValue')])
        self.charts(layout, records)

    def review_previous(self):
        self.month = shift_month(self.month, -1)
        self.build_shell()

    def review_page(self, layout):
        """Итоги месяца на одном экране: вывод, что делать дальше, что изменилось и лимиты."""
        data = month_review(self.month, self.store.category_months(self.month, 6), self.store.budgets(self.month),
                            self.store.operations(self.month), date.today())
        where, partial, left = MONTH_LOCATIVE[self.month.month - 1], data['partial'], data['left']
        if data['empty']:
            panel, box = card(padding=8)
            box.addWidget(empty_state(
                self.colors, 'chart-column', f'В {where} {self.month.year} записей нет',
                'Добавьте операции или загрузите выписку банка — здесь появятся итоги месяца и советы.',
                button('Импорт выписки', lambda: self.safe(self.import_statement), 'primary', 'reviewImport')))
            layout.addWidget(panel)
            return
        saved, goals = data['saved'], data['goals']
        if len(goals) == 1:
            note = f'Цель «{next(iter(goals))}»'
        else:
            note = f'Целей: {len(goals)}' if goals else 'В этом месяце пополнений не было'
        self.metric_row(layout, [
            ('Доходы', money(data['income'], signed=True), 'За выбранный месяц', 'good', 'reviewIncome',
             month_trend(data['income'], data['before']['income'], 'income', self.month)),
            ('Расходы', money(-data['expense']), 'За выбранный месяц', 'danger', 'reviewExpense',
             month_trend(data['expense'], data['before']['expense'], 'expense', self.month)),
            ('Осталось', money(left), 'Доходы минус расходы', 'danger' if left < 0 else None, 'reviewLeft'),
            ('Отложено в цели', money(saved), note, None, 'reviewSaved'),
        ])
        if partial:
            days = data['days_left']
            text = (f"Месяц ещё идёт, осталось {days} {plural(days, 'день', 'дня', 'дней')}. " if days else 'Сегодня последний день месяца. ') + (
                f'Пока доходы больше расходов на {money(left)}.' if left >= 0 else f'Пока расходы больше доходов на {money(-left)}.')
        elif left < 0:
            text = f'В {where} потрачено на {money(-left)} больше, чем получено.'
        else:
            share = f" — это {left * 100 // data['income']} % доходов" if data['income'] else ''
            text = f'В {where} осталось {money(left)}{share}.'
        if data['over']:
            count = len(data['over'])
            text += f" {plural(count, 'Превышен', 'Превышены', 'Превышено')} {count} {plural(count, 'лимит', 'лимита', 'лимитов')}."
        elif data['limits']:
            text += ' Все лимиты соблюдены.'
        self.conclusion(layout, text, left >= 0 and not data['over'], 'reviewConclusion')

        box, panel = card(padding=16)
        panel.setSpacing(12)
        self.card_header(panel, 'Что делать дальше')
        for index, step in enumerate(data['steps'], 1):
            title, note, caption, action = self.review_step(step, data)
            row = QHBoxLayout()
            row.setSpacing(16)
            column = QVBoxLayout()
            column.setSpacing(2)
            heading = label(f'{index}. {title}', 'heading', True)
            heading.setObjectName(f"reviewStep_{step['kind']}")
            column.addWidget(heading)
            column.addWidget(label(note, 'muted', True))
            row.addLayout(column, 1)
            row.addWidget(button(caption, lambda _=False, run=action: self.safe(run), name=f"reviewAction_{step['kind']}"))
            panel.addLayout(row)
        if not data['steps']:
            done = label('Пока всё в порядке: срочных действий нет.' if partial else 'Всё в порядке: действий не требуется.', 'muted', True)
            done.setObjectName('reviewFine')
            panel.addWidget(done)
        layout.addWidget(box)

        changes = data['changes'][:6]
        if changes:
            rows = [[c['name'], money(c['current']), money(c['usual']), money(c['delta'], signed=True), c['status']] for c in changes]
            hidden = len(data['changes']) - len(changes)
            self.result_table(layout, 'Что изменилось в расходах', ['Категория', 'За месяц', 'Обычно', 'Отклонение', 'Оценка'], rows,
                              'reviewChanges', (1, 2, 3), [((i, j), c['tone']) for i, c in enumerate(changes) for j in (3, 4)], caption=(
                                  (f'Показаны шесть самых больших отклонений, ещё {hidden} — в «Сводной». ' if hidden else '') +
                                  'Обычно — среднее за до трёх предыдущих месяцев с расходами. Отклонение заметно, если оно больше 20 % и '
                                  'больше 1 000 ₸.' + (' Пока месяц идёт, отмечается только превышение.' if partial else '')))
        else:
            box, panel = card(padding=16)
            self.card_header(panel, 'Что изменилось в расходах')
            panel.addWidget(label('Заметных отклонений от обычного уровня нет.' if data['previous'] else
                                  'Сравнивать пока не с чем: нет предыдущих месяцев с расходами.', 'muted', True))
            layout.addWidget(box)

        marked = data['over'] + data['near']
        if marked:
            rows = [[item['name'], money(item['limit']), money(item['spent']), money(-item['delta']),
                     budget_status(item['spent'], item['limit'])[0]] for item in marked]
            fine = data['limits'] - len(marked)
            self.result_table(layout, 'Лимиты', ['Категория', 'Лимит', 'Потрачено', 'Остаток', 'Статус'], rows, 'reviewLimits', (1, 2, 3),
                              [((i, j), 'danger' if item in data['over'] else 'warning') for i, item in enumerate(marked) for j in (3, 4)],
                              caption=f'Остальные лимиты соблюдены: {fine}.' if fine else '')

    def review_step(self, step, data):
        """Совет: заголовок, пояснение, подпись кнопки и действие."""
        kind = step['kind']

        def budget():
            self.month = date.today().replace(day=1)  # лимит прошлого месяца менять поздно
            self.open_analytics('budget')

        if kind == 'deficit':
            return ('Расходы больше доходов', f"Не хватило {money(step['amount'])}: эта сумма ушла из прежних накоплений. Проверьте, "
                    'на сколько месяцев хватит денег и что можно сократить.', 'Если доход упадёт', lambda: self.open_decision('drop'))
        if kind == 'over':
            names = ', '.join(f"«{item['name']}» на {money(item['delta'])}" for item in step['lines'][:3])
            more = len(step['lines']) - 3
            return ('Разберитесь с превышенными лимитами', names + (f' и ещё {more}' if more > 0 else '') +
                    ('. До конца месяца лучше не тратить по этим категориям.' if data['partial'] else
                     '. Решите, что реальнее: тратить меньше или поднять лимит.'), 'Открыть бюджет', budget)
        if kind == 'near':
            names = ', '.join(f"«{item['name']}» — {money(-item['delta'])}" for item in step['lines'][:3])
            return 'Следите за лимитами', f'До лимита осталось: {names}.', 'Открыть бюджет', budget
        if kind == 'growth':
            line = step['line']

            def records():
                self.op_filters = self.default_filters()
                self.op_filters.update(kind='expense', category_id=line['key'])
                self.go('operations')

            return (f"Проверьте «{line['name']}»", (
                f"Потрачено {money(line['current'])}, раньше трат по этой категории не было." if not line['usual'] else
                f"Потрачено {money(line['current'])}, обычно {money(line['usual'])}.") +
                ' Лимита на эту категорию нет: если траты повторятся, установите его.', 'Открыть операции', records)
        if kind == 'limits':
            return ('Установите лимиты', 'Лимитов на этот месяц нет. С ними программа заранее предупредит о перерасходе.',
                    'Открыть бюджет', budget)
        return ('Отложите остаток', f"{money(step['amount'])} из доходов месяца не потрачено и не отложено. Часть можно перевести в цель.",
                'Открыть цели', lambda: self.go('goals'))

    def accuracy_page(self, layout):
        """Прогноз расходов, проверенный на прошлых месяцах: каждый предсказан только по более ранним."""
        today = date.today()
        history = [(r['month'], r['expense']) for r in self.store.monthly_totals(today.replace(day=1), 12) if r['expense']]
        result = forecast_accuracy(history)
        if result is None:
            panel, box = card(padding=8)
            box.addWidget(empty_state(
                self.colors, 'chart-column', 'Проверить прогноз пока не на чем',
                f'Нужны расходы за {ACCURACY_START + 1} завершённых месяца, сейчас есть {len(history)}. Добавьте прошлые месяцы из выписки '
                'банка — и программа сравнит свой прогноз с тем, что было на самом деле.',
                button('Импорт выписки', lambda: self.safe(self.import_statement), 'primary', 'accuracyImport')))
            layout.addWidget(panel)
            return
        rows, methods, best = result['rows'], result['methods'], result['best']
        trend, last, checks = methods['trend'], methods['last'], len(rows)

        def percent(value):
            return f'{value}'.replace('.', ',') + ' %'

        self.metric_row(layout, [
            ('Средняя ошибка прогноза', percent(trend['share']), f"Проверено {checks} {plural(checks, 'месяц', 'месяца', 'месяцев')}", None, 'accuracyShare'),
            ('Ошибка в деньгах', rough(trend['amount']), 'В среднем за месяц', None, 'accuracyAmount'),
            (f'Прогноз на {today:%m.%Y}', rough(trend['next']), f"Обычно ± {rough(trend['amount'])}", None, 'accuracyNext'),
            ('Ошибка «как в прошлом месяце»', percent(last['share']), 'Самый простой способ, для сравнения', None, 'accuracyLast'),
        ])
        if trend['share'] < last['share']:
            text = (f"Прогноз полезен: он ошибается на {percent(trend['share'])}, а если просто взять прошлый месяц — "
                    f"на {percent(last['share'])}.")
        elif trend['share'] == last['share']:
            text = f"Прогноз и простое «как в прошлом месяце» ошибаются одинаково — на {percent(trend['share'])}."
        else:
            text = (f"На ваших данных прогноз по тренду ошибается сильнее, чем простое «как в прошлом месяце»: {percent(trend['share'])} "
                    f"против {percent(last['share'])}. Так бывает, когда расходы скачут: тренд принимает скачок за рост или спад.")
        if methods[best]['share'] < trend['share']:
            text += (f" Точнее всего — «{methods[best]['title'].lower()}»: {percent(methods[best]['share'])}, "
                     f"на {today:%m.%Y} это {rough(methods[best]['next'])}.")
        if checks < 3:
            text += f" Проверок пока {checks}, поэтому вывод предварительный."
        self.conclusion(layout, text, trend['share'] <= last['share'], 'accuracyConclusion')

        graph, g = card(padding=16)
        legend = []
        for caption, color in [('Прогноз', self.colors['accent']), ('На самом деле', self.colors['chart_other'])]:
            mark = label('●')
            mark.setStyleSheet(f'color:{color};')
            legend.extend([mark, label(caption, 'caption')])
        self.card_header(g, 'Прогноз и настоящие расходы', *legend)
        g.addWidget(FlowChart(self.colors, [f"{r['month']:%m.%Y}" for r in rows],
                              [[r['values']['trend']['value'] for r in rows], [r['fact'] for r in rows]],
                              captions=('Прогноз', 'На самом деле'), unit=''))
        layout.addWidget(graph)

        def cell(item):
            share = item['share'].quantize(Decimal('1'), ROUND_HALF_UP)
            sign = '' if not share else '+' if item['delta'] > 0 else '−'
            return f"{rough(item['value'])}  ·  {sign}{share} %"

        lines = [[f"{r['month']:%m.%Y}", rough(r['fact']), *(cell(r['values'][key]) for key in methods)] for r in rows]
        lines.append(['Средняя ошибка', '', *(percent(m['share']) for m in methods.values())])
        self.result_table(layout, 'Прогноз по месяцам', ['Месяц', 'Расходы'] + [m['title'] for m in methods.values()], lines, 'accuracyTable',
                          (1, 2, 3, 4), [((len(rows), 2 + list(methods).index(best)), 'good')], current=len(rows), caption=(
                              'Каждый месяц предсказан только по более ранним — так, как если бы его ещё не было. После точки — отклонение от '
                              'настоящих расходов. Ошибка = |прогноз − расходы| / расходы, внизу среднее по месяцам. «Линейный тренд» — кнопка '
                              '«Прогноз расходов» в «Обзоре», «Среднее за 3 месяца» берёт прогноз в «Платежах».'))

    def set_pivot_kind(self, kind):
        self.pivot_kind = kind
        self.go('analytics')

    def pivot_page(self, layout):
        data = pivot_table(self.store.category_months(self.month, 6), self.month, self.pivot_kind, date.today())
        expense = self.pivot_kind == 'expense'
        total, lines, months = data['total'], data['lines'], data['months']
        partial = data['partial']
        usual_title = 'Обычно за месяц'
        usual_note = f"Среднее за {data['previous']} пред. мес." if data['previous'] else 'Нет предыдущих месяцев с записями'
        shifted = sum(item['status'] == ('Выше обычного' if expense else 'Ниже обычного') for item in lines)
        self.metric_row(layout, [
            (f"{'Расходы' if expense else 'Доходы'} за {self.month:%m.%Y}", money(total['current']),
             'Месяц ещё идёт' if partial else 'Завершённый месяц', None, 'pivotCurrent'),
            (usual_title, '—' if total['usual'] is None else money(total['usual']), usual_note),
            ('Отклонение', '—' if total['delta'] is None else money(total['delta'], signed=True),
             'Минус — запас до обычного уровня' if partial else 'Месяц минус обычный уровень',
             total['tone'] if total['tone'] != 'muted' else None, 'pivotDelta'),
            ('Выше обычного' if expense else 'Ниже обычного', f'{shifted} из {len(lines)}', 'Категорий с заметным отклонением',
             'danger' if shifted else None),
        ])
        box, panel = card(padding=16)
        self.card_header(panel, 'Категории по месяцам, ₸', label('«Экспорт» вверху сохраняет эту таблицу', 'caption'))
        if not lines:
            panel.addWidget(label(f"За эти шесть месяцев {'расходов' if expense else 'доходов'} нет.", 'muted'))
            layout.addWidget(box)
            return
        names = ['янв', 'фев', 'мар', 'апр', 'май', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек']
        headers = ['Категория'] + [f'{names[m.month - 1]} {m.year}' for m in months] + ['Обычно', 'Отклонение', 'Оценка']

        def cells(item):
            values = [money(v, currency=False) if v else '—' for v in item['values']]
            usual = '—' if item['usual'] is None else money(item['usual'], currency=False)
            delta = '—' if item['delta'] is None else money(item['delta'], signed=True, currency=False)
            return [item['name'], *values, usual, delta, item['status']]

        right = tuple(range(1, len(months) + 3))
        view = table(headers, [(item['key'], cells(item)) for item in lines + [total]], select=True, name='pivotTable',
                     right=right, stretch=0)
        view.setFixedHeight(38 * (len(lines) + 1) + 42)
        peak = max(max(item['values']) for item in lines) or 1
        low, high = QColor(self.colors['heat_low']), QColor(self.colors['heat_high'])
        current = len(months)
        for i, item in enumerate(lines + [total]):
            if item is total:
                bold = QFont(view.font())
                bold.setBold(True)
                for j in range(len(headers)):
                    view.item(i, j).setFont(bold)
            else:
                for j, value in enumerate(item['values'], start=1):
                    if value:
                        # Тепловая шкала от heat_low к heat_high по доле от наибольшей суммы.
                        share = value / peak
                        view.item(i, j).setBackground(QColor.fromRgbF(*(a + (b - a) * share for a, b in zip(
                            low.getRgbF()[:3], high.getRgbF()[:3]))))
            color = QColor(self.colors[item['tone']])
            for j in (current, len(headers) - 2, len(headers) - 1):
                if item['tone'] != 'muted':
                    view.item(i, j).setForeground(color)
            view.item(i, current).setToolTip('Выбранный месяц')

        def open_cell(row, column):
            if row >= len(lines) or not 1 <= column <= len(months):
                return
            self.op_filters = self.default_filters()
            self.op_filters.update(kind=self.pivot_kind, category_id=lines[row]['key'])
            self.month = months[column - 1]
            self.go('operations')

        view.cellDoubleClicked.connect(lambda row, column: self.safe(lambda: open_cell(row, column)))
        panel.addWidget(view)
        panel.addWidget(label('Обычно — среднее за до трёх предыдущих месяцев с записями. Отклонение заметно, если оно больше '
                              '20 % и больше 1 000 ₸. В текущем месяце отмечается только превышение обычного уровня. Чем насыщеннее '
                              'ячейка, тем больше сумма. Двойной щелчок по сумме открывает операции категории за этот месяц.',
                              'caption', True))
        layout.addWidget(box)

    # --- Отчёт в PDF -------------------------------------------------------------------------

    def report_button(self):
        widget = button('Отчёт PDF', lambda: self.safe(self.report_form), name='reportPdf')
        widget.setIcon(icon('file-text', self.colors['text']))
        return widget

    def report_form(self):
        today = date.today()
        periods = [(f"{period_title('month', self.month).capitalize()}", ('month', self.month))]
        periods += [(f'{year} год', ('year', date(year, 1, 1))) for year in (self.month.year, self.month.year - 1)]
        form = Form(self, 'Отчёт в PDF', 'Итоги, графики, расходы по категориям, лимиты и цели. '
                    'Остатки на счетах и в целях — на сегодняшний день.', 'Сохранить PDF')
        period = form.add('Период', combo(periods))
        period.setObjectName('reportPeriod')
        listing = form.add('Состав', QCheckBox('Список операций (для отчёта за месяц)'))
        listing.setChecked(True)
        recipient = copy = None
        if self.mail_ready():
            copy = form.add('', QCheckBox(f"Отправить копию на {self.user['email']}"))
            copy.setObjectName('reportCopy')
        elif self.in_cloud:
            form.fields.addRow('', label('Чтобы получать отчёты письмом, укажите и подтвердите почту в «Профиле».', 'caption', True))
        elif mail_available():
            recipient = form.add('Отправить на почту', field(self.user['email'] or '', 'reportMail', 'Необязательно'))

        def save():
            kind, start = period.currentData()
            path, _ = QFileDialog.getSaveFileName(self, 'Сохранить отчёт', f"MoneyTwin-{start:%Y-%m}.pdf" if kind == 'month'
                                                  else f'MoneyTwin-{start.year}.pdf', 'PDF (*.pdf)')
            if not path:
                raise UserError('Выберите, куда сохранить отчёт.')
            if not path.lower().endswith('.pdf'):
                path += '.pdf'
            self.save_report(path, kind, start, listing.isChecked(), today)
            if copy is not None and copy.isChecked():
                with TemporaryDirectory(prefix='moneytwin-mail-') as folder:
                    stamp = f'{start:%Y-%m}' if kind == 'month' else f'{start.year}'
                    letter = Path(folder) / f'MoneyTwin-{stamp}.pdf'  # имя файла пользователя может быть любым
                    letter.write_bytes(Path(path).read_bytes())
                    self.store.send_report(letter, f'Отчёт MoneyTwin — {period_title(kind, start)}')
                saved['mailed'] = True
            if recipient is not None and recipient.text().strip():
                send_mail(recipient.text(), f"Отчёт MoneyTwin — {period_title(kind, start)}", 'Отчёт MoneyTwin во вложении.', path)
                saved['mailed'] = True
            saved['path'] = path

        saved = {}
        if form.run(save):
            self.notify(f"Отчёт сохранён: {Path(saved['path']).name}" + (' и отправлен' if saved.get('mailed') else '') + '.')

    def save_report(self, path, kind, start, operations=True, today=None):
        today = today or date.today()
        store = self.store
        if getattr(store, 'cloud', False):
            store = CloudView(store, store.batch(report_plan(kind, start, today)))
        try:
            return write_report(path, report_data(store, kind, start, today, operations), self.app.font().family())
        except OSError as error:
            raise UserError('Не удалось сохранить PDF. Закройте файл, если он открыт, или выберите другую папку.') from error

    def export_analytics(self):
        if self.analytics_tab != 'pivot':
            self.export(self.store.operations(self.month))
            return
        self.export_pivot(pivot_table(self.store.category_months(self.month, 6), self.month, self.pivot_kind, date.today()))

    def export_pivot(self, data):
        path, format_name = QFileDialog.getSaveFileName(self, 'Выгрузить сводную', f'MoneyTwin-сводная-{self.month:%Y-%m}.xlsx',
                                                      'Книга Excel (*.xlsx);;CSV (*.csv)')
        if not path:
            return
        if Path(path).suffix.lower() not in ('.csv', '.xlsx'):
            path += '.csv' if format_name.startswith('CSV') else '.xlsx'
        export_pivot(path, data)
        self.notify(f"Сводная выгружена: {len(data['lines'])} категорий.")

    def open_analytics(self, tab):
        self.analytics_tab = tab
        self.go('analytics')

    def budget_page(self, layout):
        limits = self.store.budgets(self.month)
        total_limit = sum(row['limit_minor'] for row in limits)
        spent = sum(int(row['spent']) for row in limits)
        self.metric_row(layout, [('Общий лимит', money(total_limit)), ('Потрачено по лимитам', money(spent)),
                                 ('Остаток лимитов', money(total_limit - spent))])
        box, panel = card('Бюджет по категориям', padding=16)
        if not limits:
            panel.addWidget(label('Установите лимит для категории расходов.', 'muted'))
        else:
            rows = []
            for item in limits:
                cost, limit = int(item['spent']), item['limit_minor']
                status, _ = budget_status(cost, limit)
                rows.append((item['category_id'], [item['category'], money(limit), money(cost), money(limit - cost), status, '']))
            view = table(['Категория', 'Лимит', 'Потрачено', 'Остаток', 'Статус', 'Прогресс'],
                         rows, select=True, name='budgetTable', stretch=4)
            view.setMinimumHeight(min(380, 38 * len(limits) + 42))
            for i, item in enumerate(limits):
                wrapper = QWidget()
                row = QHBoxLayout(wrapper)
                row.setContentsMargins(8, 0, 8, 0)
                row.addWidget(progress(int(item['spent']), item['limit_minor']), 1)
                row.addWidget(label(f"{item['spent'] / item['limit_minor']:.0%}", 'caption'))
                view.setCellWidget(i, 5, wrapper)
                _, tone = budget_status(int(item['spent']), item['limit_minor'])
                view.item(i, 4).setForeground(QColor(self.colors[tone]))
            panel.addWidget(view)
            actions = QHBoxLayout()
            actions.addStretch()

            def selected():
                return next(item for item in limits if item['category_id'] == selection(view))

            actions.addWidget(button('Изменить', lambda: self.safe(lambda: self.budget_form(selected()))))
            actions.addWidget(button('Удалить лимит', lambda: self.safe(lambda: self.remove_budget(selected())), 'danger'))
            panel.addLayout(actions)
        layout.addWidget(box)

    def budget_form(self, item=None):
        form = Form(self, 'Изменить лимит' if item else 'Установить лимит', f'Месяц: {self.month:%m.%Y}.')
        options = [(r['name'], r['id']) for r in self.store.categories('expense')]
        if item and not any(i == item['category_id'] for _, i in options):
            options.append((item['category'] + ' (архив)', item['category_id']))
        category = form.add('Категория расходов', combo(options, item['category_id'] if item else None))
        category.setEnabled(item is None)
        limit = form.add('Лимит, ₸', field(money(item['limit_minor'], currency=False) if item else '', 'budgetLimit'))
        if form.run(lambda: self.store.save_budget(category.currentData(), self.month, minor(limit.text()))):
            self.build_shell()
            self.notify('Лимит сохранён.')

    def remove_budget(self, item):
        if self.confirm('Удалить лимит?', item['category'], 'Удалить'):
            self.store.delete_budget(item['category_id'], self.month)
            self.build_shell()
            self.notify('Лимит удалён.')

    def notifications(self):
        today = date.today()
        payments = []
        for item in self.store.recurring():
            if item['next_on'] <= today + timedelta(days=3):
                left = (item['next_on'] - today).days
                when = (f"просрочен с {item['next_on']:%d.%m}" if left < 0 else 'сегодня' if left == 0
                        else 'завтра' if left == 1 else f"через {left} дн. ({item['next_on']:%d.%m})")
                payments.append(f"{item['name']}: {money(item['amount_minor'])} — {when}.")
        limits = [f"{row['category']}: лимит превышен на {money(row['spent'] - row['limit_minor'])}."
                  for row in self.store.budgets(self.month) if row['spent'] > row['limit_minor']]
        if not payments and not limits:
            self.notify('Ближайших платежей и превышений лимитов нет.')
            return
        parts = (['Ближайшие платежи:'] + payments if payments else []) + (['', 'Лимиты:'] + limits if limits else [])
        target = 'payments' if payments else 'budget'
        if self.confirm('Уведомления', '\n'.join(parts).strip(), 'Открыть платежи' if payments else 'Открыть бюджет'):
            self.go('payments') if target == 'payments' else self.open_analytics('budget')

    def forecast(self):
        current = date.today().replace(day=1)
        totals = defaultdict(int)
        expenses = self.store.operations(kind='expense')
        for op in expenses:
            month = op['happened_on'].replace(day=1)
            if month < current:
                totals[month] += op['amount_minor']
        months = sorted(totals)[-6:]
        series = [totals[month] for month in months]
        forecast = linear_forecast(series)
        categories = defaultdict(int)
        for op in expenses:
            if op['happened_on'].replace(day=1) in months:
                categories[op['category']] += op['amount_minor']
        category, cost = max(categories.items(), key=lambda item: item[1])
        history = ', '.join(f'{m:%m.%Y} — {money(v)}' for m, v in zip(months, series))
        QMessageBox.information(self, 'Прогноз расходов',
                         f'Прогноз на {current:%m.%Y}: {money(forecast)}\n\n'
                         f'Линейная модель обучена на {len(series)} завершённых месяцах: {history}. '
                         'Она продолжает наблюдаемый тренд, поэтому точность зависит от истории.\n\n'
                         f'Начните проверку плана с категории «{category}»: на неё пришлось {money(cost)} за эти месяцы.')

    # --- Профиль ----------------------------------------------------------------------------

    def settings_card(self, title, icon_name, status='', good=False):
        """Карточка «Профиля»: значок в плитке, название и, если есть, состояние справа."""
        box, panel = card(padding=16)
        head = QHBoxLayout()
        head.setSpacing(10)
        tile = QLabel()
        tile.setProperty('role', 'tile')
        tile.setFixedSize(32, 32)
        tile.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tile.setPixmap(icon(icon_name, self.colors['accent']).pixmap(18, 18))
        head.addWidget(tile)
        head.addWidget(label(title, 'heading'))
        head.addStretch()
        if status:
            pill = label(status, 'pill')
            pill.setProperty('tone', 'good' if good else '')
            pill.setFixedHeight(24)
            head.addWidget(pill)
        panel.addLayout(head)
        return box, panel

    def page_profile(self, layout):
        self.screen_title(layout, 'Профиль', 'Личные данные, счета и настройки')
        layout.addWidget(self.identity_card())
        layout.addWidget(self.accounts_card())
        grid = QGridLayout()
        grid.setSpacing(16)
        for i, box in enumerate((self.appearance_card(), self.ai_profile_card(), self.phone_card(), self.backup_card())):
            grid.addWidget(box, i // 2, i % 2)
        for column in (0, 1):
            grid.setColumnStretch(column, 1)
        layout.addLayout(grid)
        layout.addWidget(self.guidance_card())

    def identity_card(self):
        """Кто вошёл: инициалы, имя, логин с ролью, почта и действия с аккаунтом."""
        box, panel = card(padding=20)
        row = QHBoxLayout()
        row.setSpacing(16)
        mark = avatar(self.user['name'], 64)
        mark.setObjectName('profileAvatar')
        row.addWidget(mark)
        about = QVBoxLayout()
        about.setSpacing(3)
        name = label(self.user['name'], 'name', True)
        name.setObjectName('profileName')
        about.addWidget(name)
        about.addWidget(label(f"{self.user['login']} · {ROLES[self.user['role']]}", 'muted'))
        address = self.user['email']
        verified = self.user.get('email_verified')
        if not address:
            mail_text = 'Электронная почта не указана' + (' — без неё не восстановить пароль' if self.in_cloud else '')
        elif self.in_cloud:
            mail_text = f"{address} · {'почта подтверждена' if verified else 'почта не подтверждена'}"
        else:
            mail_text = address
        mail_label = label(mail_text, 'caption', True)
        mail_label.setObjectName('profileEmail')
        about.addWidget(mail_label)
        row.addLayout(about, 1)
        row.addWidget(button('Изменить профиль', lambda: self.safe(self.profile_form)))
        row.addWidget(button('Сменить пароль', lambda: self.safe(self.password_form)))
        panel.addLayout(row)
        if self.in_cloud and address and not verified:
            confirm = QHBoxLayout()
            confirm.addWidget(label('Подтвердите почту: на неё придёт код, если вы забудете пароль.', 'muted', True), 1)
            confirm.addWidget(button('Подтвердить почту', lambda: self.safe(self.verify_email), 'primary', 'verifyEmail'))
            panel.addLayout(confirm)
        return box

    def accounts_card(self):
        box, panel = self.settings_card('Счета и наличные', 'wallet')
        rows = self.store.accounts()

        def free_text(r):
            own = money(r['balance'], code=r['currency'])
            rate = (self.rates or {}).get(r['currency'])
            return f'{own} ≈ {rough(to_tenge(r["balance"], rate))}' if r['currency'] != 'KZT' and rate else own

        def chosen():
            return next(row for row in rows if row['id'] == selection(view))

        panel.itemAt(0).layout().addWidget(button('+  Добавить счёт', lambda: self.safe(self.account_form), 'primary', 'addAccount'))
        view = table(['Название', 'Тип', 'Валюта', 'Начальный', 'В целях', 'Свободно', 'Видно семье'],
                     [(r['id'], [r['name'], ACCOUNT_KINDS[r['kind']], r['currency'], money(r['opening_minor'], code=r['currency']),
                                 money(r['in_goals']), free_text(r), 'Да' if r['shared'] else '—']) for r in rows],
                     select=True, name='accountsTable', right=(3, 4, 5), stretch=0)
        view.setFixedHeight(38 * min(8, len(rows)) + 46)
        view.cellDoubleClicked.connect(lambda *_: self.safe(lambda: self.account_form(chosen())))
        panel.addWidget(view)
        actions = QHBoxLayout()
        hint = label('Выберите счёт, чтобы изменить или удалить его. Валютный счёт входит в общий баланс по курсу НБ РК.', 'caption', True)
        actions.addWidget(hint, 1)
        edit = button('Изменить счёт', lambda: self.safe(lambda: self.account_form(chosen())), name='editAccount')
        remove = button('Удалить счёт', lambda: self.safe(lambda: self.delete_account(chosen())), 'danger', 'deleteAccount')

        def refresh():
            for widget in (edit, remove):
                widget.setEnabled(bool(view.selectedItems()))

        view.itemSelectionChanged.connect(refresh)
        refresh()
        actions.addWidget(remove)
        actions.addWidget(edit)
        panel.addLayout(actions)
        return box

    def backup_card(self):
        box, panel = self.settings_card('Резервная копия', 'folder-archive')
        panel.addWidget(label('Все ваши записи одним файлом. Его можно восстановить здесь, на другом компьютере или в облаке. '
                              'Пароль и настройки профиля в копию не входят.', 'caption', True))
        panel.addStretch()
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(button('Восстановить из копии', lambda: self.safe(self.restore_form), name='restoreBackup'))
        buttons.addWidget(button('Сохранить копию', lambda: self.safe(self.save_backup), 'primary', 'saveBackup'))
        panel.addLayout(buttons)
        return box

    # --- Резервная копия -------------------------------------------------------------------------

    def current_backup(self):
        return make_backup(self.store.backup(), self.user, datetime.now())

    def save_backup(self, path=None):
        if path is None:
            path, _ = QFileDialog.getSaveFileName(self, 'Сохранить резервную копию', f'MoneyTwin-копия-{date.today():%Y-%m-%d}.json',
                                                  'Резервная копия MoneyTwin (*.json)')
            if not path:
                return None
        data = self.current_backup()
        try:
            write_backup(path, data)
        except OSError as error:
            raise UserError('Не удалось сохранить файл. Выберите другую папку.') from error
        n = counts(data)
        self.notify(f"Копия сохранена: операций {n['operations']}, переводов {n['transfers']}, целей {n['goals']}.")
        return data

    def prepare_restore(self, path):
        data = read_backup(path)
        adapted, replaced = adapt_categories(data, self.store.categories(active_only=False))
        if self.in_cloud and len(json.dumps(adapted, ensure_ascii=False).encode('utf-8')) > 950_000:
            raise UserError('Копия больше 1 МБ — облако примет её только по частям. Восстановите её в локальной базе.')
        return data, adapted, replaced

    def apply_restore(self, adapted, folder):
        """Перед заменой текущие записи сохраняются в отдельный файл рядом с копией."""
        safety = Path(folder) / f'MoneyTwin-до-восстановления-{datetime.now():%Y-%m-%d-%H%M%S}.json'
        try:
            write_backup(safety, self.current_backup())
        except OSError as error:
            raise UserError('Не удалось сохранить копию текущих данных рядом с файлом. Перенесите копию в папку, доступную для записи.') from error
        self.store.restore_backup(adapted)
        return safety

    def restore_form(self, path=None):
        if path is None:
            path, _ = QFileDialog.getOpenFileName(self, 'Восстановить из копии', '', 'Резервная копия MoneyTwin (*.json)')
            if not path:
                return
        data, adapted, replaced = self.prepare_restore(path)
        created = data.get('created', '')[:16].replace('T', ' ')
        owner = data.get('user') or {}
        form = Form(self, 'Восстановить из копии',
                    f"Копия от {created}, владелец — {owner.get('name', '?')} ({owner.get('login', '?')}). Все ваши текущие записи "
                    'будут заменены записями из копии. Перед заменой MoneyTwin сохранит текущие данные в файл рядом с копией.',
                    'Восстановить')
        form.save.setProperty('variant', 'danger')
        now, then = counts(self.current_backup()), counts(adapted)
        view = table(['Раздел', 'Сейчас', 'В копии'], [(name, [title, str(now[name]), str(then[name])]) for name, title in TITLES.items()],
                     name='restoreCounts', right=(1, 2), stretch=0)
        view.setFixedHeight(38 * len(TITLES) + 40)
        form.fields.addRow(view)
        if owner.get('login') and owner.get('login') != self.user['login']:
            form.fields.addRow(label(f"Копия сделана под другим логином ({owner['login']}): её записи станут вашими.", 'error', True))
        if replaced:
            moves = '; '.join(f'«{old}» ({KINDS[kind].lower()}) → «{new}»' for old, kind, new in replaced)
            form.fields.addRow(label(f'Таких категорий в этой базе нет, записи перейдут в другие: {moves}.', 'caption', True))
        done = {}

        def restore():
            done['safety'] = self.apply_restore(adapted, Path(path).parent)

        if form.run(restore):
            self.build_shell()
            self.notify(f"Данные восстановлены. Прежние записи сохранены в {done['safety'].name}.")

    def appearance_card(self):
        """Оформление: светлая или тёмная тема «Графит» и акцентный цвет (хранится на этом компьютере)."""
        box, panel = self.settings_card('Оформление', 'palette')
        themes = QHBoxLayout()
        themes.setSpacing(6)
        themes.addWidget(label('Тема', 'muted'))
        themes.addSpacing(12)
        for key, title in (('light', 'Светлая'), ('dark', 'Тёмная')):
            choice = button(title, lambda *_, key=key: self.safe(lambda: self.set_theme_name(key)), 'tab', f'theme_{key}')
            choice.setProperty('current', self.theme_name == key)
            themes.addWidget(choice)
        themes.addStretch()
        panel.addLayout(themes)
        accents = QHBoxLayout()
        accents.setSpacing(6)
        accents.addWidget(label('Акцент', 'muted'))
        accents.addSpacing(4)
        for key, (title, *_rest) in ACCENTS.items():
            swatch = button('', lambda *_, key=key: self.safe(lambda: self.set_accent(key)), 'swatch', f'accent_{key}')
            swatch.setProperty('current', self.accent_name == key)
            swatch.setStyleSheet(f"background:{palette(self.theme_name, key)['action']};")
            swatch.setToolTip(title)
            swatch.setAccessibleName(f'Акцент: {title}')
            accents.addWidget(swatch)
        accents.addStretch()
        panel.addLayout(accents)
        panel.addWidget(label(f'Выбран «{ACCENTS[self.accent_name][0]}»: этим цветом окрашены кнопки, меню и графики. '
                              'Доходы и расходы всегда зелёные и красные.', 'caption', True))
        panel.addStretch()
        return box

    def profile_form(self):
        form = Form(self, 'Редактировать профиль')
        name = form.add('Имя', field(self.user['name']))
        email = form.add('Электронная почта', field(self.user['email']))
        if form.run(lambda: self.store.change_profile(name.text(), email.text())):
            changed = email.text().strip().casefold() != (self.user['email'] or '').casefold()
            self.build_shell()
            self.notify('Профиль сохранён. Подтвердите новую почту кнопкой «Подтвердить почту».'
                        if self.in_cloud and changed and email.text().strip() else 'Профиль сохранён.')

    def password_form(self):
        form = Form(self, 'Сменить пароль')
        previous = form.add('Текущий пароль', field())
        password = form.add('Новый пароль', field())
        repeat = form.add('Повтор пароля', field())
        for widget in (previous, password, repeat):
            widget.setEchoMode(QLineEdit.EchoMode.Password)
            widget.setMaxLength(128)

        def save():
            if password.text() != repeat.text():
                raise UserError('Пароли не совпадают.')
            self.store.change_password(previous.text(), password.text())

        if form.run(save):
            self.notify('Пароль изменён.')

    def account_form(self, account=None):
        form = Form(self, 'Изменить счёт' if account else 'Добавить счёт')
        name = form.add('Название', field(account['name'] if account else ''))
        kind = form.add('Где хранятся деньги', combo([(v, k) for k, v in ACCOUNT_KINDS.items()], account['kind'] if account else None))
        currency = form.add('Валюта', combo([(f'{title} ({code})', code) for code, (title, _) in CURRENCIES.items()],
                                            account['currency'] if account else 'KZT'))
        currency.setObjectName('accountCurrency')
        amount = form.add('Начальный остаток', field(money(account['opening_minor'], currency=False) if account else '0'))
        shared = form.add('Семья', QCheckBox('Видно семье: участники видят остаток и операции по счёту'))
        shared.setObjectName('accountShared')
        shared.setChecked(bool(account and account['shared']))
        currency.currentIndexChanged.connect(lambda _: form.fields.labelForField(amount).setText(
            f'Начальный остаток, {CURRENCIES[currency.currentData()][1]}'))
        form.fields.labelForField(amount).setText(f'Начальный остаток, {CURRENCIES[currency.currentData()][1]}')
        if form.run(lambda: self.store.save_account(name.text(), kind.currentData(), minor(amount.text(), zero=True),
                                                   account['id'] if account else None, currency.currentData(), shared.isChecked())):
            self.build_shell()
            self.notify('Счёт сохранён.')

    def delete_account(self, account):
        usage = self.store.account_usage(account['id'])
        parts = [f'{count} {plural(count, *forms)}' for count, forms in (
            (usage['operations'], ('доход или расход', 'дохода или расхода', 'доходов и расходов')),
            (usage['goal_moves'], ('перевод в цель или из цели', 'перевода в цель или из цели', 'переводов в цель или из цели')),
            (usage['transfers'], ('перевод между счетами', 'перевода между счетами', 'переводов между счетами')),
            (usage['recurring'], ('регулярный платёж', 'регулярных платежа', 'регулярных платежей'))) if count]
        if parts:
            text = (f"Счёт «{account['name']}» удалится вместе со всеми записями по нему: {', '.join(parts)}. "
                    'Остатки других счетов, цели, доходы и расходы изменятся так, будто этих записей не было. '
                    'Вернуть их можно только из резервной копии (карточка «Резервная копия» ниже).')
        else:
            text = f"Счёт «{account['name']}» будет удалён. Записей по нему нет."
        if not self.confirm('Удалить счёт', text, 'Удалить'):
            return
        self.store.delete_account(account['id'])
        self.build_shell()
        self.notify('Счёт удалён.')

    # --- Поиск ------------------------------------------------------------------------------

    def global_search(self, query):
        query = query.strip()
        if not query:
            raise UserError('Введите текст для поиска.')
        result = [('operation', row, f"{row['category']} · {row['memo']}", amount_text(row))
                  for row in self.store.operations(query=query)]
        result.extend(('goal', row, row['name'], money(row['target_minor'])) for row in self.store.goals()
                      if query.casefold() in row['name'].casefold())
        result.extend(('category', row, row['name'], KINDS[row['kind']]) for row in self.store.categories(active_only=False)
                      if query.casefold() in row['name'].casefold())
        if not result:
            self.notify('Ничего не найдено.')
            return
        types = {'operation': 'Операция', 'goal': 'Цель', 'category': 'Категория'}
        dialog = QDialog(self)
        dialog.setWindowTitle('Результаты поиска')
        dialog.resize(640, 390)
        content = QVBoxLayout(dialog)
        content.setContentsMargins(20, 20, 20, 20)
        content.addWidget(label('Результаты поиска', 'heading'))
        view = table(['Раздел', 'Запись', 'Сумма / тип'], [(i, [types[k], title, info])
                     for i, (k, _, title, info) in enumerate(result)], select=True, stretch=1)
        content.addWidget(view)
        view.selectRow(0)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(button('Закрыть', dialog.reject))
        actions.addWidget(button('Открыть', dialog.accept, 'primary'))
        content.addLayout(actions)
        view.cellDoubleClicked.connect(lambda *_: dialog.accept())
        if dialog.exec() == QDialog.DialogCode.Accepted:
            kind, row, *_ = result[selection(view)]
            if kind == 'operation':
                self.operation_details(row)
            elif kind == 'goal':
                self.go('goals')
                self.goal_form(row)
            else:
                self.op_filters = self.default_filters()
                self.op_filters.update(category_id=row['id'], all_time=True)
                self.go('operations')
