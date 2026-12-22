import csv
import re
from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from fractions import Fraction
from itertools import product


KINDS = {'income': 'Доход', 'expense': 'Расход'}
GOAL_KINDS = {'to_goal': 'В цель', 'from_goal': 'Из цели'}
OP_KINDS = {**KINDS, **GOAL_KINDS, 'transfer': 'Перевод'}
ACCOUNT_KINDS = {'cash': 'Наличные', 'bank': 'Банковский счёт', 'other': 'Другое'}
ROLES = {'user': 'Пользователь', 'admin': 'Администратор'}
# Валюты счетов: код → (название, знак). Курсы — тенге за единицу по НБ РК (moneytwin/rates.py).
CURRENCIES = {'KZT': ('Тенге', '₸'), 'USD': ('Доллар США', '$'), 'EUR': ('Евро', '€'), 'RUB': ('Российский рубль', '₽'),
              'CNY': ('Китайский юань', '¥')}
CATEGORIES = [('Зарплата', 'income'), ('Подработка', 'income'), ('Продукты', 'expense'),
              ('Транспорт', 'expense'), ('Развлечения', 'expense'), ('Жильё', 'expense'),
              ('Здоровье', 'expense'), ('Другое', 'expense'),
              # Для импорта выписки: переводы людям и от людей, связь и подписки.
              ('Переводы от людей', 'income'), ('Переводы людям', 'expense'), ('Связь и подписки', 'expense'),
              # С 21 декабря 2026: покупки, которые выписка Kaspi раньше относила к «Другому», и возвраты.
              ('Одежда и обувь', 'expense'), ('Кафе и рестораны', 'expense'), ('Покупки онлайн', 'expense'),
              ('Комиссии банка', 'expense'), ('Возвраты', 'income'),
              # Банкомат без счёта «Наличные»: снятие сразу расход, внесение — доход.
              ('Снятие наличных', 'expense'), ('Внесение наличных', 'income')]
MAX_MINOR = 99_999_999_999_999
CADENCES = {'month': 'Каждый месяц', 'week': 'Каждую неделю', 'year': 'Каждый год'}
# Сколько раз платёж повторяется за месяц в среднем: 52 недели / 12 месяцев, 1 / 12 года.
PER_MONTH = {'month': Decimal(1), 'week': Decimal(52) / 12, 'year': Decimal(1) / 12}


def signed_minor(kind, amount):
    """Effect of an operation on the account it belongs to. A transfer between own accounts is neutral."""
    if kind == 'transfer':
        return 0
    return amount if kind in ('income', 'from_goal') else -amount


def record_number(row):
    """Transfers live in their own table and are shown with negative ids, so they get the П- prefix."""
    return f"П-{abs(row['id'])}" if row['kind'] == 'transfer' else row['id']


class UserError(ValueError):
    pass


def minor(value, zero=False):
    raw = re.sub(r'\s', '', str(value)).replace(',', '.')
    if not re.fullmatch(r'\d+(?:\.\d{1,2})?', raw) or len(raw) > 16:
        raise UserError('Введите сумму числом с точностью до двух знаков после запятой.')
    cents = int(Decimal(raw) * 100)
    if cents < int(not zero) or cents > MAX_MINOR:
        raise UserError('Введите сумму больше нуля.' if not cents else 'Сумма слишком большая.')
    return cents


def money(cents, signed=False, currency=True, code='KZT'):
    cents = int(cents)
    whole, remainder = divmod(abs(cents), 100)
    sign = '−' if cents < 0 else '+' if signed and cents > 0 else ''
    fraction = f',{remainder:02}' if remainder else ''
    return sign + f'{whole:,}'.replace(',', ' ') + fraction + (' ' + CURRENCIES[code][1] if currency else '')


def amount_text(operation):
    """Transfers between own accounts are shown without a sign: the total balance does not change.
    У валютных счетов сумма показывается в валюте счёта и в тенге, у обмена — списано → зачислено."""
    code = operation.get('currency') or 'KZT'
    if operation['kind'] == 'transfer':
        sent = money(operation.get('foreign_minor') or operation['amount_minor'], code=code)
        if operation.get('received_minor'):
            return f"{sent} → {money(operation['received_minor'], code=operation['to_currency'])}"
        return sent
    if operation.get('foreign_minor'):
        own = money(signed_minor(operation['kind'], operation['foreign_minor']), signed=True, code=code)
        return f'{own} ({money(signed_minor(operation['kind'], operation['amount_minor']), signed=True)})'
    return money(signed_minor(operation['kind'], operation['amount_minor']), signed=True)


def rate_text(rate, code):
    """Курс НБ РК для подписи: «469,48 ₸ за 1 USD»."""
    value = f'{Decimal(str(rate)):.2f}'.replace('.', ',')
    return f'{value} ₸ за 1 {code}'


def to_tenge(amount, rate):
    """Сумма в валюте (центы) → тиыны по курсу «тенге за единицу», округление до тиына."""
    return int((Decimal(int(amount)) * Decimal(str(rate))).quantize(Decimal(1), ROUND_HALF_UP))


def from_tenge(amount, rate):
    return int((Decimal(int(amount)) / Decimal(str(rate))).quantize(Decimal(1), ROUND_HALF_UP))


def need_rate(rates, code):
    rate = (rates or {}).get(code)
    if not rate:
        raise UserError(f'Курс {code} ещё не загружен. Нажмите на курсы в шапке, чтобы обновить их.')
    return rate


def value_summary(summary, rates):
    """Сводка из Store/облака: free содержит только счета в тенге, foreign — остатки валютных счетов.
    Валюта пересчитывается в тенге по текущему курсу НБ РК; если курса нет — по курсу последней операции в этой валюте.
    missing — валюты, которые не удалось оценить (не входят в free)."""
    if summary.get('valued'):
        return summary
    result = dict(summary)
    result['foreign'], result['missing'] = [], []
    for row in summary.get('foreign') or []:
        row = dict(row)
        rate = (rates or {}).get(row['currency'])
        if not rate and row.get('units'):
            rate = Decimal(int(row['tenge'])) / Decimal(int(row['units']))
        row['rate'] = rate
        row['value'] = round(to_tenge(row['balance'], rate), -2) if rate else 0  # оценка — в целых тенге
        if not rate and row['balance']:
            result['missing'].append(row['currency'])
        result['free'] += row['value']
        result['foreign'].append(row)
    result['balance'] = result['free'] + result['in_goals']
    result['valued'] = True
    return result


def month_bounds(day):
    start = day.replace(day=1)
    end = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    return start, end


def budget_status(spent, limit):
    if spent > limit:
        return 'Лимит превышен', 'danger'
    if spent * 100 >= limit * 80:
        return 'Близко к лимиту', 'warning'
    return 'В пределах лимита', 'muted'


def goal_status(goal, today):
    remaining = max(goal['target_minor'] - goal['saved_minor'], 0)
    months = max((goal['due_on'].year - today.year) * 12 + goal['due_on'].month - today.month, 1)
    return remaining, (remaining + months - 1) // months


def linear_forecast(history):
    if len(history) < 3:
        raise UserError('Для прогноза нужны данные хотя бы за три завершённых месяца.')
    n = len(history)
    average_x = Decimal(n - 1) / 2
    average_y = Decimal(sum(history)) / n
    slope = sum((i - average_x) * (value - average_y) for i, value in enumerate(history))
    slope /= sum((i - average_x) ** 2 for i in range(n))
    prediction = max(Decimal(0), average_y + slope * (n - average_x))
    return int(prediction.to_integral_value(rounding=ROUND_HALF_UP))


def month_review(month, rows, limits, operations, today):
    """Итоги месяца: что изменилось, какие лимиты превышены, сколько отложено и что делать дальше.

    rows — category_months за шесть месяцев, limits — budgets, operations — операции месяца.
    steps — советы по порядку важности, каждый со своими числами. Пока месяц идёт, советы по остатку не даются:
    зарплата может прийти позже, и разница ещё изменится.
    """
    expense, income = (pivot_table(rows, month, kind, today) for kind in ('expense', 'income'))
    earned, spent = income['total']['current'], expense['total']['current']
    goals = defaultdict(int)
    for operation in operations:
        if operation['kind'] in ('to_goal', 'from_goal'):
            goals[operation['goal']] += operation['amount_minor'] * (1 if operation['kind'] == 'to_goal' else -1)
    changes = [line for line in expense['lines'] if line['tone'] != 'muted']
    changes.sort(key=lambda line: (-abs(line['delta']), line['name']))
    over, near = [], []
    for item in limits:
        line = {'key': item['category_id'], 'name': item['category'], 'limit': item['limit_minor'], 'spent': int(item['spent'])}
        line['delta'] = line['spent'] - line['limit']
        tone = budget_status(line['spent'], line['limit'])[1]
        if tone == 'danger':
            over.append(line)
        elif tone == 'warning' and expense['partial']:  # в завершённом месяце предупреждать уже поздно
            near.append(line)
    over.sort(key=lambda line: -line['delta'])
    near.sort(key=lambda line: -line['delta'])
    left, saved, partial = earned - spent, sum(goals.values()), expense['partial']
    limited = {item['category_id'] for item in limits}
    growth = next((line for line in changes if line['delta'] > 0 and line['key'] not in limited), None)
    steps = []
    if left < 0 and not partial:
        steps.append({'kind': 'deficit', 'amount': -left})
    if over:
        steps.append({'kind': 'over', 'lines': over})
    if near:
        steps.append({'kind': 'near', 'lines': near})
    if growth:
        steps.append({'kind': 'growth', 'line': growth})
    if not limits and spent:
        steps.append({'kind': 'limits'})
    if left > max(saved, 0) and not partial:
        steps.append({'kind': 'save', 'amount': left - max(saved, 0)})
    return {'income': earned, 'expense': spent, 'left': left, 'saved': saved, 'goals': dict(goals), 'partial': partial,
            'before': {'income': income['total']['values'][-2], 'expense': expense['total']['values'][-2]},
            'days_left': (shift_month(month, 1) - today).days - 1 if partial else 0, 'previous': expense['previous'],
            'changes': changes, 'over': over, 'near': near, 'limits': len(limits), 'steps': steps,
            'empty': not (earned or spent or goals)}


# Способы предсказать расходы месяца по предыдущим. «Линейный тренд» — кнопка «Прогноз расходов» (до шести месяцев),
# «Среднее» — обычные траты в «Платежах», «Прошлый месяц» — самый простой способ, с которым честно сравнить остальные.
ACCURACY_START = 3  # столько месяцев нужно тренду, поэтому проверка начинается с четвёртого
ACCURACY_METHODS = [('trend', 'Линейный тренд', lambda past: linear_forecast(past[-6:])),
                    ('average', 'Среднее за 3 месяца', lambda past: whole(Decimal(sum(past[-3:])) / 3)),
                    ('last', 'Как в прошлом месяце', lambda past: past[-1])]


def forecast_accuracy(history):
    """Проверка прогноза на прошлом. history — [(месяц, расходы)] завершённых месяцев по порядку, расходы больше нуля.

    Каждый месяц с четвёртого предсказывается только по более ранним, затем сравнивается с фактом.
    Ошибка = |прогноз − факт| / факт · 100 %, у способа — среднее по месяцам. best — способ с наименьшей ошибкой.
    """
    if len(history) <= ACCURACY_START:
        return None
    facts = [value for _, value in history]
    rows = []
    for index in range(ACCURACY_START, len(history)):
        fact, values = facts[index], {}
        for key, _, predict in ACCURACY_METHODS:
            value = predict(facts[:index])
            values[key] = {'value': value, 'delta': value - fact, 'share': Decimal(abs(value - fact)) * 100 / fact}
        rows.append({'month': history[index][0], 'fact': fact, 'values': values})
    methods = {key: {'title': title, 'next': predict(facts),
                     'share': (sum(r['values'][key]['share'] for r in rows) / len(rows)).quantize(Decimal('0.1'), ROUND_HALF_UP),
                     'amount': whole(Decimal(sum(abs(r['values'][key]['delta']) for r in rows)) / len(rows))}
               for key, title, predict in ACCURACY_METHODS}
    return {'rows': rows, 'methods': methods, 'best': min(methods, key=lambda key: methods[key]['share'])}


def whole(value):
    return int(Decimal(value).to_integral_value(rounding=ROUND_HALF_UP))


def next_due(day, cadence, anchor):
    """Следующий срок регулярного платежа. anchor — число месяца из первой даты: 31.01 → 28.02 → 31.03."""
    if cadence == 'week':
        return day + timedelta(days=7)
    index = day.year * 12 + day.month - 1 + (1 if cadence == 'month' else 12)
    year, month = index // 12, index % 12 + 1
    return date(year, month, min(anchor, monthrange(year, month)[1]))


def per_month(item):
    return whole(item['amount_minor'] * PER_MONTH[item['cadence']])


def cash_forecast(free, items, history, today, days=60):
    """Прогноз свободных денег по дням.

    Остаток дня = остаток предыдущего дня − обычные траты за день ± регулярные платежи этого дня.
    Обычные траты = средние расходы завершённых месяцев (history) − регулярные расходы в месяц,
    переведённые в день: × 12 / 365. Просроченные платежи считаются сегодняшними.
    """
    end = today + timedelta(days=days)
    regular_expense = sum(per_month(i) for i in items if i['kind'] == 'expense')
    regular_income = sum(per_month(i) for i in items if i['kind'] == 'income')
    average = whole(Decimal(sum(history)) / len(history)) if history else 0
    variable = max(average - regular_expense, 0)
    daily = Decimal(variable) * 12 / 365
    events = []
    for item in items:
        due = item['next_on']
        for _ in range(500):
            if due > end:
                break
            change = item['amount_minor'] if item['kind'] == 'income' else -item['amount_minor']
            events.append({'day': max(due, today), 'due': due, 'item': item, 'change': change,
                           'first': due == item['next_on'], 'overdue': due < today})
            due = next_due(due, item['cadence'], item['anchor_day'])
    # В один день сначала поступления, потом списания.
    events.sort(key=lambda e: (e['day'], -e['change'], e['item']['id']))
    by_day = defaultdict(list)
    for event in events:
        by_day[event['day']].append(event)
    balance, points, gap = Decimal(free), [], None
    for offset in range(days + 1):
        day = today + timedelta(days=offset)
        if offset:
            balance -= daily
        for event in by_day[day]:
            balance += event['change']
            event['after'] = whole(balance)
            if gap is None and balance < 0:
                gap = event
        points.append((day, whole(balance)))
        if gap is None and balance < 0:
            gap = {'day': day, 'item': None, 'after': whole(balance)}
    low = min(points, key=lambda point: point[1])
    return {'points': points, 'events': events, 'daily': whole(daily), 'variable': variable, 'average': average,
            'months': len(history), 'regular_expense': regular_expense, 'regular_income': regular_income,
            'low': low, 'end': points[-1][1], 'gap': gap}


def forecast_margin(plan):
    """Запас прочности прогноза из cash_forecast: что он выдержит, прежде чем остаток уйдёт ниже нуля.

    growth — на сколько процентов могут вырасти обычные траты: наименьшее «остаток дня / обычные траты к этому дню».
    shock — какую внезапную трату можно сделать сегодня: самый низкий остаток.
    delay — на сколько дней может опоздать главное поступление: столько дней подряд остаток выдерживает без его суммы.
    delay_open — до конца прогноза опоздание не приводит к минусу. None — считать не по чему.
    """
    points, start = plan['points'], plan['points'][0][0]
    broken = min(value for _, value in points) < 0
    daily = Decimal(plan['variable']) * 12 / 365
    growth = growth_day = None
    if daily:
        growth, growth_day = min((Decimal(value) * 100 / (daily * (day - start).days), day) for day, value in points[1:])
        growth = 0 if broken else int(growth)
    incomes = [e for e in plan['events'] if e['change'] > 0]
    income, delay, delay_open = None, None, False
    if incomes:
        income = max(incomes, key=lambda e: (per_month(e['item']), -(e['day'] - start).days))
        after = [value for day, value in points if day >= income['day']]
        delay = 0 if broken else next((i for i, value in enumerate(after) if value < income['change']), len(after))
        delay_open = not broken and delay == len(after)
    return {'broken': broken, 'growth': growth, 'growth_day': growth_day, 'shock': max(plan['low'][1], 0) // 100 * 100,
            'shock_day': plan['low'][0], 'income': income, 'delay': delay, 'delay_open': delay_open}


WEEKS = ['1–4', '5–11', '12–18', '19–25', '26–31']


def week_totals(operations):
    """Доходы и расходы месяца по неделям (WEEKS) и расходы по категориям."""
    incomes, expenses = [0] * 5, [0] * 5
    categories = defaultdict(int)
    for op in operations:
        bucket = min(4, (op['happened_on'].day + 2) // 7)
        if op['kind'] == 'income':
            incomes[bucket] += op['amount_minor']
        elif op['kind'] == 'expense':
            expenses[bucket] += op['amount_minor']
            categories[op['category']] += op['amount_minor']
    return incomes, expenses, categories


def shift_month(day, delta):
    index = day.year * 12 + day.month - 1 + delta
    return date(index // 12, index % 12 + 1, 1)


# Отклонение от обычного уровня считается заметным, если оно больше 20 % и больше 1 000 ₸.
PIVOT_SHARE, PIVOT_MINOR = Decimal('0.2'), 100_000


def pivot_table(rows, month, kind, today, count=6):
    """Сводная «категории × месяцы» и сравнение выбранного месяца с обычным уровнем.

    Обычный уровень — среднее за до трёх предыдущих месяцев, в которых были записи этого типа.
    Текущий месяц ещё не закончился, поэтому в нём отмечается только превышение обычного уровня целого месяца:
    траты идут неравномерно (аренда в начале месяца), и сравнение по доле прошедших дней давало ложные тревоги.
    """
    month = month.replace(day=1)
    months = [shift_month(month, offset) for offset in range(1 - count, 1)]
    cells, names = defaultdict(lambda: defaultdict(int)), {}
    for row in rows:
        if row['kind'] == kind and row['month'] in months:
            cells[row['category_id']][row['month']] += int(row['total'])
            names[row['category_id']] = row['category']
    totals = {m: sum(values[m] for values in cells.values()) for m in months}
    previous = [m for m in months[-4:-1] if totals[m]]
    partial = month == today.replace(day=1)

    def line(name, values, key=None):
        current = values[month]
        # Среднее округляется до целых тенге: копейки в нём ничего не значат.
        usual = whole(Decimal(sum(values[m] for m in previous)) / len(previous) / 100) * 100 if previous else None
        delta = None if usual is None else current - usual
        if usual is None:
            status, tone = 'Нет истории', 'muted'
        elif not usual and current:
            status, tone = 'Новая статья', 'warning'
        elif abs(delta) > max(usual * PIVOT_SHARE, PIVOT_MINOR) and not (partial and delta < 0):
            higher = delta > 0
            status = 'Выше обычного' if higher else 'Ниже обычного'
            tone = ('danger' if higher else 'good') if kind == 'expense' else ('good' if higher else 'danger')
        else:
            status, tone = ('Месяц идёт' if partial else 'Как обычно'), 'muted'
        return {'key': key, 'name': name, 'values': [values[m] for m in months], 'current': current,
                'usual': usual, 'delta': delta, 'status': status, 'tone': tone}

    lines = [line(names[key], values, key) for key, values in cells.items()]
    lines.sort(key=lambda item: (-item['current'], -sum(item['values']), item['name']))
    return {'months': months, 'lines': lines, 'total': line('Итого', totals), 'previous': len(previous),
            'partial': partial, 'kind': kind}


# --- Калькуляторы решений --------------------------------------------------------------------
# Ставки — проценты годовых (Decimal). Суммы — тиыны, итоги округляются до тенге.

def percent(value, caption, high=100):
    raw = re.sub(r'\s', '', str(value)).replace(',', '.').rstrip('%')
    if not re.fullmatch(r'\d{1,3}(?:\.\d{1,2})?', raw) or Decimal(raw) > high:
        raise UserError(f'Поле «{caption}»: введите процент от 0 до {high}.')
    return Decimal(raw)


def months_count(value, caption, high=360):
    raw = str(value).strip()
    if not raw.isdigit() or not 1 <= int(raw) <= high:
        raise UserError(f'Поле «{caption}»: введите число месяцев от 1 до {high}.')
    return int(raw)


def tenge(value):
    return whole(Decimal(value) / 100) * 100


def annuity(principal, rate, months):
    """Ежемесячный платёж аннуитетного кредита: S · i / (1 − (1 + i)^−n), i — ставка в месяц."""
    i = rate / 1200
    if not i:
        return Decimal(principal) / months
    return Decimal(principal) * i / (1 - (1 + i) ** -months)


def credit_or_save(price, rate, months, deposit, growth, limit=120):
    """Купить в кредит сейчас или каждый месяц откладывать тот же платёж на депозит и купить позже.

    Цена растёт на growth % в год: через k месяцев она равна price · (1 + growth)^(k / 12).
    Вклад пополняется в конце месяца, проценты капитализируются ежемесячно.
    """
    exact = annuity(price, rate, months)
    # Платёж показывается с округлением до тенге вверх; последний платёж у банка обычно меньше,
    # поэтому сумма выплат считается по точному платежу.
    payment = int((exact / 100).to_integral_value(rounding=ROUND_CEILING)) * 100
    total = tenge(exact * months) if rate else price
    j, step = deposit / 1200, (1 + growth / 100) ** (Decimal(1) / 12)
    balance, target, wait = Decimal(0), Decimal(price), None
    for k in range(1, limit + 1):
        balance = balance * (1 + j) + payment
        target *= step
        if balance >= target:
            wait = k
            break
    credit = {'payment': payment, 'months': months, 'total': total, 'overpay': total - price}
    if wait is None:
        return {'credit': credit, 'save': None, 'benefit': None, 'per_month': None, 'better': 'credit'}
    later = tenge(target)
    interest = tenge(balance - payment * wait)
    own = later - interest  # своих денег уходит на покупку: цена через k месяцев минус проценты вклада
    benefit = total - own
    return {'credit': credit,
            'save': {'payment': payment, 'months': wait, 'price': later, 'interest': interest, 'own': own,
                     'left': tenge(balance) - later},
            'benefit': benefit, 'per_month': tenge(Decimal(benefit) / wait) if benefit > 0 else 0,
            'better': 'save' if benefit > 0 else 'credit'}


def purchase_options(price, rate, months, deposit, growth):
    """Три способа купить: кредит сейчас, накопить всю сумму, накопить часть и взять в кредит остальное.

    Каждый месяц во всех вариантах откладывается не больше платежа по полному кредиту. «Накопить часть» — половина
    срока накопления, затем кредит на недостающее на тот же срок. own — все свои деньги, которые уйдут на покупку.
    """
    base = credit_or_save(price, rate, months, deposit, growth)
    credit, save = base['credit'], base['save']
    payment = credit['payment']
    options = [{'key': 'credit', 'title': 'Кредит сейчас', 'wait': 0, 'saving': 0, 'payment': payment, 'term': months,
                'loan': price, 'interest': credit['overpay'], 'price': price, 'own': credit['total'], 'left': 0}]
    if save:
        options.append({'key': 'save', 'title': 'Накопить всю сумму', 'wait': save['months'], 'saving': payment, 'payment': 0,
                        'term': 0, 'loan': 0, 'interest': 0, 'price': save['price'], 'own': save['own'], 'left': save['left']})
    wait = (save['months'] if save else months) // 2
    if wait:
        balance = Decimal(0)
        for _ in range(wait):
            balance = balance * (1 + deposit / 1200) + payment
        later = tenge(price * (1 + growth / 100) ** (Decimal(wait) / 12))
        loan = later - tenge(balance)
        if loan > 0:
            exact = annuity(loan, rate, months)
            paid = tenge(exact * months) if rate else loan
            options.append({'key': 'part', 'title': 'Часть накопить, часть в кредит', 'wait': wait, 'saving': payment,
                            'payment': int((exact / 100).to_integral_value(rounding=ROUND_CEILING)) * 100, 'term': months,
                            'loan': loan, 'interest': paid - loan, 'price': later, 'own': payment * wait + paid, 'left': 0})
    return options


def purchase_cushion(option, free, surplus, expense, horizon):
    """Самый слабый месяц варианта: на сколько месяцев хватит запаса без дохода и уходят ли свободные деньги в минус.

    Запас = свободные деньги + накопленное на покупку (без процентов). Без дохода остаются обычные расходы и платёж банку,
    поэтому запас делится на их сумму. surplus — сколько в среднем остаётся за месяц до взносов на покупку.
    """
    cushion, lowest = None, free
    for month in range(horizon + 1):
        if month:
            free += surplus
            if month <= option['wait']:
                free -= option['saving']
            elif month <= option['wait'] + option['term']:
                free -= option['payment']
            if month == option['wait']:
                free += option['left']
        saved = option['saving'] * month if month < option['wait'] else 0
        owed = option['payment'] if option['wait'] <= month < option['wait'] + option['term'] else 0
        reserve = Decimal(max(free + saved, 0)) / (expense + owed)
        cushion = reserve if cushion is None else min(cushion, reserve)
        lowest = min(lowest, free)
    return cushion, lowest


GAP_DAYS = 90  # на сколько дней вперёд ищется минус на счетах


def purchase_money(free, history, items, today):
    """Деньги пользователя для матрицы решения: средние за месяц и прогноз по дням с регулярными доходами.

    forecast — [(день, остаток без покупки, регулярные доходы с начала прогноза)] из cash_forecast. Без регулярного
    дохода — None: прогноз видел бы одни расходы и показывал минус там, где его не будет.
    """
    result = {key: tenge(Decimal(sum(r[key] for r in history)) / len(history)) for key in ('income', 'expense')}
    result.update(free=free, drop=0, forecast=None)
    if not any(item['kind'] == 'income' for item in items):
        return result
    plan = cash_forecast(free, items, [r['expense'] for r in history if r['expense']], today, GAP_DAYS)
    forecast, income, events = [], 0, defaultdict(int)
    for event in plan['events']:
        if event['change'] > 0:
            events[event['day']] += event['change']
    for day, balance in plan['points']:
        income += events[day]
        forecast.append((day, balance, income))
    return {**result, 'forecast': forecast}


def purchase_gap(option, forecast, drop=0):
    """Сколько ближайших дней остаток ниже нуля, если платить банку. Взносы на вклад не считаются: их можно пропустить.

    Платёж — раз в месяц в день, когда принято решение. drop — на сколько процентов упали регулярные доходы.
    """
    start = forecast[0][0]
    due, number, paid, days = next_due(start, 'month', start.day), 1, 0, 0
    for day, balance, income in forecast[1:]:
        while due <= day:
            if option['wait'] < number <= option['wait'] + option['term']:
                paid += option['payment']
            due, number = next_due(due, 'month', start.day), number + 1
        days += balance - income * drop // 100 - paid < 0
    return days


CHOICE_WEIGHTS = {0: 'Не учитывать', 1: 'Низкая', 2: 'Обычная', 3: 'Высокая'}


def choose(options, criteria):
    """Выбор по взвешенной сумме. options — [{'key', 'values': {критерий: число}, 'reason': причина отказа или ''}].

    criteria — [{'key', 'weight', 'more': True — чем больше, тем лучше, 'step': разница, которую не считаем}].
    1) варианты с причиной отказа не участвуют; 2) вариант, который не лучше другого ни по одному критерию и хуже хотя бы
    по одному, отсеивается (Парето); 3) оценка критерия r = (худшее − x) / (худшее − лучшее), от 0 до 1;
    4) итог = Σ вес · r / Σ вес, в баллах от 0 до 100. Критерий, по которому варианты равны, в итог не входит.
    """
    used = [c for c in criteria if c['weight']]
    if not used:
        raise UserError('Поставьте важность хотя бы одному критерию.')

    def loss(option, c):
        return -option['values'][c['key']] if c['more'] else option['values'][c['key']]

    result = [{'key': o['key'], 'reason': o['reason'], 'worse_than': None, 'ratings': {}, 'score': None} for o in options]
    allowed = [i for i, o in enumerate(options) if not o['reason']]
    for i in allowed:
        for j in allowed:
            pairs = [(loss(options[j], c), loss(options[i], c)) for c in used]
            if i != j and all(a <= b for a, b in pairs) and any(a < b for a, b in pairs):
                result[i]['worse_than'] = options[j]['key']
                break
    rest = [i for i in allowed if not result[i]['worse_than']]
    different = []
    for c in used:
        losses = {i: loss(options[i], c) for i in rest}
        if losses and max(losses.values()) - min(losses.values()) > c.get('step', 0):
            best, worst = min(losses.values()), max(losses.values())
            different.append(c)
            for i in rest:
                result[i]['ratings'][c['key']] = Decimal(worst - losses[i]) / Decimal(worst - best)
    total = sum(c['weight'] for c in different)
    for i in rest:
        score = sum(c['weight'] * result[i]['ratings'][c['key']] for c in different) * 100 / total if total else Decimal(100)
        result[i]['score'] = score.quantize(Decimal('1'), rounding=ROUND_HALF_UP)
    ranked = sorted((result[i] for i in rest), key=lambda r: -r['score'])
    return {'options': result, 'leader': ranked[0]['key'] if ranked else None,
            'tie': [r['key'] for r in ranked if r['score'] == ranked[0]['score']] if ranked else []}


def purchase_rows(options, reserve=0, money_now=None):
    """Значения критериев и ограничения для каждого варианта. От важности критериев они не зависят."""
    horizon = max(o['wait'] + o['term'] for o in options)
    rows = []
    for option in options:
        values, reason = {'cost': option['own'], 'wait': option['wait']}, ''
        if money_now:
            values['cushion'], lowest = purchase_cushion(
                option, money_now['free'], money_now['income'] - money_now['expense'], money_now['expense'], horizon)
            if money_now['forecast']:
                values['gap'] = purchase_gap(option, money_now['forecast'], money_now['drop'])
            if lowest < 0:
                reason = 'money'
            elif values['cushion'] < reserve:
                reason = 'reserve'
        rows.append({**option, 'values': values, 'reason': reason})
    return rows


def purchase_criteria(price, weights, money_now):
    criteria = [{'key': 'cost', 'weight': weights['cost'], 'more': False, 'step': price // 100},
                {'key': 'wait', 'weight': weights['wait'], 'more': False}]
    if money_now:
        criteria.append({'key': 'cushion', 'weight': weights['cushion'], 'more': True, 'step': Decimal('0.1')})  # три дня
        if money_now['forecast']:
            criteria.append({'key': 'gap', 'weight': weights['gap'], 'more': False})
    return criteria


def known_money(money_now):
    """Без расходов за завершённые месяцы запас и минус посчитать не по чему."""
    return money_now if money_now and money_now['expense'] > 0 else None


def purchase_choice(price, rate, months, deposit, growth, weights, reserve=0, money_now=None):
    """Матрица решения «кредит, накопить или часть накопить»: критерии, ограничения и итог для каждого варианта.

    weights — {'cost', 'wait', 'cushion', 'gap'}: важность 0–3. reserve — наименьший запас в месяцах расходов.
    money_now — из purchase_money или None: без истории запас и минус не считаются.
    """
    money_now = known_money(money_now)
    rows = purchase_rows(purchase_options(price, rate, months, deposit, growth), reserve, money_now)
    criteria = purchase_criteria(price, weights, money_now)
    result = choose(rows, criteria)
    return {**result, 'options': [{**row, **mark} for row, mark in zip(rows, result['options'])],
            'criteria': [c['key'] for c in criteria if c['weight']], 'known': bool(money_now),
            'stability': choice_stability(rows, criteria, result)}


def choice_stability(rows, criteria, result):
    """Насколько лучший вариант зависит от важности: перебор всех сочетаний «низкая, обычная, высокая».

    Меняется важность только тех критериев, по которым варианты различаются; выключенные остаются выключенными. rival — кто чаще всего обходит лидера.
    """
    if not result['leader'] or len(result['tie']) > 1:
        return None
    leader = next(o for o in result['options'] if o['key'] == result['leader'])
    varied = [c['key'] for c in criteria if c['key'] in leader['ratings']]
    kept, total, rivals = 0, 0, Counter()
    for weights in product((1, 2, 3), repeat=len(varied)):
        changed = dict(zip(varied, weights))
        other = choose(rows, [{**c, 'weight': changed.get(c['key'], c['weight'])} for c in criteria])
        total += 1
        if other['tie'] == [result['leader']]:
            kept += 1
        else:
            rivals.update(key for key in other['tie'] if key != result['leader'])
    return {'kept': kept, 'total': total, 'share': kept * 100 // total, 'rival': rivals.most_common(1)[0][0] if rivals else None}


def choice_switches(price, rate, months, deposit, growth, weights, reserve=0, money_now=None):
    """Точки переключения: ближайшие ставка кредита, падение дохода и важность, при которых лучшим станет другой вариант.

    Меняется одно условие, остальные прежние. Ставка ищется от 0 до 100 % шагом 1 и уточняется до 0,1.
    """
    money_now = known_money(money_now)

    def rows_for(r=rate, now=money_now):
        return purchase_rows(purchase_options(price, r, months, deposit, growth), reserve, now)

    def best(rows, w=weights):
        return choose(rows, purchase_criteria(price, w, money_now))['leader']

    rows = rows_for()
    start = best(rows)
    found = {'rate_down': None, 'rate_up': None, 'income': None, 'weights': []}
    for name, sign, limit in (('rate_down', -1, rate), ('rate_up', 1, 100 - rate)):
        near = Decimal(0)
        while near < limit:
            far = min(near + 1, limit)
            if best(rows_for(rate + sign * far)) != start:
                point = near + Decimal('0.1')
                while point < far and best(rows_for(rate + sign * point)) == start:
                    point += Decimal('0.1')
                point = min(point, far)
                found[name] = {'rate': rate + sign * point, 'leader': best(rows_for(rate + sign * point))}
                break
            near = far
    if money_now and money_now['income'] > 0:
        options = purchase_options(price, rate, months, deposit, growth)
        for drop in range(1, 101):
            now = {**money_now, 'income': money_now['income'] * (100 - drop) // 100, 'drop': drop}
            other = best(purchase_rows(options, reserve, now))
            if other != start:
                found['income'] = {'drop': drop, 'income': now['income'], 'leader': other}
                break
    active = [c['key'] for c in purchase_criteria(price, weights, money_now)]
    for key in active:
        for value in sorted(CHOICE_WEIGHTS, key=lambda v: (abs(v - weights[key]), v == 0)):
            changed = {**weights, key: value}
            if value == weights[key] or not any(changed[k] for k in active):
                continue
            other = best(rows, changed)
            if other != start:
                found['weights'].append({'key': key, 'weight': value, 'leader': other})
                break
    return found


def deposit_plan(amount, topup, months, rate, capitalize):
    """Сумма на вкладе в конце срока. Пополнение — в конце каждого месяца, кроме последнего.

    capitalize: проценты каждый месяц прибавляются к вкладу; иначе выплачиваются в конце срока без капитализации.
    """
    r = rate / 1200
    if capitalize:
        balance = Decimal(amount)
        for month in range(1, months + 1):
            balance *= 1 + r
            if month < months:
                balance += topup
        final = balance
        effective = (1 + r) ** 12 - 1
    else:
        interest = Decimal(amount) * r * months + sum(Decimal(topup) * r * (months - m) for m in range(1, months))
        final = Decimal(amount) + topup * (months - 1) + interest
        effective = (1 + r * months) ** (Decimal(12) / months) - 1
    contributed = amount + topup * (months - 1)
    final = tenge(final)
    return {'final': final, 'contributed': contributed, 'income': final - contributed,
            'effective': (effective * 100).quantize(Decimal('0.01'), ROUND_HALF_UP)}


def compare_deposits(amount, topup, months, offers):
    plans = [{**offer, **deposit_plan(amount, topup, months, offer['rate'], offer['capitalize'])} for offer in offers]
    best = max(plan['final'] for plan in plans)
    for plan in plans:
        plan['best'] = plan['final'] == best
        plan['behind'] = plan['final'] - best
    return plans


def deposit_choice(amount, topup, offers, need, weights):
    """Матрица решения для вкладов: доход, срок и возможность снять деньги раньше.

    offers — [{'name', 'rate', 'capitalize', 'term', 'access'}]. need — через сколько месяцев понадобятся деньги, 0 — неизвестно.
    Если деньги нужны раньше конца срока, вклад без досрочного снятия не подходит, а у вклада со снятием доход считается
    до этого месяца. При одинаковом времени сравниваются суммы, при разном — эффективные ставки: суммы несравнимы.
    Ключ варианта — номер предложения с единицы.
    """
    plans = []
    for offer in offers:
        early = bool(need) and need < offer['term']
        months = need if early and offer['access'] else offer['term']
        plans.append({**offer, 'months': months, 'locked': early and not offer['access'],
                      **deposit_plan(amount, topup, months, offer['rate'], offer['capitalize'])})
    pool = [plan for plan in plans if not plan['locked']] or plans  # самый доходный ищется среди подходящих
    same = len({plan['months'] for plan in pool}) == 1
    measure = 'final' if same else 'effective'
    top = max(plan[measure] for plan in pool)
    for plan in plans:
        plan['fits'] = plan in pool
        plan['best'], plan['behind'] = plan['fits'] and plan[measure] == top, plan[measure] - top
    step = tenge(Decimal(pool[0]['contributed']) * pool[0]['months'] / 12000) if same else Decimal('0.1')  # 0,1 % за год — не разница
    rows = [{'key': i, 'reason': 'locked' if plan['locked'] else '',
             'values': {'income': plan[measure], 'term': plan['term'], 'access': int(plan['access'])}} for i, plan in enumerate(plans, 1)]
    criteria = [{'key': 'income', 'weight': weights['income'], 'more': True, 'step': step},
                {'key': 'term', 'weight': weights['term'], 'more': False}, {'key': 'access', 'weight': weights['access'], 'more': True}]
    result = choose(rows, criteria)
    return {**result, 'plans': plans, 'same': same, 'stability': choice_stability(rows, criteria, result)}


INCOME_DROPS = (0, 10, 20, 30, 50)


def income_drop(income, expense, regular, free, in_goals, drop):
    """Что будет, если доход упадёт на drop %, а расходы останутся прежними.

    Остаток месяца = доход · (1 − drop) − расходы. При минусе свободных денег хватит на free / дефицит месяцев.
    Обязательные траты (regular) не сокращаются, поэтому дефицит закрывается из остальных расходов.
    """
    flexible = max(expense - regular, 0)

    def row(share):
        reduced = tenge(Decimal(income) * (100 - share) / 100)
        left = reduced - expense
        deficit = max(-left, 0)
        return {'drop': share, 'income': reduced, 'left': left,
                'months': None if not deficit else (Decimal(free) / deficit).quantize(Decimal('0.1'), ROUND_HALF_UP) if free > 0 else Decimal(0),
                'with_goals': None if not deficit else (Decimal(max(free, 0) + in_goals) / deficit).quantize(Decimal('0.1'), ROUND_HALF_UP),
                'cut': 0 if not deficit else None if deficit > flexible else (Decimal(deficit) * 100 / flexible).quantize(Decimal('1'), ROUND_HALF_UP),
                'short': max(deficit - flexible, 0)}

    shares = sorted(set(INCOME_DROPS) | {drop})
    return {'current': row(drop), 'rows': [row(share) for share in shares], 'flexible': flexible,
            'safe_drop': (Decimal(max(income - expense, 0)) * 100 / income).quantize(Decimal('1'), rounding=ROUND_FLOOR) if income else Decimal(0)}


PURCHASE_CHECK = 60  # сколько дней после покупки проверяется остаток: в них попадает полный месяц платежей и доходов


def purchase_plan(points, price, day, reserve=0, check=PURCHASE_CHECK):
    """Хватит ли свободных денег на покупку в выбранный день и когда её можно сделать раньше всего.

    points — прогноз из cash_forecast [(день, остаток)]. Покупка в день d уменьшает все остатки с этого дня на price.
    Она по силам, если самый низкий остаток за check дней после неё не меньше запаса reserve.
    """
    last = len(points) - check - 1  # позже не хватает дней прогноза для проверки

    def option(index):
        low_day, low = min(points[index:index + check + 1], key=lambda point: point[1])
        return {'day': points[index][0], 'left': points[index][1] - price, 'low': low - price, 'low_day': low_day,
                'ok': low - price >= reserve, 'short': max(reserve - (low - price), 0),
                'most': max(low - reserve, 0) // 100 * 100, 'before': low}

    start = points[0][0]
    index = (day - start).days
    if not 0 <= index <= last:
        raise UserError(f'Выберите день покупки от {start:%d.%m.%Y} до {points[last][0]:%d.%m.%Y}.')
    options = [option(i) for i in range(last + 1)]
    chosen = options[index]
    return {'chosen': chosen, 'options': options,
            'soonest': next((o for o in options if o['ok']), None),
            'later': next((o for o in options[index:] if o['ok']), None)}


GOAL_WEIGHTS = {1: 'Низкая', 2: 'Обычная', 3: 'Высокая'}
GOAL_METHODS = [('share', 'Всем понемногу'), ('due', 'Сначала ближайший срок'), ('weight', 'Сначала самая важная'),
                ('cheap', 'Сначала самая дешёвая'), ('value', 'Сначала выгодная по важности')]
# Порядок целей, когда деньги идут сначала одной: меньший ключ — раньше. «Выгодная» — меньше осталось накопить на единицу важности.
GOAL_ORDER = {'due': lambda g: (g['months'], -g['weight'], g['id']),
              'weight': lambda g: (-g['weight'], g['months'], g['id']),
              'cheap': lambda g: (g['left'], -g['weight'], g['months'], g['id']),
              'value': lambda g: (Fraction(g['left'], g['weight']), g['months'], g['id'])}
# Что считать лучшим способом: первый показатель главный, остальные решают при равенстве.
GOAL_RULES = {'delay': ('Наименьшее опоздание', lambda p: (p['penalty'], -p['on_time'])),
              'count': ('Больше целей в срок', lambda p: (-p['on_time'], p['penalty'])),
              'first': ('Быстрее первая готовая цель', lambda p: (p['soonest'] or GOAL_LIMIT + 1, p['penalty'], -p['on_time']))}
GOAL_LIMIT = 600  # месяцев; дальше считаем, что цель при такой сумме недостижима


def months_left(due, today):
    """Сколько ежемесячных взносов до срока — как в goal_status."""
    return max((due.year - today.year) * 12 + due.month - today.month, 1)


def split_month(goals, budget, method, month):
    """Взносы одного месяца: {id цели: сумма}. goals — словари id, left, months, weight."""
    active = [g for g in goals if g['left'] > 0]
    paid = {g['id']: 0 for g in goals}
    if method != 'share':
        for goal in sorted(active, key=GOAL_ORDER[method]):
            paid[goal['id']] = min(goal['left'], budget)
            budget -= paid[goal['id']]
        return paid
    # Нужный взнос — остаток, делённый на месяцы до срока. Не хватает на все — делим пропорционально «взнос × важность».
    need = {}
    for goal in active:
        rest = max(goal['months'] - month + 1, 1)
        need[goal['id']] = min(goal['left'], -(-goal['left'] // (rest * 100)) * 100)
    if sum(need.values()) <= budget:
        return paid | need
    while active:
        total = sum(need[g['id']] * g['weight'] for g in active)
        full = [g for g in active if budget * g['weight'] >= total]  # доля не меньше нужного взноса
        if not full:
            break
        for goal in full:
            paid[goal['id']] = need[goal['id']]
        budget -= sum(need[g['id']] for g in full)
        active = [g for g in active if g not in full]
    if active:
        for goal in active:
            paid[goal['id']] = budget * need[goal['id']] * goal['weight'] // total // 100 * 100
        first = max(active, key=lambda g: (g['weight'], -g['months'], -g['id']))
        spare = budget - sum(paid[g['id']] for g in active)
        paid[first['id']] += min(spare, first['left'] - paid[first['id']])
    return paid


def goal_priorities(goals, budget, weights, today, rule='delay'):
    """Как разделить ежемесячную сумму между целями: пять способов считаются помесячно и сравниваются.

    Лучший способ выбирается по правилу rule из GOAL_RULES. Обычное — наименьшее взвешенное опоздание:
    сумма «месяцы опоздания × важность» по всем целям.
    enough — наименьшая сумма в месяц, при которой все цели успевают: для каждого срока остаток всех целей
    с этим или более ранним сроком делится на число месяцев до него, берётся максимум.
    """
    items = [{'id': g['id'], 'name': g['name'], 'left': g['target_minor'] - g['saved_minor'], 'months': months_left(g['due_on'], today),
              'weight': weights.get(g['id'], 2)} for g in goals if g['saved_minor'] < g['target_minor']]
    if not items:
        return None
    enough = max(-(-sum(g['left'] for g in items if g['months'] <= m) // (m * 100)) * 100 for m in {g['months'] for g in items})
    plans = []
    for method, title in GOAL_METHODS:
        state, done, first = [dict(g) for g in items], {}, None
        for month in range(1, GOAL_LIMIT + 1):
            paid = split_month(state, budget, method, month)
            first = first or paid
            for goal in state:
                if goal['left'] > 0:
                    goal['left'] -= paid[goal['id']]
                    if goal['left'] <= 0:
                        done[goal['id']] = month
            if len(done) == len(items):
                break
        late = {g['id']: max(done.get(g['id'], GOAL_LIMIT + 1) - g['months'], 0) for g in items}
        plans.append({'method': method, 'title': title, 'first': first, 'done': {g['id']: done.get(g['id']) for g in items}, 'late': late,
                      'on_time': sum(not value for value in late.values()), 'late_total': sum(late.values()),
                      'soonest': min(done.values(), default=None),
                      'penalty': sum(late[g['id']] * g['weight'] for g in items)})
    for plan in plans:
        plan['rank'] = GOAL_RULES[rule][1](plan)
    best = min(plans, key=lambda plan: plan['rank'])  # при равенстве — первый по списку
    return {'goals': items, 'plans': plans, 'best': best, 'enough': enough}


# --- Выгрузка в Excel и CSV -------------------------------------------------------------------
# Порядок столбцов — как в таблице «Операций». Цвета — светлая тема «Графита» (theme.py).

EXPORT_COLUMNS = ['Номер', 'Дата', 'Тип', 'Категория или цель', 'Счёт', 'Комментарий', 'Сумма, ₸']
SHEET = dict(ink='09090B', band='18181B', on_band='FFFFFF', soft='A1A1AA', muted='52525B', line='E4E4E7', zebra='FAFAFA',
             raised='F4F4F5', good='15803D', danger='B91C1C', warning='B45309', heat='C4C4CC')
SHEET_FONT = 'Segoe UI'
TENGE = '#,##0.00'


def export_values(row):
    return (record_number(row), row['happened_on'], OP_KINDS[row['kind']], row['category'], row['account'], row['memo'],
            Decimal(row['amount_minor']) / 100)


def csv_text(value):
    """Текст, похожий на формулу, Excel не должен выполнять."""
    return "'" + value if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')) else value


def csv_sum(value):
    """Сумма в тенге: всегда две цифры после запятой. Пустое значение — пустая ячейка."""
    return '' if value is None else f'{value:.2f}'.replace('.', ',')


def write_csv(path, header, rows):
    with open(path, 'w', encoding='utf-8-sig', newline='') as output:
        writer = csv.writer(output, delimiter=';')
        writer.writerow(header)
        writer.writerows(rows)


def styled_sheet(title, subtitle, name, widths):
    """Книга с шапкой MoneyTwin: тёмная полоса с названием, заголовок и пояснение. Дальше — четвёртая строка."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    book = Workbook()
    book.properties.creator = 'MoneyTwin'
    book.properties.title = title
    sheet = book.active
    sheet.title = name
    sheet.sheet_view.showGridLines = False
    for index, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
        sheet.cell(1, index).fill = PatternFill('solid', fgColor=SHEET['band'])
    for row, value, font, height in ((1, 'MoneyTwin', Font(name=SHEET_FONT, size=14, bold=True, color=SHEET['on_band']), 30),
                                     (2, title, Font(name=SHEET_FONT, size=16, bold=True, color=SHEET['ink']), 32),
                                     (3, subtitle, Font(name=SHEET_FONT, size=10, color=SHEET['muted']), 20)):
        cell = sheet.cell(row, 1, value)
        cell.font, cell.alignment = font, Alignment(vertical='center')
        sheet.row_dimensions[row].height = height
    return book, sheet


def sheet_header(sheet, row, titles, right):
    from openpyxl.styles import Alignment, Font, PatternFill

    for index, title in enumerate(titles, 1):
        cell = sheet.cell(row, index, title)
        cell.font = Font(name=SHEET_FONT, size=10, bold=True, color=SHEET['on_band'])
        cell.fill = PatternFill('solid', fgColor=SHEET['band'])
        cell.alignment = Alignment(horizontal='right' if index in right else 'left', vertical='center', wrap_text=True,
                                   indent=int(index not in right and index - 1 in right))
    sheet.row_dimensions[row].height = 26


def sheet_row(sheet, row, values, right, zebra=False, tones=None, bold=False):
    """Строка таблицы. tones — {номер столбца: цвет текста}. Строки записываются текстом, а не формулой."""
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    border = Border(bottom=Side('thin', color=SHEET['line']), top=Side('medium', color=SHEET['band']) if bold else None)
    for index, value in enumerate(values, 1):
        cell = sheet.cell(row, index, value)
        if isinstance(value, str):
            cell.data_type = 's'
        elif isinstance(value, Decimal):
            cell.number_format = TENGE
        elif isinstance(value, date):
            cell.number_format = 'dd.mm.yyyy'
        cell.font = Font(name=SHEET_FONT, size=10, bold=bold, color=(tones or {}).get(index, SHEET['ink']))
        cell.alignment = Alignment(horizontal='right' if index in right else 'left', vertical='center',
                                   indent=int(index not in right and index - 1 in right))  # отступ от суммы слева
        cell.border = border
        if zebra or bold:
            cell.fill = PatternFill('solid', fgColor=SHEET['raised' if bold else 'zebra'])
    sheet.row_dimensions[row].height = 20


def finish_sheet(book, sheet, header, path, freeze):
    """Закреплённые заголовки и печать: альбомный лист по ширине, заголовок таблицы на каждой странице."""
    sheet.freeze_panes = freeze
    sheet.page_setup.orientation = 'landscape'
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = 1, 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.print_title_rows = f'{header}:{header}'
    sheet.oddFooter.left.text = 'MoneyTwin'
    sheet.oddFooter.right.text = '&P / &N'
    book.save(path)


def export_operations(path, rows, today=None):
    """Операции в Excel или CSV. Итоги считают только доходы и расходы: переводы и цели — движение своих денег."""
    rows = list(rows)
    if not str(path).lower().endswith('.xlsx'):
        write_csv(path, EXPORT_COLUMNS, [
            [number, f'{day:%d.%m.%Y}', kind, csv_text(category), csv_text(account), csv_text(memo), csv_sum(amount)]
            for number, day, kind, category, account, memo, amount in map(export_values, rows)])
        return
    from openpyxl.styles import Alignment, Font

    today = today or date.today()
    days = [row['happened_on'] for row in rows]
    period = f'{min(days):%d.%m.%Y} — {max(days):%d.%m.%Y}' if rows else 'Операций нет'
    book, sheet = styled_sheet('Операции', f'{period}  ·  записей: {len(rows)}  ·  выгружено {today:%d.%m.%Y}',
                               'Операции', [10, 13, 14, 25, 38, 46, 18])
    sums = {kind: Decimal(sum(row['amount_minor'] for row in rows if row['kind'] == kind)) / 100 for kind in KINDS}
    totals = [('Доходы', sums['income'], SHEET['good']), ('Расходы', sums['expense'], SHEET['danger']),
              ('Разница', sums['income'] - sums['expense'], SHEET['ink'])]
    for row, (title, value, tone) in enumerate(totals, 4):
        sheet.cell(row, 1, title).font = Font(name=SHEET_FONT, size=10, color=SHEET['muted'])
        sheet.merge_cells(start_row=row, end_row=row, start_column=3, end_column=4)  # в одной узкой ячейке Excel показал бы ####
        cell = sheet.cell(row, 3, value)
        cell.font = Font(name=SHEET_FONT, size=12, bold=True, color=tone)
        cell.number_format = TENGE + ' "₸"'
        cell.alignment = Alignment(horizontal='left', vertical='center')
        sheet.row_dimensions[row].height = 20
    header = 8
    sheet_header(sheet, header, EXPORT_COLUMNS, (7,))
    colors = {'income': SHEET['good'], 'expense': SHEET['danger']}
    for index, record in enumerate(rows, header + 1):
        sheet_row(sheet, index, export_values(record), (7,), zebra=(index - header) % 2 == 0,
                  tones={7: colors.get(record['kind'], SHEET['muted']), 6: SHEET['muted']})
    sheet.auto_filter.ref = f'A{header}:G{max(sheet.max_row, header)}'
    finish_sheet(book, sheet, header, path, f'A{header + 1}')


def export_pivot(path, table, today=None):
    """Сводная в Excel или CSV: категории по строкам, месяцы по столбцам, затем обычный уровень и отклонение."""
    header = ['Категория'] + [f'{m:%m.%Y}' for m in table['months']] + ['Обычно, ₸', 'Отклонение, ₸', 'Оценка']

    def values(item):
        return [item['name'], *(None if v is None else Decimal(v) / 100 for v in (*item['values'], item['usual'], item['delta'])),
                item['status']]

    lines = [*table['lines'], table['total']]
    if not str(path).lower().endswith('.xlsx'):
        write_csv(path, header, [[csv_text(row[0]), *map(csv_sum, row[1:-1]), row[-1]] for row in map(values, lines)])
        return
    from openpyxl.formatting.rule import ColorScaleRule
    from openpyxl.utils import get_column_letter

    today = today or date.today()
    months, last = table['months'], len(header)
    kind = 'Расходы' if table['kind'] == 'expense' else 'Доходы'
    book, sheet = styled_sheet(f'{kind} по категориям и месяцам',
                               f'{months[0]:%m.%Y} — {months[-1]:%m.%Y}, суммы в тенге  ·  «Обычно» — среднее до трёх прошлых месяцев  '
                               f'·  выгружено {today:%d.%m.%Y}', 'Сводная', [27] + [15] * (last - 2) + [17])
    top, right = 5, range(2, last)
    sheet_header(sheet, top, header, right)
    for index, item in enumerate(lines, top + 1):
        tone = SHEET.get(item['tone'], SHEET['muted'])
        sheet_row(sheet, index, values(item), right, bold=item is table['total'], tones={last - 1: tone, last: tone})
    if table['lines']:
        sheet.conditional_formatting.add(
            f'B{top + 1}:{get_column_letter(len(months) + 1)}{top + len(table["lines"])}',
            ColorScaleRule(start_type='num', start_value=0, start_color='FFFFFF', end_type='max', end_color=SHEET['heat']))
    finish_sheet(book, sheet, top, path, f'B{top + 1}')
