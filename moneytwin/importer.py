"""Окно импорта выписки Kaspi: предпросмотр строк, выбор счетов и категорий, загрузка одной транзакцией."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QGridLayout, QHBoxLayout, QHeaderView, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)

from .finance import UserError, money
from .statement import CASH_SOURCES, guess_category, mark_duplicates, pattern_key, suggest
from .widgets import ALIGN_RIGHT, button, combo, label


TRANSFERS = {'to_cash': ('card', 'cash'), 'from_cash': ('cash', 'card'),
             'to_deposit': ('card', 'deposit'), 'from_deposit': ('deposit', 'card')}
HEADERS = ['Дата', 'Сумма', 'В выписке', 'Детали', 'Запись в MoneyTwin']


class StatementDialog(QDialog):
    def __init__(self, window, statement):
        super().__init__(window)
        self.window, self.store, self.statement = window, window.store, statement
        self.setWindowTitle('Импорт выписки Kaspi')
        self.resize(1080, 720)
        self.result = None
        accounts = window.tenge_accounts()  # выписка Kaspi — в тенге
        self.names = {a['id']: a['name'] for a in accounts}
        self.new_names = {'new:card': statement.title, 'new:deposit': 'Kaspi Депозит', 'new:cash': 'Наличные'}
        categories = [c for c in self.store.categories(active_only=True)]
        self.choices = {kind: [(c['name'], c['id']) for c in categories if c['kind'] == kind] for kind in ('income', 'expense')}
        self.by_name = {(c['kind'], c['name']): c['id'] for c in categories}
        self.import_rules = {(r['pattern'], r['kind']): r['category_id'] for r in self.store.import_rules()}
        # Счёта «Наличные» ещё нет — наличные, скорее всего, не ведутся: снятия сразу расход.
        has_cash = any(a['kind'] == 'cash' for a in accounts)
        self.plan = suggest(statement, self.import_rules, self.by_name, cash_as_flow=not has_cash)
        self.rules = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(12)
        layout.addWidget(label(f'Импорт выписки {statement.title}', 'heading'))
        income = sum(r.amount for r in statement.rows if r.incoming)
        layout.addWidget(label(
            f"{statement.start:%d.%m.%Y} – {statement.end:%d.%m.%Y} · строк: {len(statement.rows)} · "
            f"остаток {money(statement.opening)} → {money(statement.closing)}. Итоги сверены с банком: "
            f"поступления {money(income, signed=True)}, списания {money(statement.closing - statement.opening - income)}.",
            'muted', True))

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        card_default = next((a['id'] for a in accounts if statement.card and statement.card in a['name']
                             or 'kaspi gold' in a['name'].casefold()), 'new:card')
        self.card = combo([(f"Новый счёт «{statement.title}» с остатком {money(statement.opening)}", 'new:card'),
                           *[(a['name'], a['id']) for a in accounts]], card_default)
        cash = next((a['id'] for a in accounts if a['kind'] == 'cash'), 'new:cash')
        self.cash = combo([*[(a['name'], a['id']) for a in accounts], ('Новый счёт «Наличные»', 'new:cash'),
                           ('Не загружать', None)], cash)
        deposit = next((a['id'] for a in accounts if 'депозит' in a['name'].casefold()), 'new:deposit')
        self.deposit = combo([('Новый счёт «Kaspi Депозит»', 'new:deposit'), *[(a['name'], a['id']) for a in accounts],
                              ('Не загружать', None)], deposit)
        for row, (caption, control, hint) in enumerate([
                ('Счёт карты', self.card, 'Покупки, переводы, пополнения'),
                ('Наличные', self.cash, 'Банкомат: перевод на этот счёт'),
                ('Депозит Kaspi', self.deposit, 'Свой депозит: перевод')]):
            control.setAccessibleName(caption)
            grid.addWidget(label(caption), row, 0)
            grid.addWidget(control, row, 1)
            grid.addWidget(label(hint, 'muted'), row, 2)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        self.cash_flow = QCheckBox('Снятие наличных — сразу расход, внесение — доход (без счёта «Наличные»)')
        self.cash_flow.setObjectName('cashAsFlow')
        self.cash_flow.setToolTip('Выписка не знает, на что потрачены снятые деньги. Без галочки они остаются на счёте «Наличные».')
        self.cash_flow.setChecked(not has_cash)
        layout.addWidget(self.cash_flow)

        self.view = QTableWidget(len(self.plan), len(HEADERS))
        self.view.setObjectName('statementTable')
        self.view.setHorizontalHeaderLabels(HEADERS)
        self.view.verticalHeader().hide()
        self.view.verticalHeader().setDefaultSectionSize(38)
        self.view.setAlternatingRowColors(True)
        self.view.setShowGrid(False)
        self.view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        header = self.view.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.view.horizontalHeaderItem(1).setTextAlignment(ALIGN_RIGHT)
        self.combos = {}
        for i, item in enumerate(self.plan):
            row = item['row']
            day = QTableWidgetItem(f'{row.day:%d.%m.%Y}')
            day.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            self.view.setItem(i, 0, day)
            amount = QTableWidgetItem(money(row.signed, signed=True))
            amount.setTextAlignment(ALIGN_RIGHT)
            amount.setForeground(QColor(window.colors['good' if row.incoming else 'danger']))
            self.view.setItem(i, 1, amount)
            self.view.setItem(i, 2, QTableWidgetItem(row.operation))
            self.view.setItem(i, 3, QTableWidgetItem(row.details))
            self.record_cell(i)
        self.view.itemChanged.connect(lambda *_: self.update_totals())
        layout.addWidget(self.view, 1)

        self.duplicates = label('', 'muted', True)
        layout.addWidget(self.duplicates)
        self.totals = label('', None, True)
        self.totals.setObjectName('statementTotals')
        layout.addWidget(self.totals)
        self.error = label('', 'error', True)
        self.error.setObjectName('formError')
        layout.addWidget(self.error)
        actions = QHBoxLayout()
        actions.addWidget(label('Изменённая категория запоминается для таких же строк в следующих выписках.', 'muted'))
        actions.addStretch()
        actions.addWidget(button('Отмена', self.reject))
        self.save = button('Загрузить', self.load, 'primary', 'importStatement')
        actions.addWidget(self.save)
        layout.addLayout(actions)

        for control in (self.card, self.cash, self.deposit):
            control.currentIndexChanged.connect(lambda _: self.window.safe(self.refresh))
        self.cash_flow.toggled.connect(lambda _: self.window.safe(self.switch_cash))
        self.switch_cash()

    def record_cell(self, i):
        """Столбец «Запись в MoneyTwin»: список категорий у дохода и расхода, подпись у перевода."""
        item = self.plan[i]
        self.combos.pop(i, None)
        self.view.removeCellWidget(i, 4)
        if item['action'] in ('income', 'expense'):
            box = combo(self.choices[item['action']], item['category_id'])
            box.setAccessibleName(f'Категория строки {i + 1}')
            box.currentIndexChanged.connect(lambda _, index=i: self.category_changed(index))
            self.combos[i] = box
            self.view.setItem(i, 4, None)
            self.view.setCellWidget(i, 4, box)
        else:
            self.view.setItem(i, 4, QTableWidgetItem(''))

    def switch_cash(self):
        """Галочка «снятие наличных — сразу расход»: строки банкомата становятся доходом и расходом или переводами."""
        flow = self.cash_flow.isChecked()
        self.cash.setEnabled(not flow)
        for i, item in enumerate(self.plan):
            row = item['row']
            if row.source not in CASH_SOURCES:
                continue
            action = ('income' if row.incoming else 'expense') if flow else ('from_cash' if row.incoming else 'to_cash')
            if action != item['action']:
                item['action'] = action
                item['category_id'] = (guess_category(row, self.import_rules, self.by_name)
                                       if action in ('income', 'expense') else None)
                self.record_cell(i)
        self.refresh()

    # --- Состояние таблицы -----------------------------------------------------------------------

    def account_name(self, ref):
        return self.new_names.get(ref) or self.names.get(ref, '')

    def links(self):
        return {'card': self.card.currentData(), 'cash': self.cash.currentData(), 'deposit': self.deposit.currentData()}

    def refresh(self):
        """Пересчитать дубликаты для выбранного счёта карты и подписи переводов."""
        links = self.links()
        card = links['card']
        existing = [] if isinstance(card, str) else self.store.operations(account_id=card)
        mark_duplicates(self.plan, existing, card)
        self.view.blockSignals(True)
        muted = QColor(self.window.colors['muted'])
        for i, item in enumerate(self.plan):
            if item['action'] in TRANSFERS:
                source, destination = (links[side] for side in TRANSFERS[item['action']])
                text = (f'Перевод: {self.account_name(source)} → {self.account_name(destination)}'
                        if source is not None and destination is not None else 'Не загружается')
                self.view.item(i, 4).setText(text)
            linked = item['action'] not in TRANSFERS or all(links[s] is not None for s in TRANSFERS[item['action']])
            check = self.view.item(i, 0)
            check.setCheckState(Qt.CheckState.Checked if linked and not item['duplicate'] else Qt.CheckState.Unchecked)
            check.setToolTip('Эта строка уже есть на счёте' if item['duplicate'] else '')
            for column in (0, 2, 3, 4):
                cell = self.view.item(i, column)
                if cell is not None:
                    cell.setForeground(muted if item['duplicate'] else self.view.palette().text().color())
            if i in self.combos:
                self.combos[i].setEnabled(not item['duplicate'])
        self.view.blockSignals(False)
        repeated = sum(item['duplicate'] for item in self.plan)
        self.duplicates.setText(f'Уже загружено раньше: {repeated} — отметки с этих строк сняты.' if repeated else
                                'Отметьте строки, которые нужно загрузить. Повторы на выбранном счёте ищутся автоматически.')
        self.update_totals()

    def category_changed(self, index):
        item = self.plan[index]
        category = self.combos[index].currentData()
        key = (pattern_key(item['row'].details), item['action'])
        self.rules[key] = category
        for i, other in enumerate(self.plan):  # такие же строки получают ту же категорию
            if i != index and other['action'] == item['action'] and pattern_key(other['row'].details) == key[0]:
                box = self.combos[i]
                box.blockSignals(True)
                box.setCurrentIndex(box.findData(category))
                box.blockSignals(False)
        self.update_totals()

    def checked(self):
        return [item for i, item in enumerate(self.plan) if self.view.item(i, 0).checkState() == Qt.CheckState.Checked]

    def update_totals(self):
        chosen = self.checked()
        income = sum(item['row'].amount for item in chosen if item['action'] == 'income')
        expense = sum(item['row'].amount for item in chosen if item['action'] == 'expense')
        moves = sum(item['action'] in TRANSFERS for item in chosen)
        self.totals.setText(f'К загрузке: {len(chosen) - moves} доходов и расходов, {moves} переводов между счетами  ·  '
                            f'Доходы {money(income, signed=True)}  ·  Расходы {money(-expense)}')
        self.save.setEnabled(bool(chosen))

    # --- Загрузка --------------------------------------------------------------------------------

    def payload(self):
        links = self.links()
        rows, used = [], set()
        for index, item in enumerate(self.plan):
            if self.view.item(index, 0).checkState() != Qt.CheckState.Checked:
                continue
            row = item['row']
            if item['action'] in TRANSFERS:
                source, destination = (links[side] for side in TRANSFERS[item['action']])
                if source is None or destination is None:
                    continue
                if source == destination:
                    raise UserError('Счёт карты и счёт для банкомата или депозита должны быть разными.')
                rows.append({'kind': 'transfer', 'amount': row.amount, 'day': row.day, 'memo': row.details,
                             'source': source, 'destination': destination})
                used.update((source, destination))
            else:
                rows.append({'kind': item['action'], 'amount': row.amount, 'day': row.day, 'memo': row.details,
                             'account': links['card'], 'category_id': self.combos[index].currentData()})
                used.add(links['card'])
        if not rows:
            raise UserError('Отметьте хотя бы одну строку.')
        fresh = {key: {'name': self.new_names[key], 'kind': 'other' if key == 'new:deposit' else
                       'cash' if key == 'new:cash' else 'bank',
                       'opening': self.statement.opening if key == 'new:card' else 0}
                 for key in used if isinstance(key, str)}
        rules = [{'pattern': pattern, 'kind': kind, 'category_id': category}
                 for (pattern, kind), category in self.rules.items() if pattern]
        return rows, rules, fresh

    def load(self):
        try:
            rows, rules, fresh = self.payload()
            self.result = self.store.import_statement(rows, rules, fresh)
        except UserError as error:
            self.error.setText(str(error))
            return
        card = self.card.currentData()
        self.result['card'] = self.result['accounts'].get(card, card)
        self.accept()


def reconcile_text(store, statement, result):
    """Сообщение после импорта: сколько загружено и совпал ли остаток счёта карты с банком."""
    text = f"Загружено: {result['operations']} доходов и расходов, {result['transfers']} переводов."
    balance = next((a['balance'] for a in store.accounts() if a['id'] == result['card']), None)
    if balance is None:
        return text
    if balance == statement.closing:
        return f'{text} Остаток счёта {money(balance)} совпадает с банком на {statement.end:%d.%m.%Y}.'
    return (f'{text} Остаток счёта в MoneyTwin {money(balance)}, в банке на {statement.end:%d.%m.%Y} — '
            f'{money(statement.closing)}. Разница: записи вне выписки или другой начальный остаток.')
