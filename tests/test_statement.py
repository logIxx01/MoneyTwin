"""Подбор категорий для строк выписки Kaspi (moneytwin/statement.py). Строки вымышленные."""
from datetime import date

import pytest

from moneytwin.finance import CATEGORIES
from moneytwin.statement import StatementRow, guess_category, pattern_key

ALL = {(kind, name): index for index, (name, kind) in enumerate(CATEGORIES, start=1)}
NAME = {index: name for (_, name), index in ALL.items()}


def row(operation, details, incoming=False):
    return StatementRow(date(2026, 12, 20), 150_000, incoming, operation, details)


@pytest.mark.parametrize('operation, details, expected', [
    ('Покупка', 'LC WAIKIKI', 'Одежда и обувь'),
    ('Покупка', 'Pull&Bear', 'Одежда и обувь'),
    ('Покупка', 'SNEAKERROOM', 'Одежда и обувь'),
    ('Покупка', 'Coffee Boom', 'Кафе и рестораны'),
    ('Покупка', 'ИП SYGANAK happy cake', 'Кафе и рестораны'),
    ('Покупка', 'PINDUODUO (-150,00 HKD)', 'Покупки онлайн'),
    ('Покупка', 'Xiaomi Official Store', 'Покупки онлайн'),
    ('Покупка', 'ТОО Kaspi Travel', 'Транспорт'),
    ('Покупка', 'YANDEX.GO', 'Транспорт'),
    ('Покупка', 'Qmart мини маркет', 'Продукты'),
    ('Покупка', 'GOOGLE *YouTube', 'Связь и подписки'),
    ('Покупка', 'ИП Неизвестный', 'Другое'),
    ('Разное', 'Комиссия за перевод на карту др. банка', 'Комиссии банка'),
    ('Перевод', 'Айсулу Д.', 'Переводы людям'),
])
def test_expense_categories(operation, details, expected):
    assert NAME[guess_category(row(operation, details), {}, ALL)] == expected


def test_refund_is_not_salary():
    refund = row('Покупка', 'ТОО Kaspi Travel', incoming=True)
    assert NAME[guess_category(refund, {}, ALL)] == 'Возвраты'
    # В базе, где администратор ещё не добавил «Возвраты», запасная — «Переводы от людей», а не «Зарплата».
    old = {key: value for key, value in ALL.items() if key[1] != 'Возвраты'}
    assert NAME[guess_category(refund, {}, old)] == 'Переводы от людей'


def test_missing_new_category_falls_back_to_other():
    old = {key: value for key, value in ALL.items() if key[1] not in ('Одежда и обувь', 'Комиссии банка')}
    assert NAME[guess_category(row('Покупка', 'LC WAIKIKI'), {}, old)] == 'Другое'
    assert NAME[guess_category(row('Разное', 'Комиссия за перевод'), {}, old)] == 'Другое'


def test_own_rule_wins():
    rules = {(pattern_key('LC WAIKIKI'), 'expense'): ALL[('expense', 'Развлечения')]}
    assert NAME[guess_category(row('Покупка', 'LC WAIKIKI'), rules, ALL)] == 'Развлечения'


class _Statement:
    def __init__(self, rows):
        self.rows = rows


def test_cash_as_flow():
    """Галочка «снятие наличных — сразу расход»: банкомат без счёта «Наличные»."""
    from moneytwin.statement import suggest
    rows = [row('Снятие', 'Банкомат Kaspi'), row('Пополнение', 'Через банкомат Kaspi', incoming=True),
            row('Перевод', 'Kaspi Депозит')]
    assert [item['row'].source for item in suggest(_Statement(rows), {}, ALL)][:2] == ['withdrawal', 'cash_in']
    plain = suggest(_Statement(rows), {}, ALL)
    assert [item['action'] for item in plain[:2]] == ['to_cash', 'from_cash']
    flow = suggest(_Statement(rows), {}, ALL, cash_as_flow=True)
    assert [item['action'] for item in flow[:2]] == ['expense', 'income']
    assert [NAME[item['category_id']] for item in flow[:2]] == ['Снятие наличных', 'Внесение наличных']
    # Без новых категорий в облаке — запасные «Другое» и «Переводы от людей».
    old = {key: index for key, index in ALL.items() if key[1] not in ('Снятие наличных', 'Внесение наличных')}
    fallback = suggest(_Statement(rows), {}, old, cash_as_flow=True)
    assert [NAME[item['category_id']] for item in fallback[:2]] == ['Другое', 'Переводы от людей']
