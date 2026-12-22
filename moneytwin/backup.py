"""Резервная копия записей пользователя в файле JSON и восстановление из неё.

Счета и цели в файле связаны ключами, категории записаны названием и типом: так копию из локальной базы
можно восстановить в облаке и наоборот. Пароль и настройки профиля в копию не входят.
"""
import json
from datetime import date

from .finance import ACCOUNT_KINDS, CADENCES, CURRENCIES, GOAL_KINDS, KINDS, MAX_MINOR, UserError

# Версия 2 добавила валюту и признак «видно семье» у счетов, суммы в валюте у операций и обменов.
# Копии версии 1 читаются: их счета считаются счетами в тенге.
FORMAT, VERSION = 'moneytwin-backup', 2
LIMITS = {'accounts': 100, 'goals': 200, 'operations': 20000, 'transfers': 20000, 'budgets': 5000, 'recurring': 500,
          'rules': 3000}
TITLES = {'accounts': 'Счета', 'operations': 'Операции (доходы, расходы, цели)', 'transfers': 'Переводы между счетами',
          'goals': 'Цели', 'budgets': 'Лимиты', 'recurring': 'Регулярные платежи', 'rules': 'Правила импорта выписки'}
BROKEN = 'Файл не похож на резервную копию MoneyTwin или повреждён.'


def iso(value):
    return value.isoformat() if isinstance(value, date) else str(value)[:10]


def optional(value):
    return None if value is None else int(value)


def make_backup(sections, user, created):
    """sections — ответ Store.backup() или CloudStore.backup(): числа и даты приводятся к виду для JSON."""
    return {
        'format': FORMAT, 'version': VERSION, 'created': created.isoformat(timespec='minutes'),
        'user': {'name': user['name'], 'login': user['login']},
        'accounts': [{'key': int(a['key']), 'name': a['name'], 'kind': a['kind'], 'opening': int(a['opening']),
                      'currency': a.get('currency') or 'KZT', 'shared': bool(a.get('shared'))} for a in sections['accounts']],
        'goals': [{'key': int(g['key']), 'name': g['name'], 'target': int(g['target']), 'saved': int(g['saved']),
                   'due': iso(g['due'])} for g in sections['goals']],
        'operations': [{'kind': o['kind'], 'amount': int(o['amount']), 'foreign': optional(o.get('foreign')), 'day': iso(o['day']),
                        'category': o['category'],
                        'account': int(o['account']), 'goal': optional(o['goal']), 'memo': o['memo']}
                       for o in sections['operations']],
        'transfers': [{'source': int(t['source']), 'destination': int(t['destination']), 'amount': int(t['amount']),
                       'received': optional(t.get('received')), 'day': iso(t['day']), 'memo': t['memo']} for t in sections['transfers']],
        'budgets': [{'category': b['category'], 'month': iso(b['month']), 'amount': int(b['amount'])} for b in sections['budgets']],
        'recurring': [{'name': r['name'], 'kind': r['kind'], 'amount': int(r['amount']), 'category': r['category'],
                       'account': int(r['account']), 'cadence': r['cadence'], 'next_on': iso(r['next_on']),
                       'anchor_day': int(r['anchor_day'])} for r in sections['recurring']],
        'rules': [{'pattern': r['pattern'], 'kind': r['kind'], 'category': r['category']} for r in sections['rules']],
    }


def write_backup(path, data):
    with open(path, 'w', encoding='utf-8') as file:
        json.dump(data, file, ensure_ascii=False, indent=1)


def read_backup(path):
    try:
        with open(path, encoding='utf-8-sig') as file:
            data = json.load(file)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise UserError(BROKEN) from error
    parse_backup(data)
    return data


def parse_backup(data):
    """Проверяет копию целиком и возвращает её с датами вместо строк. Ничего не пишет."""
    def fail(message=BROKEN):
        raise UserError(message)

    def text(value, limit, empty=False):
        if not isinstance(value, str) or len(value.strip()) > limit or '\x00' in value or (not empty and not value.strip()):
            fail()
        return value.strip()

    def number(value, low=1):
        if type(value) is not int or not low <= value <= MAX_MINOR:
            fail()
        return value

    def day(value):
        try:
            return date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else fail()
        except ValueError:
            fail()

    def choice(value, options):
        if value not in options:
            fail()
        return value

    if not isinstance(data, dict) or data.get('format') != FORMAT:
        fail()
    if data.get('version') not in (1, VERSION):
        fail('Эта копия сделана другой версией MoneyTwin.')
    for name, limit in LIMITS.items():
        items = data.get(name)
        if not isinstance(items, list) or len(items) > limit or not all(isinstance(item, dict) for item in items):
            fail()

    accounts, names = {}, set()
    for a in data['accounts']:
        key, name = number(a.get('key')), text(a.get('name'), 100)
        if key in accounts or name.casefold() in names:
            fail('В копии повторяются счета.')
        names.add(name.casefold())
        accounts[key] = {'name': name, 'kind': choice(a.get('kind'), ACCOUNT_KINDS), 'opening': number(a.get('opening'), 0),
                         'currency': choice(a.get('currency', 'KZT'), CURRENCIES), 'shared': choice(a.get('shared', False), (True, False))}
    goals = {}
    for g in data['goals']:
        key = number(g.get('key'))
        if key in goals:
            fail()
        goals[key] = {'name': text(g.get('name'), 100), 'target': number(g.get('target')), 'saved': number(g.get('saved'), 0),
                      'due': day(g.get('due'))}

    def account(value):
        if value not in accounts:
            fail()
        return value

    operations, saved = [], {key: goal['saved'] for key, goal in goals.items()}
    for o in data['operations']:
        kind = choice(o.get('kind'), (*KINDS, *GOAL_KINDS))
        row = {'kind': kind, 'amount': number(o.get('amount')), 'day': day(o.get('day')), 'account': account(o.get('account')),
               'memo': text(o.get('memo', ''), 500, True), 'category': None, 'goal': None,
               'foreign': None if o.get('foreign') is None else number(o.get('foreign'))}
        if (accounts[row['account']]['currency'] != 'KZT') != (row['foreign'] is not None):
            fail()
        if kind in GOAL_KINDS and row['foreign'] is not None:
            fail()
        if kind in KINDS:
            if o.get('goal') is not None:
                fail()
            row['category'] = text(o.get('category'), 100)
        else:
            if o.get('goal') not in goals:
                fail()
            row['goal'] = o['goal']
            saved[o['goal']] += row['amount'] if kind == 'to_goal' else -row['amount']
        operations.append(row)
    for key, value in saved.items():
        if value < 0:
            fail(f"В копии из цели «{goals[key]['name']}» снято больше, чем отложено.")
    transfers = []
    for t in data['transfers']:
        source, destination = account(t.get('source')), account(t.get('destination'))
        if source == destination:
            fail()
        received = None if t.get('received') is None else number(t.get('received'))
        pair = {accounts[source]['currency'], accounts[destination]['currency']}
        if (len(pair) == 1) != (received is None) or len(pair) == 2 and 'KZT' not in pair:
            fail()
        transfers.append({'source': source, 'destination': destination, 'amount': number(t.get('amount')), 'received': received,
                          'day': day(t.get('day')), 'memo': text(t.get('memo', ''), 500, True)})
    budgets, seen = [], set()
    for b in data['budgets']:
        row = {'category': text(b.get('category'), 100), 'month': day(b.get('month')), 'amount': number(b.get('amount'))}
        if row['month'].day != 1 or (row['category'].casefold(), row['month']) in seen:
            fail()
        seen.add((row['category'].casefold(), row['month']))
        budgets.append(row)
    recurring = []
    for r in data['recurring']:
        anchor = r.get('anchor_day')
        if type(anchor) is not int or not 1 <= anchor <= 31:
            fail()
        recurring.append({'name': text(r.get('name'), 100), 'kind': choice(r.get('kind'), KINDS), 'amount': number(r.get('amount')),
                          'category': text(r.get('category'), 100), 'account': account(r.get('account')),
                          'cadence': choice(r.get('cadence'), CADENCES), 'next_on': day(r.get('next_on')), 'anchor_day': anchor})
        if accounts[recurring[-1]['account']]['currency'] != 'KZT':
            fail()
    rules, seen = [], set()
    for r in data['rules']:
        row = {'pattern': text(r.get('pattern'), 200), 'kind': choice(r.get('kind'), KINDS), 'category': text(r.get('category'), 100)}
        if (row['pattern'], row['kind']) in seen:
            fail()
        seen.add((row['pattern'], row['kind']))
        rules.append(row)
    return {'accounts': accounts, 'goals': goals, 'operations': operations, 'transfers': transfers, 'budgets': budgets,
            'recurring': recurring, 'rules': rules}


def counts(data):
    return {name: len(data[name]) for name in TITLES}


def used_categories(data):
    """(название, тип) всех категорий, на которые ссылается копия."""
    used = {(o['category'], o['kind']) for o in data['operations'] if o['kind'] in KINDS}
    used |= {(b['category'], 'expense') for b in data['budgets']}
    used |= {(r['category'], r['kind']) for r in data['recurring']}
    used |= {(r['category'], r['kind']) for r in data['rules']}
    return used


def adapt_categories(data, categories):
    """Категории копии, которых нет в этой базе, заменяются на «Другое» того же типа (или первую активную).

    categories — Store.categories(active_only=False). Возвращает новую копию и список замен [(было, тип, стало)]."""
    known = {(c['name'].casefold(), c['kind']): c['name'] for c in categories}
    fallback = {}
    for kind in KINDS:
        active = sorted(c['name'] for c in categories if c['kind'] == kind and c['active'])
        fallback[kind] = known.get(('другое', kind)) if ('другое', kind) in known else (active[0] if active else None)
    replaced = {}
    for name, kind in sorted(used_categories(data)):
        if (name.casefold(), kind) not in known:
            if fallback[kind] is None:
                raise UserError(f'В этой базе нет категорий типа «{KINDS[kind]}».')
            replaced[(name.casefold(), kind)] = (name, kind, fallback[kind])

    def fix(name, kind):
        return replaced[(name.casefold(), kind)][2] if (name.casefold(), kind) in replaced else known[(name.casefold(), kind)]

    result = json.loads(json.dumps(data))
    for o in result['operations']:
        if o['kind'] in KINDS:
            o['category'] = fix(o['category'], o['kind'])
    for r in result['recurring']:
        r['category'] = fix(r['category'], r['kind'])
    # После замены у двух лимитов или правил может оказаться одна категория: лимиты складываются, правило остаётся последнее.
    budgets = {}
    for b in result['budgets']:
        b['category'] = fix(b['category'], 'expense')
        key = (b['category'], b['month'])
        if key in budgets:
            budgets[key]['amount'] = min(budgets[key]['amount'] + b['amount'], MAX_MINOR)
        else:
            budgets[key] = b
    result['budgets'] = list(budgets.values())
    for r in result['rules']:
        r['category'] = fix(r['category'], r['kind'])
    return result, sorted(replaced.values())
