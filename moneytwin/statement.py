"""Импорт выписки Kaspi Gold (PDF из приложения Kaspi.kz).

Разбор выписки, сверка с итогами банка и предложения: какой записью в MoneyTwin стать каждой строке.
Ничего не пишет в базу: загрузку выполняет Store.import_statement одной транзакцией.
"""
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime

from .finance import UserError, money


ROW = re.compile(r'^(\d\d\.\d\d\.\d\d)\s+([+-])\s+([\d\s ]+,\d\d)\s*₸\s+(.+)$')
AMOUNT = r'([+-])\s*([\d\s ]+,\d\d)\s*₸'
OP_TAIL = re.compile(r'^[а-яё ]{1,24}$')

# Тип строки по столбцу «Операция» выписки.
SOURCES = [('перевод на свой', 'to_own'), ('поступление', 'from_own'), ('покупка', 'purchase'),
           ('перевод', 'transfer'), ('пополнение', 'topup'), ('снятие', 'withdrawal'), ('разное', 'fee')]

# Категории покупок по названию продавца, если пользователь ещё не задал своё правило.
KEYWORDS = [
    ('Транспорт', ['avtobys', 'yandex.go', 'яндекс go', 'onay', 'такси', 'taxi', 'bolt', 'indrive', 'uber', 'азс',
                   'helios', 'sinooil', 'qazaqoil', 'парковк', 'parking', 'kaspi travel', 'air astana', 'fly arystan',
                   'scat', 'aviata', 'chocotravel', 'ктж', 'temir zholy']),
    ('Кафе и рестораны', ['coffee', 'кофе', 'кофейн', 'cafe', 'кафе', 'bake', 'bakery', 'пекарн', 'cake', 'торт',
                          'kfc', 'burger', 'бургер', 'mcdonald', 'starbucks', 'pizza', 'пицц', 'sushi', 'суши', 'doner',
                          'донер', 'shawarma', 'шаурм', 'ресторан', 'restaurant', 'grill', 'гриль', 'lounge', 'bar ',
                          'chocofood', 'wolt', 'glovo', 'yandex eda', 'яндекс еда']),
    ('Одежда и обувь', ['lc waikiki', 'pull&bear', 'pull and bear', 'zara', 'bershka', 'stradivarius', 'mango',
                        'sneaker', 'h&m', 'defacto', 'koton', 'adidas', 'nike', 'puma', "colin's", 'ostin', 'gloria jeans',
                        'sportmaster', 'спортмастер', 'new balance', 'reebok', 'massimo dutti', 'uniqlo', 'обув', 'одежд']),
    ('Покупки онлайн', ['pinduoduo', 'temu', 'aliexpress', 'wildberries', 'ozon', 'shein', 'amazon', 'ebay',
                        'xiaomi', 'apple store', 'technodom', 'sulpak', 'mechta', 'алсер', 'alser', 'kaspi магазин',
                        'kaspi.kz магазин', 'satu.kz', 'lamoda']),
    ('Связь и подписки', ['tele2', 'beeline', 'kcell', 'activ', 'altel', 'казахтелеком', 'telecom', 'google *', 'youtube',
                          'telegram', 'spotify', 'netflix', 'apple.com', 'yandex plus', 'icloud']),
    ('Здоровье', ['pharm', 'аптек', 'apteka', 'фарм', 'clinic', 'клиник', 'стоматолог', 'medical', 'invitro']),
    ('Развлечения', ['cinema', 'кино', 'kinopark', 'chaplin', 'steam', 'playstation', 'боулинг', 'bowling', 'ticketon']),
    ('Жильё', ['коммунал', 'алсеко', 'энергосбыт', 'astana-erc', 'ерц', 'аренд', 'ксж', 'osi ', 'оси ']),
    ('Продукты', ['qmart', 'magnum', 'small', 'galmart', 'анвар', 'magazin', 'магазин', 'маркет', 'market', 'zhanbota',
                  'lepestka', 'лепестка', 'берекел', 'toimart', 'супермаркет', 'продукт', 'astykzhan', 'dina']),
]
DEFAULTS = {'purchase': 'Другое', 'fee': 'Другое', 'transfer': 'Переводы людям', 'topup': 'Переводы от людей',
            'other_out': 'Другое', 'other_in': 'Переводы от людей',
            # Банкомат без счёта «Наличные» (галочка в окне импорта): снятие — расход, внесение — доход.
            'withdrawal': 'Снятие наличных', 'cash_in': 'Внесение наличных'}


@dataclass
class StatementRow:
    day: date
    amount: int  # тиыны, всегда больше нуля
    incoming: bool
    operation: str
    details: str

    @property
    def source(self):
        text = self.operation.casefold()
        for prefix, source in SOURCES:
            if text.startswith(prefix):
                if source == 'topup' and 'банкомат' in self.details.casefold():
                    return 'cash_in'
                return source
        return 'other_in' if self.incoming else 'other_out'

    @property
    def signed(self):
        return self.amount if self.incoming else -self.amount


@dataclass
class Statement:
    card: str
    start: date
    end: date
    opening: int
    closing: int
    rows: list

    @property
    def title(self):
        return f'Kaspi Gold *{self.card}' if self.card else 'Kaspi Gold'


def parse_day(text):
    return datetime.strptime(text, '%d.%m.%y').date()


def parse_minor(text):
    whole, cents = re.sub(r'[\s ]', '', text).split(',')
    return int(whole) * 100 + int(cents)


def pattern_key(details):
    """Ключ правила категории: детали строки без регистра и лишних пробелов."""
    return re.sub(r'\s+', ' ', details.casefold()).strip()[:200]


def parse_pages(pages):
    """Разбор текста страниц выписки. pages — список строк, по одной на страницу PDF."""
    text = '\n'.join(pages)
    if 'kaspi' not in text.casefold() or 'ВЫПИСКА' not in text:
        raise UserError('Это не выписка Kaspi Gold. Скачайте её в приложении Kaspi.kz: Kaspi Gold → Выписка → PDF.')
    period = re.search(r'за период с (\d\d\.\d\d\.\d\d) по (\d\d\.\d\d\.\d\d)', text)
    if not period:
        raise UserError('В выписке не найден период. Проверьте, что файл скачан из Kaspi.kz целиком.')
    start, end = parse_day(period[1]), parse_day(period[2])
    balances = {parse_day(m[1]): (1 if m[2] == '+' else -1) * parse_minor(m[3])
                for m in re.finditer(r'Доступно на (\d\d\.\d\d\.\d\d):?\s+' + AMOUNT, text)}
    if start not in balances or end not in balances:
        raise UserError('В выписке не найдены остатки на начало и конец периода.')
    card = re.search(r'Номер карты:\s*\*(\d{4})', text)

    rows = []
    for page in pages:
        current = None  # продолжение строки переносится только внутри страницы, сразу после строки операции
        for raw in page.splitlines():
            line = raw.strip()
            match = ROW.match(line)
            if match:
                operation, details = (re.split(r'\s{3,}', match[4].strip(), maxsplit=1) + [''])[:2]
                current = StatementRow(parse_day(match[1]), parse_minor(match[3]), match[2] == '+',
                                       operation.strip(), details.strip())
                rows.append(current)
            elif current is None or not line or line.startswith('- ') or 'Сумма заблокирована' in line:
                current = None if line.startswith('- ') else current
            elif raw[:1].isspace() or line.startswith('('):
                current.details = f'{current.details} {line}'.strip()
            elif OP_TAIL.match(line):
                current.operation = f'{current.operation} {line}'
            else:
                current = None
    if not rows:
        raise UserError('В выписке нет операций за выбранный период.')
    total = sum(row.signed for row in rows)
    if balances[start] + total != balances[end]:
        raise UserError('Выписку не удалось сверить с итогами банка: '
                        f'{money(balances[start])} + {money(total, signed=True)} ≠ {money(balances[end])}. '
                        'Возможно, файл другого формата.')
    return Statement(card[1] if card else '', start, end, balances[start], balances[end], rows)


def read_kaspi(path):
    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError as error:  # pragma: no cover - зависит от установки
        raise UserError('Для импорта PDF установите пакет pypdf (pip install -r requirements.txt).') from error
    try:
        reader = PdfReader(str(path))
        pages = [page.extract_text() or '' for page in reader.pages]
    except (OSError, PdfReadError, ValueError) as error:
        raise UserError('Не удалось открыть PDF. Проверьте, что файл не повреждён и не защищён паролем.') from error
    return parse_pages(pages)


# --- Предложения -------------------------------------------------------------------------------

def guess_category(row, rules, categories):
    """Категория для дохода или расхода: своё правило пользователя, затем ключевые слова, затем запасная.
    rules: {(pattern, kind): category_id}; categories: {(kind, name): id} только активных категорий."""
    kind = 'income' if row.incoming else 'expense'
    own = rules.get((pattern_key(row.details), kind))
    if own is not None:
        return own
    name = None
    text = row.details.casefold()
    if row.source == 'purchase' and row.incoming:
        # Деньги, пришедшие по строке «Покупка», — возврат от продавца, а не заработок.
        name = 'Возвраты'
    elif row.source == 'purchase':
        name = next((title for title, words in KEYWORDS if any(word in text for word in words)), None)
    elif row.source == 'fee' and 'комисси' in text:
        name = 'Комиссии банка'
    name = name or DEFAULTS.get(row.source, 'Другое' if kind == 'expense' else 'Переводы от людей')
    found = categories.get((kind, name))
    if found is None:  # категории нет (не добавлена администратором, переименована или в архиве)
        # Запасная — «Другое» у расходов и «Переводы от людей» у доходов. Первая попавшаяся категория дохода
        # была бы «Зарплатой», и возврат за покупку выглядел бы как заработок.
        found = categories.get((kind, 'Другое' if kind == 'expense' else 'Переводы от людей'))
        found = found or next((i for (k, _), i in categories.items() if k == kind), None)
    return found


CASH_SOURCES = ('withdrawal', 'cash_in')


def suggest(statement, rules, categories, cash_as_flow=False):
    """Какой записью стать каждой строке. action: income, expense или перевод с участием другого счёта:
    to_cash / from_cash (банкомат) и to_deposit / from_deposit (свой счёт в Kaspi).
    cash_as_flow — наличные не ведутся отдельным счётом: снятие в банкомате сразу расход, внесение — доход."""
    links = {'withdrawal': 'to_cash', 'cash_in': 'from_cash', 'to_own': 'to_deposit', 'from_own': 'from_deposit'}
    if cash_as_flow:
        links = {key: value for key, value in links.items() if key not in CASH_SOURCES}
    plan = []
    for row in statement.rows:
        action = links.get(row.source) or ('income' if row.incoming else 'expense')
        category = guess_category(row, rules, categories) if action in ('income', 'expense') else None
        plan.append({'row': row, 'action': action, 'category_id': category})
    return plan


def record_key(day, kind, amount, memo):
    return day, kind, amount, pattern_key(memo)


def mark_duplicates(plan, existing, account_id):
    """Строки, которые уже есть на счёте (та же дата, тип, сумма и комментарий), помечаются duplicate.
    Одинаковые покупки в один день учитываются по количеству. existing — строки operations()."""
    stock = Counter(record_key(o['happened_on'], 'transfer' if o['kind'] == 'transfer' else o['kind'],
                               o['amount_minor'], o['memo'])
                    for o in existing if account_id in (o['account_id'], o.get('destination_id')))
    for item in plan:
        row = item['row']
        kind = item['action'] if item['action'] in ('income', 'expense') else 'transfer'
        key = record_key(row.day, kind, row.amount, row.details)
        item['duplicate'] = stock[key] > 0
        if item['duplicate']:
            stock[key] -= 1
    return plan
