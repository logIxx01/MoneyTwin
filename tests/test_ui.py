"""Интерфейс на временной демобазе: все разделы открываются без ошибок, цифры совпадают с хранилищем."""
from datetime import date, timedelta

import psycopg
import pytest

from moneytwin.demo import DEMO_PASSWORD, seed_demo
from moneytwin.finance import money
from moneytwin.storage import Store


@pytest.fixture
def window(qapp, pg, monkeypatch):
    from moneytwin.app import MoneyTwinWindow

    # Без загрузки курсов из интернета: ответ НБ РК приходил бы в случайный момент и менял оценку долларового счёта.
    monkeypatch.setattr('moneytwin.rates.RateLoader.start', lambda self, day=None: None)

    stores = []

    def factory(is_demo):
        store = Store(pg.database(True, reset=not stores))
        seed_demo(store)
        stores.append(store)
        return store

    win = MoneyTwinWindow(qapp, factory, demo=True)
    win.warnings = []
    win.warning = win.warnings.append  # вместо окна с сообщением
    win.resize(1366, 768)
    win.show()
    qapp.processEvents()
    yield win
    win.close()
    for store in stores:
        store.close()


def routes(win, admin):
    return sorted(name[5:] for name in dir(win) if name.startswith('page_') and name.startswith('page_admin_') == admin)


def visit(win, qapp, route):
    win.safe(lambda: win.go(route))
    qapp.processEvents()
    assert win.route == route
    assert win.warnings == [], f'{route}: {win.warnings}'


def test_user_screens(window, qapp):
    from PySide6.QtWidgets import QLabel

    window.authenticate('olzhas', DEMO_PASSWORD)
    pages = routes(window, admin=False)
    assert {'home', 'operations', 'goals', 'payments', 'analytics', 'decisions', 'family', 'profile'} <= set(pages)
    for route in pages:
        visit(window, qapp, route)
    visit(window, qapp, 'home')
    summary = window.store.summary(date.today())
    assert window.findChild(QLabel, 'incomeValue').text() == money(summary['income'], signed=True)
    assert window.findChild(QLabel, 'expenseValue').text() == money(-summary['expense'])


def test_admin_screens(window, qapp):
    """Администратор после входа видит свои финансы, панель открывается кнопкой меню и так же закрывается."""
    from PySide6.QtWidgets import QPushButton

    def press(text):
        next(b for b in window.centralWidget().findChildren(QPushButton) if b.text() == text).click()
        qapp.processEvents()

    window.authenticate('kaidar', DEMO_PASSWORD)
    assert window.route == 'home'
    press('Администрирование')
    assert window.route == 'admin_home'
    press('Мои финансы')
    assert window.route == 'home'
    for route in routes(window, admin=True):
        visit(window, qapp, route)


def test_theme_and_month_switch(window, qapp):
    window.authenticate('olzhas', DEMO_PASSWORD)
    theme = window.theme_name
    window.safe(window.toggle_theme)
    qapp.processEvents()
    assert window.theme_name != theme and window.store.profile()['theme'] == window.theme_name
    month = window.month
    window.month = date(month.year - (month.month == 1), (month.month - 2) % 12 + 1, 1)
    window.safe(window.build_shell)
    qapp.processEvents()
    assert window.warnings == []


def test_theme_button_in_header_and_scroll_is_kept(window, qapp):
    from PySide6.QtWidgets import QFrame, QPushButton

    def pump():
        for _ in range(5):
            qapp.processEvents()

    def bar():
        return window.screen_area.verticalScrollBar()

    assert window.shell.theme_button.parent() is window.shell  # на входе — в углу окна
    window.authenticate('olzhas', DEMO_PASSWORD)
    window.resize(1320, 700)
    window.go('profile')
    pump()
    header = window.shell.findChild(QFrame, 'header')
    assert header.isAncestorOf(window.shell.theme_button)
    place = bar().maximum() // 2
    assert place > 50
    bar().setValue(place)
    window.shell.theme_button.click()
    pump()
    assert bar().value() == place
    window.set_accent('teal')
    pump()
    assert bar().value() == place
    window.go('home')
    pump()
    assert bar().value() == 0  # другой раздел открывается сверху
    window.open_decision('credit')
    pump()
    bar().setValue(bar().maximum())
    window.open_decision('goals')
    pump()
    assert bar().value() == 0  # другая вкладка — тоже
    window.go('profile')
    pump()
    bar().setValue(bar().maximum())
    window.resize(1320, 900)  # страница стала помещаться лучше — прокрутка не дальше конца
    pump()
    window.build_shell()
    pump()
    assert 0 <= bar().value() <= bar().maximum()
    window.go('admin_home')
    assert window.route == 'home' and window.warnings == []
    assert window.shell.findChild(QPushButton, 'themeButton') is window.shell.theme_button


def test_database_error_becomes_message(window, qapp):
    window.authenticate('olzhas', DEMO_PASSWORD)

    def broken():
        raise psycopg.OperationalError('connection lost')

    assert window.safe(broken) is None
    assert len(window.warnings) == 1 and 'PostgreSQL' in str(window.warnings[0])


def test_unreachable_server_fails_fast():
    import time

    started = time.monotonic()
    with pytest.raises(psycopg.OperationalError):
        Store('host=127.0.0.1 port=1 dbname=x user=x password=x connect_timeout=2')
    assert time.monotonic() - started < 10


def canvas_overflow(win):
    """Насколько содержимое экрана шире видимой области (0 — ничего не обрезано справа)."""
    from PySide6.QtWidgets import QScrollArea

    area = next(a for a in win.centralWidget().findChildren(QScrollArea) if a.widget() and a.widget().objectName() == 'canvas')
    return area.widget().minimumSizeHint().width() - area.viewport().width()


def test_small_window_collapses_menu_and_fits(window, qapp):
    from PySide6.QtWidgets import QFrame, QPushButton

    window.authenticate('olzhas', DEMO_PASSWORD)
    window.resize(1080, 690)  # минимальный размер окна
    qapp.processEvents()
    window.relayout()
    qapp.processEvents()
    assert window.compact and window.centralWidget().findChild(QFrame, 'sidebar').width() == 72
    nav = window.centralWidget().findChild(QPushButton, 'nav_operations')
    assert nav.text() == '' and nav.toolTip().startswith('Операции') and nav.accessibleName() == 'Операции'
    overflow = []
    for route in routes(window, admin=False):
        visit(window, qapp, route)
        overflow.append((route, canvas_overflow(window)))
    if qapp.platformName() != 'offscreen':  # без экрана у Qt другие метрики шрифтов, ширина там не показательна
        assert all(width <= 0 for _, width in overflow), overflow
    window.resize(1400, 860)
    qapp.processEvents()
    window.relayout()
    qapp.processEvents()
    assert not window.compact and window.centralWidget().findChild(QFrame, 'sidebar').width() == 232
    assert window.centralWidget().findChild(QPushButton, 'nav_operations').text() == 'Операции'


def test_shortcuts(window, qapp):
    from PySide6.QtGui import QShortcut
    from PySide6.QtWidgets import QLineEdit

    window.authenticate('olzhas', DEMO_PASSWORD)
    keys = {s.key().toString(): s for s in window.findChildren(QShortcut)}
    assert {'Ctrl+1', 'Ctrl+9', 'Ctrl+N', 'Ctrl+F', 'Alt+Left', 'Alt+Right', 'F5'} <= set(keys)
    keys['Ctrl+2'].activated.emit()
    qapp.processEvents()
    assert window.route == 'operations'
    month = window.month
    keys['Alt+Left'].activated.emit()
    qapp.processEvents()
    assert window.month < month
    keys['Alt+Right'].activated.emit()
    qapp.processEvents()
    assert window.month == month
    window.activateWindow()
    keys['Ctrl+F'].activated.emit()
    qapp.processEvents()
    assert window.centralWidget().findChild(QLineEdit, 'operationsSearch') is not None
    keys['Ctrl+1'].activated.emit()
    qapp.processEvents()
    assert window.route == 'home' and window.warnings == []


def test_empty_states_and_toast(window, qapp, pg):
    from PySide6.QtWidgets import QLineEdit, QWidget

    window.authenticate('kaidar', DEMO_PASSWORD)
    window.store.admin_create_user('Новый Пользователь', 'newbie', DEMO_PASSWORD, '', 'user')
    window.authenticate('newbie', DEMO_PASSWORD)
    visit(window, qapp, 'operations')
    shell = window.centralWidget()
    assert shell.findChild(QWidget, 'operationsEmpty').isVisible()
    assert not shell.findChild(QWidget, 'operationsNothing').isVisible()
    shell.findChild(QLineEdit, 'operationsSearch').setText('такого нет')
    qapp.processEvents()
    assert shell.findChild(QWidget, 'operationsNothing').isVisible()
    assert not shell.findChild(QWidget, 'operationsEmpty').isVisible()
    window.notify('Операция сохранена.')
    assert window.toast.isVisible() and window.toast.text() == 'Операция сохранена.'
    # Демопользователь с записями «первых шагов» не видит, а у карточек есть сравнение с прошлым месяцем.
    window.authenticate('olzhas', DEMO_PASSWORD)
    visit(window, qapp, 'home')
    from PySide6.QtWidgets import QLabel

    assert window.centralWidget().findChild(QWidget, 'firstSteps') is None
    detail = window.centralWidget().findChild(QLabel, 'expenseValueDetail').text()
    assert detail.startswith('В ') and '₸' in detail


def test_purchase_decision(window, qapp):
    """«Могу ли я купить?» — цифры из того же прогноза, что в «Платежах», ответ меняется при вводе."""
    from PySide6.QtWidgets import QDateEdit, QLabel, QLineEdit, QPushButton

    window.authenticate('olzhas', DEMO_PASSWORD)
    visit(window, qapp, 'decisions')

    def text(name):
        return window.centralWidget().findChild(QLabel, name).text()

    def enter(name, value):
        window.centralWidget().findChild(QLineEdit, name).setText(value)
        qapp.processEvents()

    low = min(value for _, value in window.payment_forecast(days=60)['points'])
    most = max(low, 0) // 100
    assert text('affordMost') == money(most * 100) and most > 0
    enter('calc_afford_price', str(most))
    assert text('affordAnswer') == 'Можно' and window.centralWidget().findChild(QPushButton, 'affordGoal') is None
    enter('calc_afford_price', str(most + 1))
    assert text('affordAnswer') != 'Можно'
    presets = []
    window.goal_form = lambda goal=None, preset=None: presets.append(preset)
    window.centralWidget().findChild(QPushButton, 'affordGoal').click()
    assert presets[0]['target'] == (most + 1) * 100
    enter('calc_afford_price', 'abc')
    assert window.centralWidget().findChild(QLabel, 'affordAnswer') is None  # вместо ответа — подсказка об ошибке
    enter('calc_afford_price', '1000')
    edit = window.centralWidget().findChild(QDateEdit, 'calc_afford_day')
    edit.setDate(edit.date().addDays(40))
    qapp.processEvents()
    chosen = window.decision_inputs['afford_day']
    visit(window, qapp, 'home')
    visit(window, qapp, 'decisions')
    assert window.centralWidget().findChild(QDateEdit, 'calc_afford_day').date().toPython() == chosen  # ввод сохраняется


def test_goal_decision(window, qapp):
    from PySide6.QtWidgets import QComboBox, QLabel, QLineEdit, QPushButton, QTableWidget

    window.authenticate('olzhas', DEMO_PASSWORD)
    today = date.today()
    ids = [window.store.save_goal(name, 60_000_000, date(today.year + 1, month, 1)) for name, month in (('Отпуск', 3), ('Ремонт', 5))]
    window.safe(lambda: window.open_decision('goals'))
    qapp.processEvents()
    root = window.centralWidget()
    goals = {g['name']: g for g in window.store.goals()}
    root.findChild(QLineEdit, 'calc_goal_budget').setText('20 000')
    for name, weight in (('Отпуск', 1), ('Ремонт', 3)):
        choice = root.findChild(QComboBox, f"calc_weight{goals[name]['id']}")
        choice.setCurrentIndex(choice.findData(weight))
    qapp.processEvents()
    assert root.findChild(QLabel, 'goalsBudget').text() == money(2_000_000)
    table = root.findChild(QTableWidget, 'goalsTable')
    assert table.rowCount() == sum(g['saved_minor'] < g['target_minor'] for g in goals.values()) and table.item(0, 0).text()
    assert root.findChild(QTableWidget, 'goalMethods').rowCount() == 5
    rule = root.findChild(QComboBox, 'calc_goal_rule')
    rule.setCurrentIndex(rule.findData('first'))
    qapp.processEvents()
    assert 'быстрее первая готовая цель' in ' '.join(l.text() for l in root.findChildren(QLabel))
    rule.setCurrentIndex(rule.findData('delay'))
    qapp.processEvents()
    table = root.findChild(QTableWidget, 'goalsTable')
    moves = []
    window.goal_move_form = lambda goal=None, amount=None: moves.append((goal['name'], amount))
    root.findChild(QPushButton, 'goalsMove').click()
    assert moves[0][0] == table.item(0, 0).text() and 0 < moves[0][1] <= 2_000_000
    for item in goals.values():
        window.store.delete_goal(item['id'])
    window.build_shell()
    qapp.processEvents()
    assert window.centralWidget().findChild(QPushButton, 'decisionNewGoal') is not None and window.warnings == []
    assert len(ids) == 2


def test_profile_screen(window, qapp):
    """«Профиль»: инициалы, действия со счётом доступны после выбора строки, все настройки на одном экране."""
    from PySide6.QtWidgets import QLabel, QPushButton, QTableWidget

    window.authenticate('olzhas', DEMO_PASSWORD)
    visit(window, qapp, 'profile')
    root = window.centralWidget()
    words = window.user['name'].split()
    assert root.findChild(QLabel, 'profileAvatar').text() == (words[0][0] + words[1][0]).upper()
    edit, remove = (root.findChild(QPushButton, name) for name in ('editAccount', 'deleteAccount'))
    assert not edit.isEnabled() and not remove.isEnabled()
    view = root.findChild(QTableWidget, 'accountsTable')
    assert view.rowCount() == len(window.store.accounts()) and not view.verticalScrollBar().isVisible()
    opened = []
    window.account_form = lambda account=None: opened.append(account and account['name'])
    view.selectRow(1)
    assert edit.isEnabled() and remove.isEnabled()
    edit.click()
    view.cellDoubleClicked.emit(1, 0)
    root.findChild(QPushButton, 'addAccount').click()
    assert opened[0] == opened[1] == view.item(1, 0).text() and not opened[2]
    for name in ('theme_dark', 'accent_teal', 'phoneEntry', 'saveBackup', 'restoreBackup', 'restartTour', 'resetHints'):
        assert root.findChild(QPushButton, name) is not None, name
    assert window.warnings == []


def test_family_screen(window, qapp):
    """«Семья»: действия стоят в строке человека или лимита, чужому участнику управление недоступно."""
    from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QWidget

    def find(name, kind=QPushButton):
        return window.centralWidget().findChild(kind, name)

    def texts():
        return [item.text() for item in window.centralWidget().findChildren(QLabel)]

    window.authenticate('olzhas', DEMO_PASSWORD)
    visit(window, qapp, 'family')
    store, month = window.store, window.month
    other = next(m for m in store.family()['members'] if not m['owner'])
    me = next(m for m in store.family()['members'] if m['owner'])
    assert find(f"removeMember{other['id']}") and find(f"removeMember{me['id']}") is None and find('inviteFamily')
    assert all(find(name, QFrame) for name in ('familyMembers', 'familyAccounts', 'familyBudgets'))

    budget = store.family_overview(month)['budgets'][0]
    store.save_family_budget(budget['category_id'], month, int(budget['spent']) - 100)
    window.build_shell()
    assert any('Лимит превышен · сверх лимита' in text for text in texts())
    opened = []
    window.family_budget_form = lambda category_id=None, limit=None: opened.append((category_id, limit))
    find(f"editBudget{budget['category_id']}").click()
    find('addFamilyBudget').click()
    assert opened == [(budget['category_id'], int(budget['spent']) - 100), (None, None)]
    find(f"deleteBudget{budget['category_id']}").click()
    assert budget['category_id'] not in [b['category_id'] for b in store.family_overview(month)['budgets']]
    assert find(f"setBudget{budget['category_id']}")  # категория перешла в «Без лимита»

    window.confirm = lambda *a, **k: False
    find(f"removeMember{other['id']}").click()
    assert len(store.family()['members']) == 2
    data = store.family()
    store.family = lambda: dict(data, family=dict(data['family'], owner=False), pending=[{'id': 99, 'name': 'Гость', 'login': 'guest'}])
    window.build_shell()
    assert find(f"removeMember{other['id']}") is None and find('inviteFamily') is None and find('cancelInvite99') is None
    assert 'Приглашён' in texts() and find('leaveFamily').text() == 'Выйти из семьи'
    del store.family
    window.build_shell()
    window.confirm = lambda *a, **k: True
    find(f"removeMember{other['id']}").click()
    assert len(store.family()['members']) == 1
    find('leaveFamily').click()
    assert store.family()['family'] is None and find('createFamily') and find('familyName', QWidget)
    assert window.warnings == []


def test_goal_state():
    from moneytwin.pages import goal_state

    today = date(2026, 12, 19)

    def state(due, saved=0):
        return goal_state({'due_on': due, 'saved_minor': saved, 'target_minor': 100}, today)

    assert state(date(2026, 12, 18)) == ('Срок прошёл', 'danger') and state(date(2026, 12, 18), 100) == ('Достигнута', 'good')
    assert state(today) == ('Срок сегодня', 'danger') and state(date(2026, 12, 20))[0] == 'Ещё 1 день'
    assert state(date(2027, 1, 19))[0] == 'Ещё 31 день' and state(date(2027, 1, 20))[0] == 'Ещё 1 месяц'
    assert state(date(2027, 5, 1))[0] == 'Ещё 5 месяцев' and state(date(2028, 12, 1))[0] == 'Ещё 24 месяца'


def test_goals_screen(window, qapp):
    """«Цели»: состояние и взнос на карточке, достигнутые цели в конце, действия относятся к своей цели."""
    from PySide6.QtWidgets import QFrame, QLabel, QPushButton

    from moneytwin.finance import goal_status
    from moneytwin.widgets import ProgressRing

    window.authenticate('olzhas', DEMO_PASSWORD)
    store, today = window.store, date.today()
    account = next(a for a in store.accounts() if a['kind'] == 'bank' and a['currency'] == 'KZT')
    for name, target, due in (('Прошла', 5_000_00, today - timedelta(days=3)), ('Готова', 10_000_00, today + timedelta(days=1))):
        store.save_goal(name, target, due)
    goals = {g['name']: g for g in store.goals()}
    store.save_goal_move(goals['Готова']['id'], 'to_goal', 10_000_00, today, account['id'], '')
    visit(window, qapp, 'goals')
    root = window.centralWidget()

    def texts(name):
        return [item.text() for item in root.findChild(QFrame, f"goalCard{goals[name]['id']}").findChildren(QLabel)]

    assert 'Срок прошёл' in texts('Прошла') and '—' in texts('Прошла') and 'Достигнута' in texts('Готова')
    laptop = goals['Новый ноутбук']
    installment = -(-goal_status(laptop, today)[1] // 100) * 100
    assert money(installment) in texts('Новый ноутбук')
    assert root.findChild(QLabel, 'goalsMonthly').text() == money(installment)  # просроченная цель во взнос не входит
    assert root.findChild(QLabel, 'goalsReached').text() == '1 из 3'
    rings = root.findChildren(ProgressRing)
    assert len(rings) == 3 and all(ring.width() == ring.height() == 84 for ring in rings)
    assert root.findChild(QFrame, f"goalCard{goals['Готова']['id']}").pos().y() > root.findChild(QFrame, f"goalCard{goals['Прошла']['id']}").pos().y()
    assert not root.findChild(QPushButton, f"goalTake{goals['Прошла']['id']}").isEnabled()
    calls = []
    window.goal_move_form = lambda goal=None, kind='to_goal', record=None, amount=None: calls.append((goal['name'], kind))
    window.goal_form = lambda goal=None, preset=None: calls.append((goal['name'], 'edit'))
    window.build_shell()  # кнопки берут обработчик при построении экрана
    root = window.centralWidget()
    root.findChild(QPushButton, f"goalAdd{laptop['id']}").click()
    root.findChild(QPushButton, f"goalTake{laptop['id']}").click()
    root.findChild(QPushButton, f"goalEdit{laptop['id']}").click()
    assert calls == [('Новый ноутбук', kind) for kind in ('to_goal', 'from_goal', 'edit')]
    window.confirm = lambda *a, **k: True
    root.findChild(QPushButton, f"goalDelete{goals['Прошла']['id']}").click()
    assert 'Прошла' not in [g['name'] for g in store.goals()]
    assert window.centralWidget().findChild(QPushButton, 'goalsCompare') is None  # осталась одна незавершённая цель
    assert window.warnings == []


def test_due_state():
    from moneytwin.pages import due_state

    today = date(2026, 12, 19)
    assert due_state(date(2026, 12, 18), today) == ('Просрочен на 1 день', 'danger')
    assert due_state(today, today) == ('Сегодня', 'danger') and due_state(date(2026, 12, 20), today) == ('Завтра', '')
    assert due_state(date(2026, 12, 21), today)[0] == 'Через 2 дня' and due_state(date(2026, 12, 30), today)[0] == 'Через 11 дней'


def test_payments_screen(window, qapp):
    """«Платежи»: кнопки есть только у ближайшего срока и относятся к своему платежу, остальные сроки раскрываются."""
    from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QWidget

    window.authenticate('olzhas', DEMO_PASSWORD)
    store, today = window.store, date.today()
    account = next(a for a in store.accounts() if a['kind'] == 'bank' and a['currency'] == 'KZT')
    category = store.categories('expense')[0]
    store.save_recurring('Занятия', 'expense', 1_000_00, category['id'], account['id'], 'week', today - timedelta(days=3), None)
    visit(window, qapp, 'payments')
    root = window.centralWidget()
    items = {i['name']: i for i in store.recurring()}
    events = window.payment_forecast()['events']
    lesson, salary = items['Занятия'], items['Зарплата']
    calendar = root.findChild(QFrame, 'paymentCalendar')
    texts = [item.text() for item in calendar.findChildren(QLabel)]
    assert 'Просрочено: 1' in texts and any(text.startswith('Просрочен на 3 дня') for text in texts)
    assert texts.count('Занятия') == sum(e['item']['id'] == lesson['id'] for e in events) > 1
    assert len(calendar.findChildren(QPushButton, f"payRecurring{lesson['id']}")) == 1
    assert root.findChild(QPushButton, f"payRecurring{salary['id']}").text() == 'Получено'
    rest, more = root.findChild(QWidget, 'paymentsRest'), root.findChild(QPushButton, 'paymentsMore')
    assert rest.isHidden() and more.text() == f'Показать ещё {len(events) - 8}'
    more.click()
    assert rest.isVisible() and more.text() == 'Свернуть'
    more.click()
    assert rest.isHidden()
    rows = [item.text() for item in root.findChild(QFrame, 'recurringList').findChildren(QLabel)]
    assert set(items) <= set(rows) and any(text.startswith('≈') for text in rows)

    calls = []
    original = window.pay_form, window.recurring_form
    window.pay_form = lambda item: calls.append(('pay', item['name']))
    window.recurring_form = lambda item=None: calls.append(('edit', item['name']))
    window.build_shell()
    root = window.centralWidget()
    root.findChild(QPushButton, f"payRecurring{salary['id']}").click()
    root.findChild(QPushButton, f"editRecurring{lesson['id']}").click()
    assert calls == [('pay', 'Зарплата'), ('edit', 'Занятия')]
    window.pay_form, window.recurring_form = original
    window.confirm = lambda *a, **k: True
    root.findChild(QPushButton, f"skipPayment{lesson['id']}").click()
    after = next(i for i in store.recurring() if i['id'] == lesson['id'])
    assert after['next_on'] == lesson['next_on'] + timedelta(days=7)
    window.centralWidget().findChild(QPushButton, f"deleteRecurring{lesson['id']}").click()
    assert 'Занятия' not in [i['name'] for i in store.recurring()]
    for item in store.recurring():
        store.delete_recurring(item['id'])
    window.build_shell()
    root = window.centralWidget()
    assert root.findChild(QPushButton, 'emptyRecurring') is not None and root.findChild(QFrame, 'paymentCalendar') is None
    assert window.warnings == []


def test_credit_matrix(window, qapp):
    """«Кредит или накопить»: матрица совпадает с расчётом, важность и запас сразу меняют вывод."""
    from decimal import Decimal

    from PySide6.QtWidgets import QComboBox, QLabel, QPushButton, QTableWidget

    from moneytwin.finance import purchase_choice, purchase_money, purchase_options

    window.authenticate('olzhas', DEMO_PASSWORD)
    window.safe(lambda: window.open_decision('credit'))
    qapp.processEvents()

    def text():
        return window.centralWidget().findChild(QLabel, 'choiceConclusion').text()

    def verdicts():
        view = window.centralWidget().findChild(QTableWidget, 'choiceMatrix')
        return [view.item(row, view.columnCount() - 1).text() for row in range(view.rowCount())]

    def choose(name, value):
        box = window.centralWidget().findChild(QComboBox, f'calc_choice_{name}')
        box.setCurrentIndex(box.findData(value))
        qapp.processEvents()

    terms = (60_000_000, Decimal(25), 12, Decimal(14), Decimal(8))
    history = window.store.monthly_totals(date.today().replace(day=1), 3)
    now = purchase_money(window.store.summary(date.today().replace(day=1))['free'], history, window.store.recurring(), date.today())
    result = purchase_choice(*terms, {'cost': 2, 'wait': 2, 'cushion': 2, 'gap': 2}, 0, now)
    leader = next(o for o in result['options'] if o['key'] == result['leader'])
    assert leader['title'] in text() and f"{leader['score']} из 100" in text()
    assert verdicts()[[o['key'] for o in result['options']].index(result['leader'])] == 'Лучший'
    assert window.centralWidget().findChild(QLabel, 'choiceSwitch0') is not None
    steady = result['stability']
    assert f"{steady['kept']} из {steady['total']}" in window.centralWidget().findChild(QLabel, 'choiceStability').text()
    view = window.centralWidget().findChild(QTableWidget, 'choiceMatrix')
    assert view.horizontalHeaderItem(4).text() == 'Минус' and view.item(0, 4).text().startswith(f"{result['options'][0]['values']['gap']} дн.")
    choose('cost', 0)
    choose('cushion', 0)
    choose('gap', 0)
    assert 'Кредит сейчас' in text() and '100 из 100' in text()
    choose('wait', 0)
    assert window.centralWidget().findChild(QTableWidget, 'choiceMatrix') is None  # ни один критерий не важен — подсказка
    choose('cost', 2)
    choose('reserve', 6)
    assert text().startswith('Ни один вариант') and set(verdicts()) == {'Запас мал'}
    presets = []
    window.goal_form = lambda goal=None, preset=None: presets.append(preset)
    window.centralWidget().findChild(QPushButton, 'creditGoalPart').click()
    part = next(o for o in purchase_options(*terms) if o['key'] == 'part')
    assert presets[0]['target'] == part['price'] - part['loan']
    assert window.warnings == []


def test_why_button_opens_steps_in_every_calculator(window, qapp):
    from PySide6.QtWidgets import QFrame, QLabel, QPushButton

    def why():
        root = window.centralWidget()
        return root.findChild(QPushButton, 'whyButton'), root.findChild(QFrame, 'whyCard')

    window.authenticate('olzhas', DEMO_PASSWORD)
    for tab in ('afford', 'goals', 'credit', 'deposit', 'drop'):
        window.safe(lambda: window.open_decision(tab))
        qapp.processEvents()
        toggle, panel = why()
        assert not panel.isVisibleTo(window.centralWidget()), tab  # скрыт, пока не нажали
        toggle.click()
        assert panel.isVisibleTo(window.centralWidget()) and toggle.text() == 'Скрыть расчёт'
        steps = [l.text() for l in panel.findChildren(QLabel) if l.objectName().startswith('whyStep')]
        assert len(steps) >= 2 and all(any(c.isdigit() for c in s) for s in steps), (tab, steps)
    window.toggle_theme()
    qapp.processEvents()
    assert why()[1].isVisibleTo(window.centralWidget())  # тема перестроила тот же экран — расчёт остаётся открытым
    window.go('home')
    window.open_decision('drop')
    qapp.processEvents()
    assert not why()[1].isVisibleTo(window.centralWidget()) and window.warnings == []


def test_deposit_matrix_screen(window, qapp):
    from PySide6.QtWidgets import QLabel, QLineEdit, QTableWidget

    window.authenticate('olzhas', DEMO_PASSWORD)
    window.open_decision('deposit')
    root = window.centralWidget()
    matrix = root.findChild(QTableWidget, 'depositMatrix')
    assert [matrix.item(i, 5).text() for i in range(3)] == ['Лучший', 'Отсеян', 'Уступает']
    root.findChild(QLineEdit, 'calc_need').setText('6')
    qapp.processEvents()
    matrix = root.findChild(QTableWidget, 'depositMatrix')
    assert [matrix.item(i, 5).text() for i in range(3)] == ['Деньги заперты', 'Деньги заперты', 'Лучший']
    assert 'Банк 3' in root.findChild(QLabel, 'depositChoice').text()
    assert 'Подходит только «Банк 3»' in root.findChild(QLabel, 'depositConclusion').text()
    root.findChild(QLineEdit, 'calc_term3').setText('0')
    qapp.processEvents()
    assert root.findChild(QTableWidget, 'depositMatrix') is None and window.warnings == []  # ошибка — текстом вместо расчёта


def test_accuracy_tab_and_margin_card(window, qapp):
    from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QTableWidget

    from moneytwin.demo import shift_month

    window.authenticate('olzhas', DEMO_PASSWORD)
    window.open_analytics('accuracy')
    root = window.centralWidget()
    assert root.findChild(QPushButton, 'accuracyImport') is not None  # в демо три завершённых месяца
    month, account = shift_month(date.today().replace(day=1), -4), window.store.accounts()[0]['id']
    category = next(c['id'] for c in window.store.categories() if c['kind'] == 'expense')
    window.store.save_operation('expense', 30_000_000, month, category, account, 'Проверка точности')
    window.build_shell()
    qapp.processEvents()
    root = window.centralWidget()
    table = root.findChild(QTableWidget, 'accuracyTable')
    assert table.rowCount() == 2 and table.item(1, 0).text() == 'Средняя ошибка'
    assert 'предварительный' in root.findChild(QLabel, 'accuracyConclusion').text()
    operation = next(o for o in window.store.operations(month) if o['memo'] == 'Проверка точности')
    window.store.delete_operation(operation['id'])
    window.go('payments')
    root = window.centralWidget()
    assert root.findChild(QFrame, 'marginCard') is not None
    assert root.findChild(QLabel, 'marginShock').text().startswith('До ') and window.warnings == []


def test_month_review_tab(window, qapp):
    from PySide6.QtWidgets import QLabel, QPushButton, QTableWidget

    from moneytwin.demo import shift_month
    from moneytwin.finance import money

    def find(kind, name):
        return window.centralWidget().findChild(kind, name)

    window.authenticate('olzhas', DEMO_PASSWORD)
    window.open_analytics('review')
    qapp.processEvents()
    today = date.today().replace(day=1)
    assert find(QLabel, 'reviewConclusion') is not None
    find(QPushButton, 'reviewPrevious').click()
    qapp.processEvents()
    previous = shift_month(today, -1)
    assert window.month == previous and find(QPushButton, 'reviewPrevious') is None
    totals = window.store.monthly_totals(today, 1)[0]
    assert find(QLabel, 'reviewLeft').text() == money(totals['income'] - totals['expense'])
    category = next(c['id'] for c in window.store.categories('expense'))
    window.store.save_budget(category, previous, 100)
    window.store.save_operation('expense', 50_000_000, previous, category, window.store.accounts()[0]['id'], 'Проверка итогов')
    window.build_shell()
    qapp.processEvents()
    assert find(QTableWidget, 'reviewLimits').item(0, 4).text() == 'Лимит превышен'
    assert find(QTableWidget, 'reviewChanges').item(0, 4).text() == 'Выше обычного'
    find(QPushButton, 'reviewAction_over').click()
    qapp.processEvents()
    assert window.analytics_tab == 'budget' and window.month == today  # лимит меняют на текущий месяц
    window.month = date(2020, 1, 1)
    window.open_analytics('review')
    qapp.processEvents()
    assert find(QPushButton, 'reviewImport') is not None and window.warnings == []


def test_report_goes_to_account_mail(window, qapp, monkeypatch):
    """В облаке отчёт уходит на почту аккаунта: адрес и пароль почты пользователь не вводит."""
    from moneytwin.finance import UserError

    window.authenticate('olzhas', DEMO_PASSWORD)
    sent, asked = [], []

    def send_report(path, title):
        sent.append((path.name, path.read_bytes()[:2], title))
        return 'olzhas@example.test'

    monkeypatch.setattr(type(window), 'in_cloud', True)
    monkeypatch.setattr(window.store, 'send_report', send_report, raising=False)
    monkeypatch.setattr(window, 'verify_email', lambda: asked.append('verify'))
    monkeypatch.setattr(window, 'confirm', lambda title, text, *a, **k: asked.append(text) or True)
    operations = window.store.operations()
    window.user.update(email='', email_verified=False)
    with pytest.raises(UserError, match='Профиле'):
        window.email_report(operations)
    window.user['email'] = 'olzhas@example.test'
    window.email_report(operations)
    assert asked == ['verify'] and sent == []  # неподтверждённая почта: сначала код из письма
    window.user['email_verified'] = True
    window.email_report(operations)
    assert 'olzhas@example.test' in asked[-1] and sent == [(f'MoneyTwin-{date.today():%Y-%m-%d}.xlsx', b'PK', 'Операции MoneyTwin')]
    with pytest.raises(UserError, match='нет операций'):
        window.email_report([])


def test_cloud_report_request(tmp_path):
    from moneytwin.cloud import MAX_REPORT, CloudStore
    from moneytwin.finance import UserError

    store, calls = CloudStore.__new__(CloudStore), []
    store._call = lambda action, _timeout=15, **args: calls.append((action, args)) or {'email': 'a@b.test'}
    file = tmp_path / 'MoneyTwin-2026-11.pdf'
    file.write_bytes(b'%PDF-1.4 demo')
    assert store.send_report(file, 'Отчёт') == 'a@b.test'
    assert calls[0][0] == 'send_report' and calls[0][1]['name'] == file.name and calls[0][1]['content'].startswith('JVBERi')
    assert not any('mail' in key or key == 'to' for key in calls[0][1])  # адрес выбирает сервер
    file.write_bytes(b'x' * (MAX_REPORT + 1))
    with pytest.raises(UserError, match='слишком большой'):
        store.send_report(file, 'Отчёт')


def test_android_link_card(window, qapp, monkeypatch):
    """Облачный «Профиль»: подключение телефона с уведомлениями Kaspi по коду и отключение."""
    from PySide6.QtWidgets import QLabel, QPushButton

    from moneytwin.inbox import AndroidLinkDialog

    window.authenticate('olzhas', DEMO_PASSWORD)
    visit(window, qapp, 'profile')
    assert window.centralWidget().findChild(QPushButton, 'linkAndroid') is None  # личная база: только Wi-Fi
    state, stopped = {'linked': False, 'device': None, 'linked_at': None, 'last_at': None}, []
    monkeypatch.setattr(type(window), 'in_cloud', True)
    monkeypatch.setattr(window.store, 'phone_app', lambda: state)
    monkeypatch.setattr(window.store, 'unlink_phone', lambda: stopped.append(1), raising=False)
    monkeypatch.setattr(window, 'confirm', lambda *a, **k: True)
    monkeypatch.setattr(window, 'build_shell', lambda: None)
    box = window.phone_card()
    assert box.findChild(QPushButton, 'linkAndroid') and not box.findChild(QPushButton, 'unlinkAndroid')
    state.update(linked=True, device='Pixel', last_at='2026-12-20T10:00:00Z')
    box = window.phone_card()
    texts = ' '.join(x.text() for x in box.findChildren(QLabel))
    assert 'Pixel' in texts and '20.12.2026' in texts and 'Kaspi подключён' in texts
    box.findChild(QPushButton, 'unlinkAndroid').click()
    assert stopped == [1]
    assert AndroidLinkDialog(window, 'ABCDEFGHJK').findChild(QLabel, 'androidCode').text() == 'ABCDE FGHJK'


def test_inbox_shows_kaspi_drafts(window, qapp):
    from moneytwin.inbox import InboxDialog
    from moneytwin.quick_entry import CATEGORY

    window.authenticate('olzhas', DEMO_PASSWORD)
    entries = [dict(id=900 + i, kind=kind, amount_minor=150000, happened_on=date.today(), memo=memo, source=source)
               for i, (kind, memo, source) in enumerate([('expense', 'Magnum', 'kaspi'), ('expense', 'Перевод: Асель А.', 'kaspi'),
                                                         ('income', 'Пополнение: Иван И.', 'kaspi'), ('expense', 'кофе', 'telegram')])]
    accounts = window.tenge_accounts()
    dialog = InboxDialog(window, window.store.categories(), accounts, None, entries, {})
    assert [dialog.table.verticalHeaderItem(i).text() for i in range(4)] == ['Kaspi', 'Kaspi', 'Kaspi', 'TG']
    assert [dialog.table.item(i, CATEGORY).text() for i in range(3)] == ['Продукты', 'Переводы людям', 'Переводы от людей']


def test_import_cash_as_flow(window, qapp):
    """Окно импорта: галочка «снятие наличных — сразу расход» меняет строки банкомата, загрузка без счёта «Наличные»."""
    from types import SimpleNamespace
    from moneytwin.importer import StatementDialog
    from moneytwin.statement import StatementRow
    window.authenticate('kaidar', DEMO_PASSWORD)
    day = date.today() - timedelta(days=1)
    rows = [StatementRow(day, 2_000_000, False, 'Снятие', 'Банкомат Kaspi'),
            StatementRow(day, 500_000, True, 'Пополнение', 'Через банкомат Kaspi'),
            StatementRow(day, 120_000, False, 'Покупка', 'Coffee Boom')]
    statement = SimpleNamespace(title='Kaspi Gold *0000', card='*0000', start=day, end=day, opening=5_000_000,
                                closing=3_380_000, rows=rows)
    dialog = StatementDialog(window, statement)
    assert not dialog.cash_flow.isChecked()  # у демо есть счёт «Наличные» — по умолчанию переводы
    assert [item['action'] for item in dialog.plan] == ['to_cash', 'from_cash', 'expense']
    dialog.cash_flow.setChecked(True)
    qapp.processEvents()
    assert [item['action'] for item in dialog.plan] == ['expense', 'income', 'expense']
    assert set(dialog.combos) == {0, 1, 2} and not dialog.cash.isEnabled()
    payload, _, fresh = dialog.payload()
    assert [r['kind'] for r in payload] == ['expense', 'income', 'expense']
    assert set(fresh) == {'new:card'}  # счёт «Наличные» не нужен
    names = {c['id']: c['name'] for c in window.store.categories()}
    assert names[payload[0]['category_id']] == 'Снятие наличных'
    dialog.cash_flow.setChecked(False)
    qapp.processEvents()
    assert [item['action'] for item in dialog.plan] == ['to_cash', 'from_cash', 'expense'] and set(dialog.combos) == {2}
    dialog.reject()
