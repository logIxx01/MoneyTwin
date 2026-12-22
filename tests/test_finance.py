"""Бизнес-логика без базы: суммы, сроки, прогнозы, калькуляторы решений, сводная, экспорт."""
import csv
from datetime import date, timedelta
from decimal import Decimal

import pytest

from moneytwin.finance import (month_review, deposit_choice, forecast_accuracy, forecast_margin, GOAL_METHODS, GOAL_RULES, choice_stability, choice_switches, choose, purchase_choice, purchase_cushion, purchase_gap, purchase_money,
                               purchase_options,
                               UserError, amount_text, annuity, budget_status, cash_forecast, compare_deposits,
                               credit_or_save, deposit_plan, export_operations, export_pivot, from_tenge, goal_priorities, goal_status, income_drop,
                               linear_forecast, minor, money, month_bounds, months_count, next_due, percent,
                               pivot_table, purchase_plan, signed_minor, split_month, to_tenge, value_summary, week_totals)


# --- Суммы -------------------------------------------------------------------------------------

@pytest.mark.parametrize('text, cents', [('1500', 150_000), ('1 500,5', 150_050), ('0.01', 1), ('2 000 000.99', 200_000_099)])
def test_minor_parses_tenge_to_tiyn(text, cents):
    assert minor(text) == cents


@pytest.mark.parametrize('text', ['0', '-5', '1.234', 'abc', '', '1e5', '99999999999999999'])
def test_minor_rejects_bad_amounts(text):
    with pytest.raises(UserError):
        minor(text)


def test_minor_allows_zero_only_when_asked():
    assert minor('0', zero=True) == 0


def test_money_formatting():
    assert money(150_050) == '1 500,50 ₸'
    assert money(-100_000) == '−1 000 ₸'
    assert money(100_000, signed=True) == '+1 000 ₸'
    assert money(0, signed=True) == '0 ₸'
    assert money(12_345, code='USD') == '123,45 $'
    assert money(150_000, currency=False) == '1 500'


def test_signed_minor_and_amount_text():
    assert signed_minor('income', 100) == 100
    assert signed_minor('from_goal', 100) == 100
    assert signed_minor('expense', 100) == -100
    assert signed_minor('to_goal', 100) == -100
    assert signed_minor('transfer', 100) == 0
    assert amount_text({'kind': 'transfer', 'amount_minor': 500_000}) == '5 000 ₸'
    exchange = {'kind': 'transfer', 'amount_minor': 4_700_000, 'currency': 'KZT', 'received_minor': 10_000, 'to_currency': 'USD'}
    assert amount_text(exchange) == '47 000 ₸ → 100 $'
    usd = {'kind': 'expense', 'amount_minor': 470_000, 'foreign_minor': 1_000, 'currency': 'USD'}
    assert amount_text(usd) == '−10 $ (−4 700 ₸)'


def test_currency_conversion_rounds_to_tiyn():
    assert to_tenge(100, Decimal('470.55')) == 47_055
    assert to_tenge(1, '0.005') == 0
    assert from_tenge(47_055, '470.55') == 100


# --- Даты и сроки ------------------------------------------------------------------------------

def test_month_bounds_across_year():
    assert month_bounds(date(2026, 12, 18)) == (date(2026, 12, 1), date(2027, 1, 1))
    assert month_bounds(date(2027, 2, 28)) == (date(2027, 2, 1), date(2027, 3, 1))


def test_next_due_keeps_anchor_day():
    first = next_due(date(2027, 1, 31), 'month', 31)
    assert first == date(2027, 2, 28)
    assert next_due(first, 'month', 31) == date(2027, 3, 31)
    assert next_due(date(2026, 12, 31), 'month', 31) == date(2027, 1, 31)
    assert next_due(date(2026, 12, 18), 'week', 18) == date(2026, 12, 25)
    assert next_due(date(2028, 2, 29), 'year', 29) == date(2029, 2, 28)
    assert next_due(date(2031, 2, 28), 'year', 29) == date(2032, 2, 29)


def test_goal_status_and_budget_status():
    assert goal_status({'target_minor': 100_000, 'saved_minor': 10_000, 'due_on': date(2027, 3, 31)}, date(2026, 12, 18)) == (90_000, 30_000)
    # Срок прошёл: всё оставшееся — за один месяц; перевыполненная цель — ноль.
    assert goal_status({'target_minor': 100_000, 'saved_minor': 0, 'due_on': date(2026, 1, 1)}, date(2026, 12, 18)) == (100_000, 100_000)
    assert goal_status({'target_minor': 100, 'saved_minor': 500, 'due_on': date(2027, 1, 1)}, date(2026, 12, 18)) == (0, 0)
    assert budget_status(79, 100)[1] == 'muted'
    assert budget_status(80, 100)[1] == 'warning'
    assert budget_status(100, 100)[1] == 'warning'
    assert budget_status(101, 100)[1] == 'danger'


# --- Прогнозы ----------------------------------------------------------------------------------

def test_linear_forecast():
    assert linear_forecast([100, 200, 300]) == 400
    assert linear_forecast([500, 500, 500, 500]) == 500
    assert linear_forecast([300, 200, 100]) == 0  # прогноз не уходит в минус
    with pytest.raises(UserError):
        linear_forecast([100, 200])


def test_cash_forecast_daily_spending_and_gap():
    today = date(2026, 12, 18)
    result = cash_forecast(10_000, [], [36_500], today, days=30)
    assert result['daily'] == 1_200  # 36 500 × 12 / 365
    assert result['points'][0] == (today, 10_000)
    assert result['points'][1] == (today + timedelta(days=1), 8_800)
    assert result['gap']['day'] == today + timedelta(days=9)  # 10 000 − 9 × 1 200 < 0
    assert result['low'] == result['points'][-1]


def test_cash_forecast_regular_payments_and_overdue():
    today = date(2026, 12, 18)
    rent = {'id': 1, 'kind': 'expense', 'amount_minor': 50_000, 'cadence': 'month', 'next_on': date(2026, 12, 10), 'anchor_day': 10}
    salary = {'id': 2, 'kind': 'income', 'amount_minor': 80_000, 'cadence': 'month', 'next_on': date(2026, 12, 25), 'anchor_day': 25}
    result = cash_forecast(100_000, [rent, salary], [50_000], today, days=40)
    # Обычные траты = средние расходы − регулярные; здесь всё уходит на аренду, переменных трат нет.
    assert result['variable'] == 0 and result['daily'] == 0
    overdue = [e for e in result['events'] if e['overdue']]
    assert len(overdue) == 1 and overdue[0]['day'] == today
    assert result['points'][0][1] == 50_000
    assert dict(result['points'])[date(2026, 12, 25)] == 130_000
    assert dict(result['points'])[date(2027, 1, 10)] == 80_000
    assert result['gap'] is None


def test_week_totals_buckets():
    ops = [{'kind': 'expense', 'amount_minor': 1, 'happened_on': date(2026, 12, d), 'category': 'A'} for d in (1, 4, 5, 11, 12, 18, 19, 25, 26, 31)]
    ops.append({'kind': 'income', 'amount_minor': 7, 'happened_on': date(2026, 12, 3), 'category': 'Зарплата'})
    ops.append({'kind': 'to_goal', 'amount_minor': 99, 'happened_on': date(2026, 12, 3), 'category': 'Цель'})
    incomes, expenses, categories = week_totals(ops)
    assert expenses == [2, 2, 2, 2, 2]
    assert incomes == [7, 0, 0, 0, 0]
    assert dict(categories) == {'A': 10}


# --- Сводная -----------------------------------------------------------------------------------

def pivot_rows(values):
    return [{'kind': 'expense', 'month': m, 'category_id': 1, 'category': 'Продукты', 'total': v} for m, v in values.items()]


def test_pivot_usual_level_and_threshold():
    today = date(2026, 12, 18)
    history = {date(2026, 8, 1): 100_000, date(2026, 9, 1): 100_000, date(2026, 10, 1): 100_000}
    # Отклонение ровно 1 000 ₸ при обычных 1 000 ₸ — ещё «как обычно», на тиын больше — уже выше.
    same = pivot_table(pivot_rows({**history, date(2026, 11, 1): 200_000}), date(2026, 11, 1), 'expense', today)
    line = same['lines'][0]
    assert (line['usual'], line['delta'], line['status']) == (100_000, 100_000, 'Как обычно')
    higher = pivot_table(pivot_rows({**history, date(2026, 11, 1): 200_100}), date(2026, 11, 1), 'expense', today)
    assert (higher['lines'][0]['status'], higher['lines'][0]['tone']) == ('Выше обычного', 'danger')
    assert higher['total']['current'] == 200_100 and higher['previous'] == 3


def test_pivot_current_month_only_flags_overspending():
    today = date(2026, 12, 18)
    history = {date(2026, 9, 1): 500_000, date(2026, 10, 1): 500_000, date(2026, 11, 1): 500_000}
    low = pivot_table(pivot_rows({**history, date(2026, 12, 1): 10_000}), date(2026, 12, 1), 'expense', today)
    assert low['partial'] and low['lines'][0]['status'] == 'Месяц идёт'
    new = pivot_table(pivot_rows({date(2026, 12, 1): 10_000}), date(2026, 12, 1), 'expense', today)
    assert new['lines'][0]['status'] == 'Нет истории'


# --- Калькуляторы решений ----------------------------------------------------------------------

def test_annuity_matches_formula():
    payment = annuity(100_000_000, Decimal(12), 12)
    i = 0.01
    assert float(payment) == pytest.approx(100_000_000 * i / (1 - (1 + i) ** -12), rel=1e-12)
    assert annuity(1_200_000, Decimal(0), 12) == 100_000


def test_deposit_plan_with_and_without_capitalization():
    capital = deposit_plan(100_000_000, 0, 12, Decimal(12), True)
    assert capital['final'] == 112_682_500  # 1 000 000 × 1,01¹², до тенге
    assert capital['effective'] == Decimal('12.68')
    simple = deposit_plan(100_000_000, 0, 12, Decimal(12), False)
    assert simple['final'] == 112_000_000 and simple['effective'] == Decimal('12.00')
    topped = deposit_plan(0, 1_000_000, 3, Decimal(0), True)
    assert topped['contributed'] == 2_000_000 and topped['final'] == 2_000_000 and topped['income'] == 0


def test_compare_deposits_marks_best():
    plans = compare_deposits(100_000_000, 0, 12, [{'name': 'A', 'rate': Decimal(12), 'capitalize': True},
                                                   {'name': 'B', 'rate': Decimal(12), 'capitalize': False}])
    assert [p['best'] for p in plans] == [True, False]
    assert plans[1]['behind'] == 112_000_000 - 112_682_500


def test_credit_or_save_against_direct_simulation():
    price, rate, months, deposit, growth = 50_000_000, Decimal(24), 12, Decimal(14), Decimal(5)
    result = credit_or_save(price, rate, months, deposit, growth)
    payment = result['credit']['payment']
    assert payment % 100 == 0 and payment >= annuity(price, rate, months)
    balance, target, wait = 0.0, float(price), None
    for k in range(1, 121):
        balance = balance * (1 + 14 / 1200) + payment
        target *= 1.05 ** (1 / 12)
        if balance >= target:
            wait = k
            break
    assert result['save']['months'] == wait
    assert result['better'] == ('save' if result['benefit'] > 0 else 'credit')
    free = credit_or_save(1_200_000, Decimal(0), 12, Decimal(0), Decimal(0))
    assert free['credit']['overpay'] == 0


def test_income_drop_scenario():
    result = income_drop(50_000_000, 40_000_000, 10_000_000, 20_000_000, 0, 30)
    current = result['current']
    assert current['income'] == 35_000_000 and current['left'] == -5_000_000
    assert current['months'] == Decimal('4.0')
    assert current['cut'] == Decimal(17)  # 5 млн из 30 млн необязательных трат
    assert result['safe_drop'] == Decimal(20)
    assert [row['drop'] for row in result['rows']] == [0, 10, 20, 30, 50]


def test_calculator_inputs():
    assert percent('14,5 %', 'Ставка') == Decimal('14.5')
    assert months_count('12', 'Срок') == 12
    for bad in ('101', 'abc', '-1'):
        with pytest.raises(UserError):
            percent(bad, 'Ставка')
    with pytest.raises(UserError):
        months_count('0', 'Срок')


# --- Курсы и экспорт ---------------------------------------------------------------------------

def test_value_summary_rates_and_fallback():
    base = {'free': 100_000, 'in_goals': 50_000, 'income': 0, 'expense': 0}
    valued = value_summary({**base, 'foreign': [{'currency': 'USD', 'balance': 1_000, 'tenge': None, 'units': None}]}, {'USD': Decimal('500')})
    assert valued['foreign'][0]['value'] == 500_000
    assert valued['free'] == 600_000 and valued['balance'] == 650_000 and valued['missing'] == []
    # Без курса НБ РК — по курсу последней операции; без операций — валюта не оценена.
    fallback = value_summary({**base, 'foreign': [{'currency': 'EUR', 'balance': 1_000, 'tenge': 600_000, 'units': 1_000}]}, {})
    assert fallback['foreign'][0]['value'] == 600_000
    missing = value_summary({**base, 'foreign': [{'currency': 'CNY', 'balance': 1_000, 'tenge': None, 'units': None}]}, {})
    assert missing['missing'] == ['CNY'] and missing['balance'] == 150_000
    assert value_summary(valued, {}) is valued  # повторная оценка не удваивает валюту


def test_export_csv_escapes_formulas(tmp_path):
    rows = [{'id': 5, 'kind': 'expense', 'amount_minor': 150_050, 'happened_on': date(2026, 12, 1), 'category': 'Продукты',
             'account': 'Наличные', 'memo': '=HYPERLINK("x")'},
            {'id': -3, 'kind': 'transfer', 'amount_minor': 100, 'happened_on': date(2026, 12, 2), 'category': 'Перевод',
             'account': 'Банк → Наличные', 'memo': ''}]
    path = tmp_path / 'ops.csv'
    export_operations(path, rows)
    with open(path, encoding='utf-8-sig', newline='') as source:
        lines = list(csv.reader(source, delimiter=';'))
    assert lines[1] == ['5', '01.12.2026', 'Расход', 'Продукты', 'Наличные', '\'=HYPERLINK("x")', '1500,50']
    assert lines[2][0] == 'П-3' and lines[2][-1] == '1,00'


def test_export_xlsx(tmp_path):
    from openpyxl import load_workbook

    rows = [{'id': 1, 'kind': 'income', 'amount_minor': 2_500_000, 'happened_on': date(2026, 12, 1), 'category': 'Зарплата',
             'account': 'Банк', 'memo': '=1+1'},
            {'id': 2, 'kind': 'expense', 'amount_minor': 700_050, 'happened_on': date(2026, 12, 3), 'category': 'Продукты',
             'account': 'Банк', 'memo': ''},
            {'id': -3, 'kind': 'transfer', 'amount_minor': 100_000, 'happened_on': date(2026, 12, 2), 'category': 'Перевод',
             'account': 'Банк → Наличные', 'memo': ''}]
    path = tmp_path / 'ops.xlsx'
    export_operations(path, rows, date(2026, 12, 20))
    sheet = load_workbook(path).active
    assert sheet['A1'].value == 'MoneyTwin' and sheet['A3'].value.startswith('01.12.2026 — 03.12.2026')
    assert [sheet[f'C{row}'].value for row in (4, 5, 6)] == [25_000, 7_000.5, 17_999.5]  # перевод в итоги не входит
    assert [cell.value for cell in sheet[8]][-1] == 'Сумма, ₸' and sheet.freeze_panes == 'A9' and sheet.auto_filter.ref == 'A8:G11'
    assert sheet['G9'].value == 25_000 and sheet['G9'].number_format == '#,##0.00'
    assert sheet['B9'].value.date() == date(2026, 12, 1)
    assert sheet['F9'].value == '=1+1' and sheet['F9'].data_type == 's'  # текст, а не формула
    export_operations(path, [])
    assert load_workbook(path).active['A3'].value.startswith('Операций нет')


def test_export_pivot_files(tmp_path):
    from openpyxl import load_workbook

    rows = [{'month': date(2026, month, 1), 'kind': 'expense', 'category_id': 1, 'category': '=Еда', 'total': total}
            for month, total in ((10, 1_000_000), (11, 2_000_050))]
    table = pivot_table(rows, date(2026, 11, 1), 'expense', date(2026, 12, 20))
    for name in ('pivot.xlsx', 'pivot.csv'):
        export_pivot(tmp_path / name, table)
    sheet = load_workbook(tmp_path / 'pivot.xlsx').active
    assert sheet['A5'].value == 'Категория' and sheet['G5'].value == '11.2026' and sheet.freeze_panes == 'B6'
    assert sheet['A6'].value == '=Еда' and sheet['A6'].data_type == 's' and sheet['G6'].value == 20_000.5
    assert sheet['A7'].value == 'Итого' and sheet['A7'].font.b and sheet['I7'].value == 10_000.5
    with open(tmp_path / 'pivot.csv', encoding='utf-8-sig', newline='') as source:
        lines = list(csv.reader(source, delimiter=';'))
    assert lines[1][0] == "'=Еда" and lines[1][6] == '20000,50' and lines[1][-1] == 'Выше обычного'


# --- Шкалы графиков и сравнение с прошлым месяцем ----------------------------------------------

def test_nice_scale_and_axis_labels():
    from moneytwin.widgets import axis_text, nice_scale

    assert nice_scale(0, 25_000_000) == (0, 30_000_000, 10_000_000)  # 250 тыс. ₸ → шкала 0…300 тыс.
    assert nice_scale(0, 61_900_000)[1:] == (75_000_000, 25_000_000)  # 0, 250, 500, 750 тыс.
    lo, hi, step = nice_scale(-12_000_000, 40_000_000)
    assert lo == -20_000_000 and hi == 40_000_000 and step == 20_000_000
    assert nice_scale(0, 0) == (0, 1, 0.5)
    assert axis_text(30_000_000) == '300 тыс.'
    assert axis_text(150_000_000) == '1,5 млн'
    assert axis_text(80_000) == '800'
    assert axis_text(-20_000_000) == '−200 тыс.'
    assert axis_text(0) == '0'


def test_month_trend_captions():
    from moneytwin.pages import month_trend

    today = date(2026, 12, 18)
    assert month_trend(100, 0, 'expense', date(2026, 11, 1), today) is None
    assert month_trend(50_000, 34_000_000, 'income', date(2026, 12, 1), today) == ('В ноябре 340 000 ₸', None)
    assert month_trend(11_000, 10_000, 'expense', date(2026, 11, 1), today) == ('↑ 10 % к октябрю', 'danger')
    assert month_trend(9_000, 10_000, 'expense', date(2026, 11, 1), today) == ('↓ 10 % к октябрю', 'good')
    assert month_trend(9_000, 10_000, 'income', date(2026, 1, 1), today) == ('↓ 10 % к декабрю', 'danger')
    assert month_trend(10_010, 10_000, 'income', date(2026, 11, 1), today) == ('Как в октябре', None)


# --- Могу ли я купить? ---------------------------------------------------------------------------

def payment(kind, amount, day, ident=1):
    return {'id': ident, 'name': kind, 'kind': kind, 'amount_minor': amount, 'cadence': 'month', 'next_on': day, 'anchor_day': day.day}


def test_purchase_waits_for_salary():
    today = date(2026, 12, 10)
    # 100 000 ₸ на счёте, аренда 80 000 ₸ 1-го числа, зарплата 200 000 ₸ 5-го.
    items = [payment('expense', 8_000_000, date(2027, 1, 1)), payment('income', 20_000_000, date(2027, 1, 5), 2)]
    points = cash_forecast(10_000_000, items, [], today, 365 + 60)['points']
    plan = purchase_plan(points, 5_000_000, today)
    chosen = plan['chosen']
    assert (chosen['left'], chosen['low'], chosen['low_day']) == (5_000_000, -3_000_000, date(2027, 1, 1))  # хватает сегодня, но не на аренду
    assert not chosen['ok'] and chosen['short'] == 3_000_000 and chosen['most'] == 2_000_000
    assert plan['later']['day'] == date(2027, 1, 5) == plan['soonest']['day']
    assert purchase_plan(points, 2_000_000, today)['chosen']['ok']  # ровно до нуля — можно
    assert not purchase_plan(points, 2_000_000, today, reserve=100)['chosen']['ok']


def test_purchase_matches_brute_force_and_limits():
    today = date(2026, 12, 10)
    items = [payment('expense', 7_000_000, date(2026, 12, 25)), payment('income', 15_000_000, date(2027, 1, 10), 2)]
    points = cash_forecast(9_000_000, items, [12_000_000], today, 365 + 60)['points']
    plan = purchase_plan(points, 4_000_000, date(2027, 1, 3), 500_000)
    good = [day for i, (day, _) in enumerate(points[:366]) if min(v for _, v in points[i:i + 61]) - 4_000_000 >= 500_000]
    assert [o['day'] for o in plan['options'] if o['ok']] == good
    assert plan['later'] is None or plan['later']['day'] == min(d for d in good if d >= date(2027, 1, 3))
    for day in (today - timedelta(days=1), today + timedelta(days=366)):
        with pytest.raises(UserError):
            purchase_plan(points, 1, day)
    assert purchase_plan(points, 10 ** 12, today)['later'] is None


# --- Какая цель важнее ---------------------------------------------------------------------------

def goal(ident, left, due):
    return {'id': ident, 'name': f'Цель {ident}', 'target_minor': left + 1_000, 'saved_minor': 1_000, 'due_on': due}


def test_goals_fit_budget_and_enough_is_exact():
    today = date(2026, 12, 19)
    goals = [goal(1, 10_000_000, date(2027, 1, 31)), goal(2, 50_000_000, date(2027, 10, 1))]
    # К январю нужно 100 000 ₸; вместе 600 000 ₸ за 10 месяцев — 60 000 ₸. Хватает большего из двух: 100 000 ₸.
    result = goal_priorities(goals, 10_000_000, {}, today)
    assert result['enough'] == 10_000_000
    assert result['best']['method'] == 'due' and result['best']['on_time'] == 2 and result['best']['penalty'] == 0
    assert goal_priorities(goals, 9_999_900, {}, today)['best']['on_time'] < 2
    assert goal_priorities(goals, 20_000_000, {}, today)['best']['method'] == 'share'  # денег на все взносы хватает


def test_goal_importance_changes_advice():
    today = date(2026, 12, 19)
    goals = [goal(1, 30_000_000, date(2027, 3, 1)), goal(2, 30_000_000, date(2027, 4, 1))]
    even, second = (goal_priorities(goals, 5_000_000, weights, today)['best'] for weights in ({}, {1: 1, 2: 3}))
    assert even['method'] == 'due' and even['first'] == {1: 5_000_000, 2: 0}
    assert second['method'] == 'weight' and second['first'] == {1: 0, 2: 5_000_000}
    assert second['late'] == {1: 12 - 3, 2: 6 - 4} and second['penalty'] == 9 * 1 + 2 * 3


def test_split_month_never_overspends():
    for budget in (100, 12_300, 1_000_000, 7_777_700, 90_000_000):
        for method, _ in GOAL_METHODS:
            items = [{'id': i, 'left': left, 'months': months, 'weight': weight}
                     for i, (left, months, weight) in enumerate([(5_000_050, 1, 1), (30_000_000, 6, 3), (900, 2, 2), (0, 3, 3)])]
            paid = split_month(items, budget, method, 1)
            assert sum(paid.values()) <= budget and all(0 <= paid[g['id']] <= g['left'] for g in items), (budget, method)
            if budget < 5_000_050:
                assert sum(paid.values()) == budget  # не хватает — раздаётся всё


def test_goal_methods_and_rules():
    today = date(2026, 12, 20)
    # Четыре цели со сроком через 12 месяцев, 150 000 ₸ в месяц: 600 тыс., 1 млн, 2 млн и 8,95 млн.
    goals = [goal(i, left, date(2027, 12, 1)) for i, left in enumerate((895_000_000, 60_000_000, 100_000_000, 200_000_000), 1)]
    result = goal_priorities(goals, 15_000_000, {}, today)
    plans = {plan['method']: plan for plan in result['plans']}
    cheap = plans['cheap']
    assert result['best'] is cheap and cheap['done'] == {1: 84, 2: 4, 3: 11, 4: 24}
    assert (cheap['on_time'], cheap['late_total'], cheap['penalty'], cheap['soonest']) == (2, 84, 168, 4)
    assert plans['value']['done'] == cheap['done']  # важность одинаковая — порядок тот же
    # Важность 3 у цели на 2 млн: 666 тыс. на единицу против 1 млн у компьютера — она раньше.
    value = {p['method']: p for p in goal_priorities(goals, 15_000_000, {2: 2, 3: 1, 4: 3}, today)['plans']}['value']
    assert value['done'][4] < value['done'][3]


def test_goal_rule_changes_best():
    today = date(2026, 12, 20)
    # Важная большая цель против двух мелких: по опозданию выгоднее она, по числу целей в срок — мелкие.
    goals = [goal(1, 60_000_000, date(2027, 6, 1)), goal(2, 5_000_000, date(2027, 1, 1)), goal(3, 5_000_000, date(2027, 1, 1))]
    best = {rule: goal_priorities(goals, 10_000_000, {1: 3, 2: 1, 3: 1}, today, rule)['best'] for rule in GOAL_RULES}
    plans = goal_priorities(goals, 10_000_000, {1: 3, 2: 1, 3: 1}, today)['plans']
    assert best['delay']['penalty'] == min(p['penalty'] for p in plans)
    assert best['count']['on_time'] == max(p['on_time'] for p in plans)
    assert best['first']['soonest'] == min(p['soonest'] for p in plans if p['soonest'])


def test_goal_priorities_edges():
    today = date(2026, 12, 19)
    assert goal_priorities([], 100, {}, today) is None
    done = {'id': 1, 'name': 'Готово', 'target_minor': 5, 'saved_minor': 5, 'due_on': today}
    assert goal_priorities([done], 100, {}, today) is None
    best = goal_priorities([goal(1, 10 ** 12, date(2026, 1, 1))], 100, {}, today)['best']  # срок прошёл, сумма недостижима
    assert best['done'] == {1: None} and best['on_time'] == 0


# --- Матрица решения «Кредит или накопить» ---------------------------------------------------

TERMS = (60_000_000, Decimal(25), 12, Decimal(14), Decimal(8))
EQUAL = {'cost': 2, 'wait': 2, 'cushion': 2, 'gap': 2}
START = date(2026, 1, 31)


SALARY = {'id': 2, 'name': 'Зарплата', 'kind': 'income', 'amount_minor': 65_000_000, 'cadence': 'month',
          'next_on': date(2026, 2, 5), 'anchor_day': 5}


def money_now(free=59_000_000, income=65_000_000, expense=48_000_000, items=(SALARY,)):
    return purchase_money(free, [{'income': income, 'expense': expense}], items, START)


NOW = money_now()


def option(key, cost, wait, cushion, reason=''):
    return {'key': key, 'values': {'cost': cost, 'wait': wait, 'cushion': cushion}, 'reason': reason}


def criteria(cost=1, wait=1, cushion=1, step=0):
    return [{'key': 'cost', 'weight': cost, 'more': False, 'step': step}, {'key': 'wait', 'weight': wait, 'more': False},
            {'key': 'cushion', 'weight': cushion, 'more': True}]


def test_choose_scores_by_hand():
    options = [option('a', 100, 0, 1), option('b', 60, 10, 3), option('c', 70, 4, 2)]
    result = choose(options, criteria(2, 1, 1))
    ratings = {o['key']: o['ratings'] for o in result['options']}
    assert ratings['a'] == {'cost': 0, 'wait': 1, 'cushion': 0} and ratings['b'] == {'cost': 1, 'wait': 0, 'cushion': 1}
    assert ratings['c'] == {'cost': Decimal('0.75'), 'wait': Decimal('0.6'), 'cushion': Decimal('0.5')}
    # a: 1/4, b: (2 + 1)/4, c: (1,5 + 0,6 + 0,5)/4
    assert [o['score'] for o in result['options']] == [25, 75, 65] and result['leader'] == 'b' and result['tie'] == ['b']


def test_choose_drops_dominated_and_forbidden():
    options = [option('a', 100, 5, 1), option('b', 90, 5, 2), option('c', 10, 0, 9, reason='reserve'), option('d', 80, 8, 1)]
    result = {o['key']: o for o in choose(options, criteria())['options']}
    assert result['a']['worse_than'] == 'b' and result['a']['score'] is None
    assert result['c']['score'] is None and result['c']['worse_than'] is None  # запрещённый никого не вытесняет
    assert result['b']['worse_than'] is None and result['d']['worse_than'] is None
    nothing = choose([option('a', 1, 1, 1, reason='money')], criteria())
    assert nothing['leader'] is None and nothing['tie'] == []


def test_choose_weights_and_small_difference():
    options = [option('a', 100, 0, 1), option('b', 60, 10, 3)]
    assert choose(options, criteria(1, 0, 0))['leader'] == 'b' and choose(options, criteria(0, 1, 0))['leader'] == 'a'
    assert choose(options, criteria(1, 1, 0))['tie'] == ['a', 'b']
    near = choose(options, criteria(3, 1, 0, step=40))  # разница в цене мала — решает срок
    assert near['leader'] == 'a' and near['options'][0]['ratings'] == {'wait': 1}
    same = choose([option('a', 5, 5, 5), option('b', 5, 5, 5)], criteria())  # выбирать не из чего: равны по всем критериям
    assert same['tie'] == ['a', 'b'] and same['options'][0]['score'] == 100
    with pytest.raises(UserError):
        choose(options, criteria(0, 0, 0))


def test_purchase_options_part_against_direct_simulation():
    options = {o['key']: o for o in purchase_options(*TERMS)}
    base = credit_or_save(*TERMS)
    assert options['credit']['own'] == base['credit']['total'] and options['save']['own'] == base['save']['own']
    part, saved = options['part'], 0.0
    for _ in range(part['wait']):
        saved = saved * (1 + 0.14 / 12) + part['saving']
    price = TERMS[0] * 1.08 ** (part['wait'] / 12)
    loan, rate = price - saved, 0.25 / 12
    paid = loan * rate / (1 - (1 + rate) ** -12) * 12
    assert part['wait'] == options['save']['wait'] // 2
    assert abs(part['loan'] - loan) <= 200 and abs(part['own'] - (part['saving'] * part['wait'] + paid)) <= 300
    assert part['interest'] == part['own'] - part['saving'] * part['wait'] - part['loan']
    never = purchase_options(60_000_000, Decimal(0), 12, Decimal(0), Decimal(100))
    assert 'save' not in [o['key'] for o in never]


def test_purchase_cushion_by_hand():
    credit = {'wait': 0, 'saving': 0, 'payment': 30, 'term': 2, 'left': 0}
    # 100 → 90 → 80 при остатке 20 в месяц; с долгом делим на 50 + 30, после последнего платежа — на 50
    assert purchase_cushion(credit, 100, 20, 50, 3) == (Decimal(90) / 80, 80)
    save = {'wait': 2, 'saving': 30, 'payment': 0, 'term': 0, 'left': 5}
    # свободно 100, 90, 85; отложенное до покупки считается запасом
    assert purchase_cushion(save, 100, 20, 50, 3) == (Decimal(85) / 50, 85)
    assert purchase_cushion(credit, 10, 0, 50, 3)[1] < 0


def test_purchase_choice_limits():
    result = purchase_choice(*TERMS, EQUAL, 0, NOW)
    assert result['leader'] == 'save' and result['criteria'] == ['cost', 'wait', 'cushion', 'gap']
    assert all(o['reason'] == 'reserve' for o in purchase_choice(*TERMS, EQUAL, 3, NOW)['options'])
    poor = purchase_choice(*TERMS, EQUAL, 0, money_now(2_000_000, 50_000_000))
    assert poor['leader'] is None and all(o['reason'] == 'money' for o in poor['options'])
    unknown = purchase_choice(*TERMS, EQUAL)
    assert unknown['criteria'] == ['cost', 'wait'] and not unknown['known'] and unknown['tie'] == ['credit', 'save']


def test_choice_switches_are_real():
    start = purchase_choice(*TERMS, EQUAL, 0, NOW)['leader']
    found = choice_switches(*TERMS, EQUAL, 0, NOW)

    def leader(rate=TERMS[1], weights=EQUAL, now=NOW):
        return purchase_choice(TERMS[0], rate, *TERMS[2:], weights, 0, now)['leader']

    point = found['rate_down']
    assert leader(point['rate']) == point['leader'] != start and leader(point['rate'] + Decimal('0.1')) == start
    assert found['rate_up'] is None and all(leader(Decimal(rate)) == start for rate in range(25, 101, 5))
    drop = found['income']
    assert leader(now={**NOW, 'income': drop['income'], 'drop': drop['drop']}) == drop['leader'] != start
    assert leader(now={**NOW, 'income': NOW['income'] * (101 - drop['drop']) // 100, 'drop': drop['drop'] - 1}) == start
    assert found['weights'] and all(leader(weights={**EQUAL, w['key']: w['weight']}) == w['leader'] != start for w in found['weights'])
    choice_switches(*TERMS, {'cost': 0, 'wait': 2, 'cushion': 2, 'gap': 2}, 0, None)  # без истории запас не участвует


def test_purchase_gap_counts_bank_payments_only():
    bank = {'wait': 0, 'saving': 0, 'payment': 30, 'term': 2}
    days = [(START + timedelta(days=i), 50, 20 if i >= 10 else 0) for i in range(91)]
    # Платежи 28 февраля и 31 марта: после второго 50 − 60 < 0, это дни с 59-го по 90-й
    assert next_due(START, 'month', 31) == date(2026, 2, 28)
    assert purchase_gap(bank, days) == 90 - (date(2026, 3, 31) - START).days + 1
    assert purchase_gap({'wait': 5, 'saving': 60, 'payment': 0, 'term': 0}, days) == 0  # взнос на вклад можно пропустить
    assert purchase_gap({'wait': 1, 'saving': 60, 'payment': 60, 'term': 2}, days) == 90 - (date(2026, 3, 31) - START).days + 1
    # Доход 20 пропал целиком: 50 − 20 − 30 = 0 ещё не минус
    assert purchase_gap(bank, days, 100) == purchase_gap(bank, days)
    assert purchase_gap({**bank, 'payment': 31}, days, 100) == 90 - (date(2026, 2, 28) - START).days + 1


def test_gap_criterion_changes_choice():
    rent = {**SALARY, 'id': 1, 'name': 'Аренда', 'kind': 'expense', 'amount_minor': 40_000_000, 'next_on': date(2026, 2, 20), 'anchor_day': 20}
    now = money_now(50_000_000, items=(rent, {**SALARY, 'next_on': date(2026, 3, 5)}))  # денег впритык до зарплаты 5 марта
    only_gap = {'cost': 0, 'wait': 0, 'cushion': 0, 'gap': 3}
    result = purchase_choice(*TERMS, only_gap, 0, now)
    days = {o['key']: o['values']['gap'] for o in result['options']}
    assert days['credit'] > days['save'] == days['part'] and result['tie'] == ['save', 'part']
    plain = purchase_choice(*TERMS, EQUAL, 0, NOW)  # минуса нет ни у кого — критерий на итог не влияет
    assert all(o['values']['gap'] == 0 and 'gap' not in o['ratings'] for o in plain['options'])
    assert [o['score'] for o in plain['options']] == [
        o['score'] for o in purchase_choice(*TERMS, {**EQUAL, 'gap': 0}, 0, NOW)['options']]
    blind = purchase_choice(*TERMS, EQUAL, 0, money_now(items=()))  # без регулярного дохода критерий не оценивается
    assert blind['criteria'] == ['cost', 'wait', 'cushion'] and 'gap' not in blind['options'][0]['values']


def test_choice_stability_against_enumeration():
    result = purchase_choice(*TERMS, EQUAL, 0, NOW)
    kept = sum(purchase_choice(*TERMS, {'cost': a, 'wait': b, 'cushion': c, 'gap': 1}, 0, NOW)['tie'] == ['save']
               for a in (1, 2, 3) for b in (1, 2, 3) for c in (1, 2, 3))
    steady = result['stability']
    assert steady['total'] == 27 and steady['kept'] == kept and 0 < steady['share'] < 100 and steady['rival'] in ('part', 'credit')
    assert purchase_choice(*TERMS, EQUAL)['stability'] is None  # ничья
    sure = [option('a', 1, 1, 9), option('b', 2, 2, 8)]  # второй отсеян, важность ничего не меняет
    assert choice_stability(sure, criteria(), choose(sure, criteria())) == {'kept': 1, 'total': 1, 'share': 100, 'rival': None}


# --- Точность прогноза и запас прочности ---------------------------------------------------------

def test_forecast_accuracy_uses_only_the_past():
    months = [date(2026, m, 1) for m in range(6, 12)]
    assert forecast_accuracy(list(zip(months, [100, 200, 300]))) is None  # проверять не на чем
    result = forecast_accuracy(list(zip(months, [10_000, 12_000, 14_000, 20_000])))
    values = result['rows'][0]['values']
    # Тренд 10, 12, 14 → 16; среднее 12; прошлый месяц 14. Факт 20: ошибки 20, 40 и 30 %.
    assert {key: item['value'] for key, item in values.items()} == {'trend': 16_000, 'average': 12_000, 'last': 14_000}
    assert {key: m['share'] for key, m in result['methods'].items()} == {'trend': 20, 'average': 40, 'last': 30}
    assert result['best'] == 'trend' and result['methods']['trend']['amount'] == 4_000
    facts = [30_000, 10_000, 25_000, 18_000, 40_000, 22_000]
    first = forecast_accuracy(list(zip(months, facts)))
    changed = forecast_accuracy(list(zip(months, facts[:5] + [99_000])))
    assert [r['values'] for r in first['rows'][:-1]] == [r['values'] for r in changed['rows'][:-1]]
    assert [r['values'][k]['value'] for r in first['rows'] for k in ('last',)] == facts[2:5]
    assert first['methods']['trend']['next'] == linear_forecast(facts)


def test_forecast_margin_matches_brute_force():
    today, days, free = date(2026, 12, 10), 60, 20_000_000
    rent, salary = payment('expense', 8_000_000, date(2027, 1, 1)), payment('income', 20_000_000, date(2027, 1, 5), 2)
    base = cash_forecast(free, [rent, salary], [18_000_000], today, days)
    margin = forecast_margin(base)
    assert not margin['broken'] and margin['income']['item'] is salary

    def worst(history=18_000_000, start=free, items=(rent, salary)):
        return min(value for _, value in cash_forecast(start, list(items), [history], today, days)['points'])

    grown = [18_000_000 + base['variable'] * share // 100 for share in (margin['growth'], margin['growth'] + 1)]
    assert worst(grown[0]) >= 0 > worst(grown[1])
    assert worst(start=free - margin['shock']) >= 0 > worst(start=free - margin['shock'] - 100)

    def late(count):
        """Первая зарплата приходит позже на count дней, следующие — в свой срок."""
        once = {**payment('income', 20_000_000, date(2027, 1, 5) + timedelta(days=count), 3), 'cadence': 'year'}
        return worst(items=(rent, once, {**salary, 'next_on': date(2027, 2, 5)}))

    assert not margin['delay_open'] and late(margin['delay']) >= 0 > late(margin['delay'] + 1)


def test_forecast_margin_edges():
    today = date(2026, 12, 10)
    gap = forecast_margin(cash_forecast(1_000_000, [payment('expense', 5_000_000, date(2026, 12, 20))], [9_000_000], today, 30))
    assert gap['broken'] and gap['growth'] == 0 and gap['shock'] == 0 and gap['income'] is None and gap['delay'] is None
    rich = forecast_margin(cash_forecast(900_000_000, [payment('income', 5_000_000, date(2026, 12, 20))], [], today, 30))
    assert rich['growth'] is None and rich['delay_open'] and rich['delay'] == 21  # 20 декабря … 9 января


# --- Матрица для вкладов ---------------------------------------------------------------------------

def offer(name, rate, term, access, capitalize=True):
    return {'name': name, 'rate': Decimal(rate), 'capitalize': capitalize, 'term': term, 'access': access}


def test_deposit_choice_follows_weights():
    offers = [offer('A', '15', 12, False), offer('B', '13', 12, True), offer('C', '12', 12, False)]
    income = deposit_choice(100_000_000, 0, offers, 0, {'income': 3, 'term': 1, 'access': 1})
    assert income['leader'] == 1 and income['same'] and income['options'][2]['worse_than'] in (1, 2)
    assert 'term' not in income['options'][0]['ratings']  # сроки равны — критерий не считается
    assert income['options'][0]['score'] == 75 and income['options'][1]['score'] == 25
    assert deposit_choice(100_000_000, 0, offers, 0, {'income': 1, 'term': 1, 'access': 3})['leader'] == 2
    with pytest.raises(UserError):
        deposit_choice(100_000_000, 0, offers, 0, {'income': 0, 'term': 0, 'access': 0})


def test_deposit_choice_excludes_locked_money():
    offers = [offer('A', '15', 12, False), offer('B', '13', 12, True), offer('C', '12', 6, False)]
    weights = {'income': 3, 'term': 2, 'access': 2}
    result = deposit_choice(100_000_000, 0, offers, 6, weights)
    assert [p['locked'] for p in result['plans']] == [True, False, False]
    assert [p['months'] for p in result['plans']] == [12, 6, 6] and result['same']  # подходящие лежат одинаково
    assert [p['best'] for p in result['plans']] == [False, True, False]  # запертый вклад не называется лучшим
    assert result['options'][0]['reason'] == 'locked' and result['options'][0]['score'] is None and result['leader'] == 2
    assert result['plans'][1]['final'] == deposit_plan(100_000_000, 0, 6, Decimal(13), True)['final']
    assert deposit_choice(100_000_000, 0, offers, 12, weights)['options'][0]['reason'] == ''
    nobody = deposit_choice(100_000_000, 0, [offers[0], offers[2]], 3, weights)
    assert nobody['leader'] is None and nobody['stability'] is None


# --- Итоги месяца ----------------------------------------------------------------------------------

def review_rows(**months):
    """Ключ — категория, значение — суммы расходов за сентябрь, октябрь и ноябрь; «Доход» — доход."""
    return [{'month': date(2026, 9 + i, 1), 'kind': 'income' if name == 'Доход' else 'expense', 'category_id': key,
             'category': name, 'total': value}
            for key, (name, values) in enumerate(months.items(), 1) for i, value in enumerate(values) if value]


def test_month_review_of_finished_month():
    rows = review_rows(Доход=(30_000_000, 30_000_000, 30_000_000), Еда=(6_000_000, 8_000_000, 12_000_000), Такси=(1_000_000, 1_000_000, 0))
    limits = [{'category_id': 2, 'category': 'Еда', 'limit_minor': 10_000_000, 'spent': 12_000_000},
              {'category_id': 3, 'category': 'Такси', 'limit_minor': 1_000_000, 'spent': 900_000}]
    moves = [{'kind': 'to_goal', 'goal': 'Отпуск', 'amount_minor': 5_000_000}, {'kind': 'from_goal', 'goal': 'Отпуск', 'amount_minor': 1_000_000},
             {'kind': 'expense', 'goal': None, 'amount_minor': 12_000_000}]
    data = month_review(date(2026, 11, 1), rows, limits, moves, date(2026, 12, 20))
    assert (data['income'], data['expense'], data['left'], data['saved']) == (30_000_000, 12_000_000, 18_000_000, 4_000_000)
    assert data['before'] == {'income': 30_000_000, 'expense': 9_000_000} and not data['partial']
    assert [(c['name'], c['delta']) for c in data['changes']] == [('Еда', 5_000_000), ('Такси', -1_000_000)]
    assert [(o['name'], o['delta']) for o in data['over']] == [('Еда', 2_000_000)] and data['near'] == []
    # «Еда» уже под лимитом, поэтому отдельного совета о росте нет; не отложено 18 − 4 = 14.
    assert [s['kind'] for s in data['steps']] == ['over', 'save'] and data['steps'][1]['amount'] == 14_000_000


def test_month_review_steps():
    rows = review_rows(Доход=(5_000_000, 5_000_000, 5_000_000), Еда=(4_000_000, 4_000_000, 9_000_000))
    finished = month_review(date(2026, 11, 1), rows, [], [], date(2026, 12, 20))
    assert [s['kind'] for s in finished['steps']] == ['deficit', 'growth', 'limits'] and finished['steps'][0]['amount'] == 4_000_000
    # Тот же месяц, пока он идёт: доход может прийти позже, поэтому о нехватке программа не говорит.
    limits = [{'category_id': 2, 'category': 'Еда', 'limit_minor': 10_000_000, 'spent': 9_000_000}]
    running = month_review(date(2026, 11, 1), rows, limits, [], date(2026, 11, 20))
    assert running['partial'] and running['days_left'] == 10 and [s['kind'] for s in running['steps']] == ['near']
    assert month_review(date(2026, 11, 1), rows, [], [], date(2026, 11, 30))['days_left'] == 0
    nothing = month_review(date(2026, 11, 1), [], [], [], date(2026, 12, 20))
    assert nothing['empty'] and nothing['steps'] == []
