from calendar import monthrange
from datetime import date, timedelta


DEMO_PASSWORD = 'MoneyTwinDemo2026'

# День месяца, сумма в тенге, категория, комментарий, счёт.
EXPENSES = [
    (3, 86290, 'Продукты', 'Покупка продуктов', 'bank'),
    (5, 39280, 'Жильё', 'Коммунальные услуги', 'bank'),
    (7, 26180, 'Здоровье', 'Аптека', 'cash'),
    (12, 53920, 'Транспорт', 'Расходы на транспорт', 'bank'),
    (17, 18450, 'Продукты', 'Супермаркет', 'bank'),
    (25, 49102, 'Другое', 'Покупки для дома', 'bank'),
    (26, 49098, 'Развлечения', 'Отдых и мероприятия', 'bank'),
    (27, 5000, 'Транспорт', 'Такси', 'cash'),
]
# Три завершённых месяца с растущими расходами и текущий месяц.
MONTHS = [
    dict(scale=0.88, extra=120000, goal=25000),
    dict(scale=0.95, extra=180000, goal=23000),
    dict(scale=1.04, extra=90000, goal=20000),
    dict(scale=1.0, extra=0, goal=0),
]
MONTH_NAMES = ['январь', 'февраль', 'март', 'апрель', 'май', 'июнь', 'июль', 'август',
               'сентябрь', 'октябрь', 'ноябрь', 'декабрь']


# Валютный счёт в долларах. Суммы в тенге считаются по постоянному демо-курсу, чтобы демо не зависело от интернета;
# общий баланс оценивает доллары по курсу НБ РК, если он загружен, иначе по курсу последней долларовой операции.
DEMO_USD_RATE = 470
# Расходы Кайдара на общем счёте семьи: день месяца, сумма в тенге, категория, комментарий.
FAMILY_EXPENSES = [
    (4, 32500, 'Продукты', 'Продукты на неделю'),
    (11, 14800, 'Транспорт', 'Бензин'),
    (18, 21900, 'Развлечения', 'Кино всей семьёй'),
]

# Регулярные платежи: название, день месяца, сумма в тенге, категория, периодичность.
RECURRING = [
    ('Зарплата', 5, 250000, 'Зарплата', 'month'),
    ('Коммунальные услуги', 5, 40000, 'Жильё', 'month'),
    ('Интернет и мобильная связь', 15, 7990, 'Связь и подписки', 'month'),
    ('Абонемент в бассейн', 20, 18000, 'Здоровье', 'month'),
    ('Страховка автомобиля', 10, 48000, 'Другое', 'year'),
]


def shift_month(day, delta):
    index = day.year * 12 + day.month - 1 + delta
    return date(index // 12, index % 12 + 1, 1)


def seed_demo(store, today=None):
    if store.configured():
        return
    today = today or date.today()
    current = today.replace(day=1)
    with store.db.transaction():
        store.bootstrap_admin('Байбусин Кайдар', 'kaidar', DEMO_PASSWORD, '')
        store.register('Адилхан Олжас', 'olzhas', DEMO_PASSWORD, '')
        store.login('olzhas', DEMO_PASSWORD)
        categories = {row['name']: row for row in store.categories()}
        accounts = {row['kind']: row['id'] for row in store.accounts()}
        store.save_account('Банковский счёт', 'bank', 15_000_000, accounts['bank'])
        store.save_account('Наличные', 'cash', 15_000_000, accounts['cash'])
        due = shift_month(current, 3)
        store.save_goal('Новый ноутбук', 18_000_000, due.replace(day=monthrange(due.year, due.month)[1]))
        goal_id = store.goals()[0]['id']

        def add(day, amount, category, memo, account):
            item = categories[category]
            store.save_operation(item['kind'], round(amount) * 100, day, item['id'], accounts[account], memo)

        for offset, plan in zip(range(-3, 1), MONTHS):
            month = shift_month(current, offset)
            last = monthrange(month.year, month.month)[1]
            days = [d for d in range(1, last + 1) if offset < 0 or d <= today.day]
            previous = MONTH_NAMES[shift_month(month, -1).month - 1]
            if 5 in days:
                add(month.replace(day=5), 250000, 'Зарплата', f'Зарплата за {previous}', 'bank')
            if plan['extra'] and 20 in days:
                add(month.replace(day=20), plan['extra'], 'Подработка', 'Оплата проекта', 'bank')
            for day, amount, category, memo, account in EXPENSES:
                if day in days:
                    add(month.replace(day=day), amount * plan['scale'], category, memo, account)
            if plan['goal']:
                store.save_goal_move(goal_id, 'to_goal', plan['goal'] * 100, month.replace(day=min(6, last)),
                                     accounts['bank'], 'Откладываю с зарплаты')
            if offset == -1:
                store.save_transfer(accounts['bank'], accounts['cash'], 3_000_000, month.replace(day=8), 'Снял наличные')
        for category, amount in [('Продукты', 120000), ('Транспорт', 50000), ('Развлечения', 60000),
                                 ('Жильё', 50000), ('Здоровье', 40000), ('Другое', 60000)]:
            for offset in (-1, 0):
                store.save_budget(categories[category]['id'], shift_month(current, offset), amount * 100)
        for name, day, amount, category, cadence in RECURRING:
            month = current if today.day < day else shift_month(current, 1)
            if cadence == 'year':
                month = shift_month(current, 2)
            item = categories[category]
            store.save_recurring(name, item['kind'], amount * 100, item['id'], accounts['bank'], cadence, month.replace(day=day))
        seed_currency(store, today, current, accounts, categories)
        seed_inbox(store, today)
        seed_family(store, today, current, accounts, categories)
        store.logout()


# Черновики во «Входящих» Олжаса: как будто записаны с телефона (Telegram-бот и форма по Wi-Fi).
INBOX = [(0, 'expense', 120_000, 'Кофе', 'telegram'), (-1, 'expense', 240_000, 'Такси до офиса', 'telegram'),
         (-1, 'income', 1_500_000, 'Вернул долг', 'telegram'), (0, 'expense', 1_875_000, 'Продукты на неделю', 'wifi')]


def seed_inbox(store, today):
    for number, (shift, kind, amount, memo, source) in enumerate(INBOX, 1):
        store.add_inbox(kind, amount, today + timedelta(days=shift), memo, source, f'demo:{number}' if source == 'telegram' else None)


def seed_currency(store, today, current, accounts, categories):
    """Долларовый счёт Олжаса: обмен 47 000 ₸ → 100 $ и ежемесячная подписка 15,99 $."""
    store.save_account('Долларовый счёт', 'bank', 20_000, currency='USD')
    usd = next(a['id'] for a in store.accounts() if a['currency'] == 'USD')
    store.save_transfer(accounts['bank'], usd, 4_700_000, shift_month(current, -2).replace(day=9), 'Купил доллары',
                        received=10_000)
    subscription = categories['Связь и подписки']
    for offset in (-2, -1, 0):
        day = shift_month(current, offset).replace(day=2)
        if day <= today:
            store.save_operation('expense', 1599 * DEMO_USD_RATE, day, subscription['id'], usd, 'Подписка на облачный сервис',
                                 foreign=1599)


def seed_family(store, today, current, accounts, categories):
    """Семья: Олжас создаёт её и открывает банковский счёт, Кайдар принимает приглашение и открывает свой."""
    bank = next(a for a in store.accounts() if a['id'] == accounts['bank'])
    store.save_account(bank['name'], bank['kind'], bank['opening_minor'], bank['id'], 'KZT', True)
    family = store.create_family('Наша семья')
    store.invite_family_member('kaidar')
    for category, amount in [('Продукты', 220000), ('Транспорт', 90000), ('Развлечения', 70000)]:
        store.save_family_budget(categories[category]['id'], current, amount * 100)
    store.login('kaidar', DEMO_PASSWORD)
    store.answer_family_invite(family, True)
    card = next(a for a in store.accounts() if a['kind'] == 'bank')
    store.save_account('Карта Кайдара', 'bank', 18_000_000, card['id'], 'KZT', True)
    for offset in (-1, 0):
        month = shift_month(current, offset)
        for day, amount, category, memo in FAMILY_EXPENSES:
            if month.replace(day=day) <= today:
                store.save_operation('expense', amount * 100, month.replace(day=day), categories[category]['id'], card['id'], memo)
