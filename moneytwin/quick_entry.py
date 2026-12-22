"""Быстрый ввод операций с клавиатуры, как в Excel: Tab — следующая ячейка, Enter — следующая строка,
Ctrl+V — вставка строк из Excel или текстового файла. Сохранение — одной транзакцией через import_statement."""
import re
from datetime import date, timedelta

from PySide6.QtCore import QStringListModel, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (QAbstractItemDelegate, QAbstractItemView, QApplication, QCompleter, QDialog, QHBoxLayout,
                               QHeaderView, QLineEdit, QStyledItemDelegate, QTableWidget, QTableWidgetItem, QVBoxLayout)
from shiboken6 import isValid

from .finance import KINDS, UserError, minor, money
from .widgets import button, label

COLUMNS = ['Дата', 'Тип', 'Категория', 'Счёт', 'Сумма, ₸', 'Комментарий']
DAY, KIND, CATEGORY, ACCOUNT, AMOUNT, MEMO = range(6)
KIND_WORDS = {'расход': 'expense', 'р': 'expense', '-': 'expense', '−': 'expense',
              'доход': 'income', 'д': 'income', '+': 'income'}


def parse_day(text, today):
    """Дата из ячейки: 10.12.2026, 10.12.26, 10.12 (текущий год), 2026-12-10, «сегодня», «вчера»."""
    raw = text.strip().lower()
    if raw in ('сегодня', 'с'):
        return today
    if raw in ('вчера', 'в'):
        return today - timedelta(days=1)
    try:
        if match := re.fullmatch(r'(\d{4})-(\d{1,2})-(\d{1,2})', raw):
            return date(int(match[1]), int(match[2]), int(match[3]))
        if match := re.fullmatch(r'(\d{1,2})[./](\d{1,2})(?:[./](\d{2}|\d{4}))?', raw):
            year = int(match[3]) if match[3] else today.year
            return date(year + 2000 if year < 100 else year, int(match[2]), int(match[1]))
    except ValueError:
        pass
    raise UserError('Дата: например 10.12.2026, «сегодня» или «вчера».')


def pick(text, names, what):
    """Название из списка без учёта регистра; можно ввести начало или часть, если она подходит одному варианту."""
    raw = text.strip().casefold()
    if not raw:
        raise UserError(f'Укажите {what}.')
    exact = [name for name in names if name.casefold() == raw]
    if exact:
        return exact[0]
    near = [name for name in names if name.casefold().startswith(raw)] or [name for name in names if raw in name.casefold()]
    if len(near) == 1:
        return near[0]
    raise UserError(f'{what.capitalize()} «{text.strip()}» не найден{"а" if what == "категорию" else ""}.' if not near
                    else f'Уточните {what}: подходят {", ".join(near[:4])}.')


def parse_row(cells, categories, accounts, today):
    """Строка таблицы → запись для import_statement. Знак суммы задаёт тип: −5 200 — расход, +90 000 — доход."""
    amount_text = re.sub(r'[\s₸]', '', cells[AMOUNT])
    kind_text = cells[KIND].strip().casefold()
    errors = {}
    if amount_text[:1] and amount_text[:1] in '-−+':
        kind = 'income' if amount_text[0] == '+' else 'expense'
        amount_text = amount_text[1:]
    elif kind_text in KIND_WORDS:
        kind = KIND_WORDS[kind_text]
    else:
        kind = 'expense'
        errors[KIND] = 'Тип: «Расход» или «Доход».'
    values = {'kind': kind, 'memo': cells[MEMO].strip()}
    for column, read in ((DAY, lambda: parse_day(cells[DAY], today)),
                         (AMOUNT, lambda: minor(amount_text)),
                         (CATEGORY, lambda: categories[kind][pick(cells[CATEGORY], list(categories[kind]), 'категорию')]),
                         (ACCOUNT, lambda: accounts[pick(cells[ACCOUNT], list(accounts), 'счёт')])):
        try:
            values[column] = read()
        except UserError as error:
            errors[column] = str(error)
    if len(values['memo']) > 500:
        errors[MEMO] = 'Комментарий длиннее 500 символов.'
    if errors:
        return None, errors
    return {'kind': kind, 'amount': values[AMOUNT], 'day': values[DAY], 'memo': values['memo'],
            'category_id': values[CATEGORY], 'account': values[ACCOUNT]}, {}


def split_clipboard(text):
    """Текст из Excel: строки через перевод строки, ячейки через табуляцию (или «;»). Строка заголовков пропускается."""
    lines = [line for line in text.replace('\r\n', '\n').replace('\r', '\n').split('\n') if line.strip()]
    separator = '\t' if any('\t' in line for line in lines) else ';' if any(';' in line for line in lines) else '\t'
    rows = [[cell.strip().strip('"') for cell in line.split(separator)] for line in lines]
    if rows and any(cell.casefold() in ('дата', 'сумма', 'сумма, ₸', 'категория') for cell in rows[0]):
        rows = rows[1:]
    return rows


class CellEditor(QStyledItemDelegate):
    """Поле ввода с подсказками: для типа, категории (своего типа) и счёта."""

    def __init__(self, table, choices):
        super().__init__(table)
        self.table, self.choices = table, choices

    def createEditor(self, parent, option, index):
        editor = QLineEdit(parent)
        options = self.choices(index.row(), index.column())
        if options:
            completer = QCompleter(QStringListModel(options, editor), editor)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            completer.setFilterMode(Qt.MatchFlag.MatchContains)
            completer.setMaxVisibleItems(12)
            popup = completer.popup()
            popup.setObjectName('cellPopup')
            popup.setUniformItemSizes(True)
            # Список не уже самого длинного варианта: QCompleter сам ставит ширину по ячейке.
            popup.setMinimumWidth(max(editor.fontMetrics().horizontalAdvance(o) for o in options) + 48)
            editor.setCompleter(completer)

            def show_choices():
                # Список вариантов открывается сразу: пустая ячейка или готовое значение показывают все варианты,
                # начатый ввод — подходящие.
                if isValid(editor) and editor.isVisible():
                    text = editor.text().strip()
                    completer.setCompletionPrefix('' if text.casefold() in {o.casefold() for o in options} else text)
                    completer.complete()

            def chosen(_text):
                # Щелчок по варианту сразу записывает его в ячейку.
                def finish():
                    if not isValid(editor) or not editor.isVisible():
                        return  # Enter в списке уже закрыл редактор
                    completer.popup().hide()
                    self.commitData.emit(editor)
                    self.closeEditor.emit(editor, QAbstractItemDelegate.EndEditHint.NoHint)
                QTimer.singleShot(0, finish)

            completer.activated.connect(chosen)
            QTimer.singleShot(0, show_choices)
        return editor

    def destroyEditor(self, editor, index):
        # Список подсказок закрывается вместе с ячейкой, иначе он перехватит клавиши следующей ячейки.
        completer = editor.completer() if isinstance(editor, QLineEdit) else None
        if completer is not None:
            completer.popup().hide()
        super().destroyEditor(editor, index)


class EntryTable(QTableWidget):
    """Таблица с поведением Excel: Enter — вниз (на последней строке — новая строка), Ctrl+V — вставка, Delete — очистка."""

    def __init__(self, dialog):
        super().__init__(0, len(COLUMNS))
        self.dialog = dialog
        self.setObjectName('quickTable')
        self.setHorizontalHeaderLabels(COLUMNS)
        self.verticalHeader().setDefaultSectionSize(34)
        self.verticalHeader().setMinimumWidth(32)
        # Как в Excel: ввод с клавиатуры сразу начинает правку ячейки, F2 или двойной щелчок — правку без очистки.
        triggers = QAbstractItemView.EditTrigger
        self.setEditTriggers(triggers.AnyKeyPressed | triggers.EditKeyPressed | triggers.DoubleClicked)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ContiguousSelection)
        self.setTabKeyNavigation(True)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column, width in enumerate((110, 90, 170, 160, 120)):
            self.setColumnWidth(column, width)
        header.setSectionResizeMode(MEMO, QHeaderView.ResizeMode.Stretch)

    def closeEditor(self, editor, hint):
        # Enter в ячейке подтверждает ввод и переходит на строку ниже, как в Excel.
        if hint == QAbstractItemDelegate.EndEditHint.SubmitModelCache:
            super().closeEditor(editor, QAbstractItemDelegate.EndEditHint.NoHint)
            self.dialog.next_row()
            return
        super().closeEditor(editor, hint)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Paste):
            self.dialog.paste(QApplication.clipboard().text())
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.state() != QAbstractItemView.State.EditingState:
            self.dialog.next_row()
            return
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.state() != QAbstractItemView.State.EditingState:
            for item in self.selectedItems():
                item.setText('')
            return
        super().keyPressEvent(event)


HINT = ('Tab — следующая ячейка, Enter — строка ниже (на последней строке добавляется новая, дата, тип и счёт '
        'переносятся). Ctrl+V вставляет строки из Excel в порядке столбцов, начиная с выбранной ячейки. '
        'Сумма со знаком «−» — расход, с «+» — доход. Категорию и счёт можно начать вводить: появятся подсказки.')


class QuickEntryDialog(QDialog):
    def __init__(self, window, categories, accounts, default_day, default_account=None, title='Быстрый ввод',
                 heading='Быстрый ввод операций', hint=HINT):
        super().__init__(window)
        self.window, self.today = window, date.today()
        self.categories = {kind: {c['name']: c['id'] for c in categories if c['kind'] == kind and c['active']} for kind in KINDS}
        self.accounts = {a['name']: a['id'] for a in accounts}
        self.default_day = default_day
        self.default_account = next((a['name'] for a in accounts if a['id'] == default_account), accounts[0]['name'])
        self.records, self.saved = [], 0
        self.setWindowTitle(title)
        self.resize(1000, 560)
        body = QVBoxLayout(self)
        body.setContentsMargins(22, 20, 22, 20)
        body.setSpacing(10)
        body.addWidget(label(heading, 'heading'))
        body.addWidget(label(hint, 'caption', True))
        self.table = EntryTable(self)
        self.table.setItemDelegate(CellEditor(self.table, self.choices))
        self.table.itemChanged.connect(lambda _: self.validate())
        body.addWidget(self.table, 1)
        self.status = label('', 'muted', True)
        self.status.setObjectName('quickStatus')
        body.addWidget(self.status)
        actions = self.actions = QHBoxLayout()
        actions.addWidget(button('Удалить строку', self.remove_rows, name='quickRemove'))
        if getattr(window, 'in_cloud', False):
            actions.addWidget(button('Подобрать категории (ИИ)', lambda: window.safe(lambda: window.ai_fill_categories(self)),
                                     name='aiCategories'))
        actions.addStretch()
        actions.addWidget(button('Отмена', self.reject))
        self.save_button = button('Сохранить', self.save, 'primary', 'quickSave')
        self.save_button.setAutoDefault(False)
        actions.addWidget(self.save_button)
        body.addLayout(actions)
        self.add_row()
        self.table.setCurrentCell(0, CATEGORY)

    # --- Строки ------------------------------------------------------------------------------

    def choices(self, row, column):
        if column == KIND:
            return list(KINDS.values())
        if column == ACCOUNT:
            return list(self.accounts)
        if column == CATEGORY:
            kind = KIND_WORDS.get(self.text(row, KIND).casefold(), 'expense')
            return list(self.categories[kind])
        return []

    def text(self, row, column):
        item = self.table.item(row, column)
        return item.text() if item else ''

    def add_row(self, source=None):
        row = self.table.rowCount()
        previous = source if source is not None else row - 1
        defaults = {DAY: f'{self.default_day:%d.%m.%Y}', KIND: KINDS['expense'], ACCOUNT: self.default_account}
        if previous >= 0:
            defaults = {column: self.text(previous, column) or value for column, value in defaults.items()}
        self.table.blockSignals(True)
        self.table.insertRow(row)
        for column in range(len(COLUMNS)):
            item = QTableWidgetItem(defaults.get(column, ''))
            if column == AMOUNT:
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(row, column, item)
        self.table.blockSignals(False)
        self.validate()
        return row

    def blank(self, row):
        return not any(self.text(row, column).strip() for column in (CATEGORY, AMOUNT, MEMO))

    def next_row(self):
        row, column = self.table.currentRow(), max(self.table.currentColumn(), 0)
        if row == self.table.rowCount() - 1:
            if self.blank(row):
                return
            self.add_row()
            column = CATEGORY
        self.table.setCurrentCell(row + 1, column)

    def remove_rows(self):
        if self.table.state() == QAbstractItemView.State.EditingState:
            self.table.setFocus()
        rows = sorted({index.row() for index in self.table.selectedIndexes()} or {self.table.currentRow()}, reverse=True)
        for row in rows:
            if row >= 0:
                self.table.removeRow(row)
        if not self.table.rowCount():
            self.add_row()
        self.validate()

    def paste(self, text):
        rows = split_clipboard(text)
        if not rows:
            return
        start_row, start_column = max(self.table.currentRow(), 0), max(self.table.currentColumn(), 0)
        self.table.blockSignals(True)
        for offset, cells in enumerate(rows):
            row = start_row + offset
            if row >= self.table.rowCount():
                self.table.blockSignals(False)
                self.add_row(source=row - 1)
                self.table.blockSignals(True)
            for shift, value in enumerate(cells[:len(COLUMNS) - start_column]):
                self.table.item(row, start_column + shift).setText(value)
        self.table.blockSignals(False)
        self.validate()

    # --- Проверка и сохранение ------------------------------------------------------------------

    def validate(self):
        self.records, errors, bad_rows = [], 0, 0
        danger = QColor(self.window.colors['danger'])
        tint = QColor(danger)
        tint.setAlpha(40)
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            cells = [self.text(row, column) for column in range(len(COLUMNS))]
            record, problems = (None, {}) if self.blank(row) else parse_row(cells, self.categories, self.accounts, self.today)
            for column in range(len(COLUMNS)):
                item = self.table.item(row, column)
                item.setBackground(tint if column in problems else QColor(0, 0, 0, 0))
                item.setForeground(danger if column in problems else QColor(self.window.colors['text']))
                item.setToolTip(problems.get(column, ''))
            if problems:
                bad_rows += 1
                errors += len(problems)
            elif record:
                self.records.append(record)
        self.table.blockSignals(False)
        total = sum(r['amount'] if r['kind'] == 'income' else -r['amount'] for r in self.records)
        if bad_rows:
            self.status.setText(f'Строк с ошибками: {bad_rows}. Наведите курсор на красную ячейку, чтобы увидеть подсказку.')
            self.status.setStyleSheet(f'color:{danger.name()};')
        else:
            self.status.setText(f'Готово к сохранению: {len(self.records)} · итог {money(total, signed=True)}' if self.records
                                else 'Заполните хотя бы одну строку: категория и сумма.')
            self.status.setStyleSheet('')
        self.save_button.setEnabled(bool(self.records) and not bad_rows)
        self.save_button.setText(f'Сохранить ({len(self.records)})' if self.records and not bad_rows else 'Сохранить')
        return not bad_rows

    def save(self):
        if not self.validate() or not self.records:
            return
        try:
            self.saved = self.window.store.import_statement(self.records)['operations']
        except UserError as error:
            self.status.setText(str(error))
            self.status.setStyleSheet(f"color:{self.window.colors['danger']};")
            return
        self.accept()
