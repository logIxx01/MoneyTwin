"""Знакомство для нового пользователя: первый и повторный запуск, пропуск, завершение, демо, чек-лист и подсказки.

Окно открывает личную базу (не демо) во временном PostgreSQL; демо — отдельная база. Настройки знакомства
пишутся во временный INI-файл (MONEYTWIN_SETTINGS из conftest), реестр пользователя не затрагивается."""
import itertools

import pytest

from moneytwin.demo import DEMO_PASSWORD, seed_demo
from moneytwin.storage import Store

_logins = itertools.count(1)
PASSWORD = 'Secret-pass-42'


@pytest.fixture
def app_window(qapp, pg):
    from moneytwin.app import MoneyTwinWindow

    stores = []

    def factory(is_demo):
        store = Store(pg.database(is_demo, reset=is_demo))
        if is_demo:
            seed_demo(store)
        stores.append(store)
        return store

    win = MoneyTwinWindow(qapp, factory, demo=False, demo_available=True)
    win.warnings = []
    win.warning = win.warnings.append
    win.resize(1366, 768)
    win.show()
    qapp.processEvents()
    yield win
    win.close()
    for store in stores:
        store.close()


@pytest.fixture
def newcomer(app_window):
    """Новый пользователь личной базы: два пустых счёта, ни записей, ни целей."""
    login = f'newbie{next(_logins)}'
    store = app_window.store
    if not store.configured():
        store.bootstrap_admin('Первый Владелец', 'owner', PASSWORD, '')
    store.register('Алия Новикова', login, PASSWORD, '')
    store.logout()
    return login


def widget(win, kind, name):
    found = win.centralWidget().findChild(kind, name)
    assert found is not None, name
    return found


def click(win, qapp, name):
    from PySide6.QtWidgets import QPushButton

    widget(win, QPushButton, name).click()
    qapp.processEvents()


def step(win):
    from PySide6.QtWidgets import QFrame

    card = win.centralWidget().findChild(QFrame, 'onboardingCard')
    return None if card is None else card.property('step')


def tour(win, qapp, *presses):
    """Подсказка тура: нажимает кнопки по очереди и возвращает заголовок текущего шага (None — тур закрыт)."""
    from PySide6.QtWidgets import QLabel, QPushButton

    for name in presses:
        win.spotlight.bubble.findChild(QPushButton, name).click()
        qapp.processEvents()
    return win.spotlight.bubble.findChild(QLabel, 'tourTitle').text() if win.spotlight.active else None


def to_tour(win, qapp):
    """Приветствие → шаг счёта пропущен → тур."""
    click(win, qapp, 'onboardStart')
    click(win, qapp, 'onboardLater')
    assert step(win) is None and win.spotlight.active and win.spotlight.isVisible()


def type_into(win, name, text):
    from PySide6.QtWidgets import QLineEdit

    widget(win, QLineEdit, name).setText(text)


def personal_counts(pg, login):
    """Записи пользователя в личной базе — отдельным подключением, мимо окна."""
    with _closing(Store(pg.database(False))) as store:
        user = store.one('SELECT id FROM mt_users WHERE login=%s', (login,))
        return {table: store.one(f'SELECT COUNT(*) AS n FROM {table} WHERE user_id=%s', (user['id'],))['n']
                for table in ('mt_operations', 'mt_goals', 'mt_recurring')} | {
            'opening': store.one('SELECT COALESCE(SUM(opening_minor),0) AS n FROM mt_accounts WHERE user_id=%s', (user['id'],))['n']}


class _closing:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return self.store

    def __exit__(self, *exc):
        self.store.close()


def test_first_launch_full_tour(app_window, qapp, pg, newcomer):
    from PySide6.QtWidgets import QLabel, QWidget

    win = app_window
    win.authenticate(newcomer, PASSWORD)
    qapp.processEvents()
    assert step(win) == 0 and not win.shell_ready
    assert 'Алия' in widget(win, QLabel, 'onboardingTitle').text()
    click(win, qapp, 'onboardStart')
    assert step(win) == 1
    type_into(win, 'onboardOpening', 'абв')
    click(win, qapp, 'onboardNext')
    assert step(win) == 1 and widget(win, QLabel, 'onboardingError').text()  # неверная сумма — остаёмся на шаге
    type_into(win, 'onboardAccountName', 'Kaspi Gold')
    type_into(win, 'onboardOpening', '150 000')
    type_into(win, 'onboardCash', '20000')
    click(win, qapp, 'onboardNext')
    assert step(win) is None and win.shell_ready and win.route == 'home' and win.warnings == []
    accounts = {a['name']: a for a in win.store.accounts()}
    assert accounts['Kaspi Gold']['opening_minor'] == 15_000_000 and accounts['Наличные']['opening_minor'] == 2_000_000
    # Тур: подсказка на каждом шаге внутри окна и не закрывает выделенное место.
    spot, titles = win.spotlight, []
    while spot.active:
        titles.append(tour(win, qapp))
        assert spot.hole is not None and spot.rect().contains(spot.bubble.geometry()), titles[-1]
        assert not spot.hole.toRect().intersects(spot.bubble.geometry()), titles[-1]
        assert len(titles) <= 10
        tour(win, qapp, 'tourNext')
    assert len(titles) == 10 and titles[0] == 'Общий баланс' and titles[-1] == 'Профиль и помощь'
    assert not spot.isVisible() and win.onboarding_state() == 'done' and win.toast.text().startswith('Готово')
    assert widget(win, QLabel, 'checklistCount').text() == '2 из 5'
    for name in ('checkAccountsDone', 'checkTourDone', 'checkOperation', 'checkGoal', 'checkRecurring'):
        widget(win, QWidget, name)


def test_tour_actions_and_clicks(app_window, qapp, newcomer):
    """Кнопка действия открывает обычное окно программы, щелчок по светлому месту работает, по затемнённому — нет."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QWidget

    win = app_window
    win.authenticate(newcomer, PASSWORD)
    calls = []
    win.operation_form = lambda: calls.append(('operation', win.spotlight.isVisible()))
    to_tour(win, qapp)
    spot = win.spotlight
    QTest.mouseClick(spot, Qt.MouseButton.LeftButton, pos=QPoint(5, spot.height() - 5))
    assert tour(win, qapp) == 'Общий баланс' and not win.balance_free
    QTest.mouseClick(spot, Qt.MouseButton.LeftButton, pos=spot.hole.center().toPoint())  # карточка переворачивается
    assert tour(win, qapp) == 'Общий баланс' and win.balance_free
    assert tour(win, qapp, 'tourNext', 'tourNext') == 'Запишите операцию'
    assert tour(win, qapp, 'tourAction') == 'Куда уходят деньги' and calls == [('operation', False)] and spot.isVisible()
    assert tour(win, qapp, 'tourBack') == 'Запишите операцию'
    # Клавиатура и устойчивость: горячие клавиши экрана не срабатывают, перестройка и новый размер тур не сбивают.
    QTest.keyClick(spot, Qt.Key.Key_Right)
    QTest.keyClick(win, Qt.Key.Key_3, Qt.KeyboardModifier.ControlModifier)
    assert win.route == 'home' and tour(win, qapp) == 'Куда уходят деньги'
    win.resize(1080, 690)
    qapp.processEvents()
    win.relayout()
    qapp.processEvents()
    spot.follow()
    card = win.centralWidget().findChild(QWidget, 'flowCard')
    assert spot.size() == win.size() and spot.hole.contains(card.mapTo(win, QPoint(20, 20)))
    QTest.keyClick(spot, Qt.Key.Key_Escape)
    assert not spot.active and win.onboarding_state() == 'skipped'
    win.open_guidance()
    assert step(win) == 0
    to_tour(win, qapp)
    win.logout()  # выход во время тура убирает затемнение
    spot.follow()
    assert not spot.active and not spot.isVisible() and win.warnings == []


def test_home_cards_share_lines(app_window, qapp, newcomer):
    """Названия, суммы и графики соседних карточек главной стоят на одной высоте."""
    from datetime import date

    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QLabel

    win = app_window
    win.store.login(newcomer, PASSWORD)
    win.store.save_goal('Отпуск', 200_000_000, date(date.today().year + 1, 6, 1))
    win.store.logout()
    win.authenticate(newcomer, PASSWORD)
    qapp.processEvents()

    def line(found):
        return found.mapTo(win, QPoint(0, 0)).y() + found.height() / 2

    names = ('balanceValue', 'incomeValue', 'expenseValue', 'homeGoalName')
    assert len({line(widget(win, QLabel, name)) for name in names}) == 1
    texts = {}
    for found in win.centralWidget().findChildren(QLabel):
        texts.setdefault(found.text(), found)  # «Доходы» и «Расходы» есть и в легенде графика — берём карточки
    assert len({line(texts[t]) for t in ('Общий баланс', 'Доходы', 'Расходы', 'Ближайшая цель')}) == 1
    assert abs(line(texts['Доходы и расходы по неделям']) - line(texts['Категории расходов'])) <= 1


def test_repeat_launch_does_not_show_welcome(app_window, qapp, newcomer):
    win = app_window
    win.authenticate(newcomer, PASSWORD)
    to_tour(win, qapp)
    while win.spotlight.active:
        tour(win, qapp, 'tourNext')
    assert win.onboarding_state() == 'done'
    win.logout()
    win.authenticate(newcomer, PASSWORD)
    qapp.processEvents()
    assert step(win) is None and win.shell_ready and win.route == 'home' and not win.spotlight.active
    win.go('goals')
    win.open_guidance()  # повтор из меню: сразу тур, без настройки счёта
    qapp.processEvents()
    assert win.route == 'home' and tour(win, qapp) == 'Общий баланс'
    tour(win, qapp, 'tourSkip')
    assert win.onboarding_state() == 'done'


def test_existing_user_is_not_onboarded(app_window, qapp, newcomer):
    win = app_window
    win.store.login(newcomer, PASSWORD)
    bank = win.store.accounts()[0]
    win.store.save_account(bank['name'], bank['kind'], 100_000, bank['id'])
    win.store.logout()
    win.authenticate(newcomer, PASSWORD)
    qapp.processEvents()
    assert step(win) is None and win.shell_ready
    assert win.onboarding_state() == 'existing'


def test_skip_and_return_later(app_window, qapp, pg, newcomer):
    from PySide6.QtWidgets import QLabel, QWidget

    win = app_window
    win.authenticate(newcomer, PASSWORD)
    click(win, qapp, 'onboardSkip')
    assert step(win) is None and win.shell_ready and win.onboarding_state() == 'skipped'
    assert personal_counts(pg, newcomer) == {'mt_operations': 0, 'mt_goals': 0, 'mt_recurring': 0, 'opening': 0}
    assert widget(win, QLabel, 'checklistCount').text() == '0 из 5'
    # Повторный вход: знакомство не навязывается, но доступно из чек-листа, «Профиля» и меню.
    win.logout()
    win.authenticate(newcomer, PASSWORD)
    qapp.processEvents()
    assert step(win) is None
    click(win, qapp, 'checkTour')
    assert step(win) == 0
    click(win, qapp, 'onboardStart')
    click(win, qapp, 'onboardSkip')  # пропуск посреди шагов
    assert step(win) is None and win.onboarding_state() == 'skipped'
    win.go('profile')
    qapp.processEvents()
    click(win, qapp, 'restartTour')
    assert step(win) == 0
    to_tour(win, qapp)
    tour(win, qapp, 'tourSkip')  # тур закрыт на середине
    assert win.onboarding_state() == 'skipped' and not win.spotlight.active
    win.open_guidance()
    to_tour(win, qapp)
    while win.spotlight.active:
        tour(win, qapp, 'tourNext')
    assert win.onboarding_state() == 'done'
    assert widget(win, QWidget, 'checkTourDone')


def test_checklist_hide_and_restore(app_window, qapp, newcomer):
    from PySide6.QtWidgets import QWidget

    win = app_window
    win.authenticate(newcomer, PASSWORD)
    click(win, qapp, 'onboardSkip')
    click(win, qapp, 'checklistHide')
    assert win.centralWidget().findChild(QWidget, 'firstSteps') is None
    win.go('profile')
    qapp.processEvents()
    click(win, qapp, 'resetHints')
    win.go('home')
    qapp.processEvents()
    assert win.centralWidget().findChild(QWidget, 'firstSteps') is not None


def test_demo_from_welcome_keeps_personal_data(app_window, qapp, pg, newcomer):
    win = app_window
    win.authenticate(newcomer, PASSWORD)
    click(win, qapp, 'onboardDemo')
    assert win.demo and win.user['login'] == 'olzhas' and win.shell_ready and win.warnings == []
    assert step(win) is None and win.spotlight.active  # в демо настройки счёта нет, сразу тур
    tour(win, qapp, 'tourSkip')
    assert win.onboarding_state() == '' and 'демо' in win.toast.text()
    assert personal_counts(pg, newcomer) == {'mt_operations': 0, 'mt_goals': 0, 'mt_recurring': 0, 'opening': 0}
    # Вернулись в личную базу — знакомство снова предлагается: его не проходили.
    win.logout()
    win.switch_store(False)
    win.authenticate(newcomer, PASSWORD)
    qapp.processEvents()
    assert step(win) == 0


def test_hints_dismiss_and_return(app_window, qapp):
    from PySide6.QtWidgets import QFrame

    win = app_window
    win.switch_store(True)
    win.authenticate('olzhas', DEMO_PASSWORD)
    win.settings.remove(win.onboarding_key('hints'))
    for route, key in (('payments', 'payments'), ('goals', 'goals'), ('decisions', 'decisions'), ('family', 'family')):
        win.go(route)
        qapp.processEvents()
        assert win.centralWidget().findChild(QFrame, f'hint_{key}') is not None, route
    win.analytics_tab = 'pivot'
    win.go('analytics')
    qapp.processEvents()
    assert win.centralWidget().findChild(QFrame, 'hint_pivot') is not None
    win.go('payments')
    qapp.processEvents()
    click(win, qapp, 'hintClose_payments')
    win.go('payments')
    qapp.processEvents()
    assert win.centralWidget().findChild(QFrame, 'hint_payments') is None
    win.go('profile')
    qapp.processEvents()
    click(win, qapp, 'resetHints')
    win.go('payments')
    qapp.processEvents()
    assert win.centralWidget().findChild(QFrame, 'hint_payments') is not None
    assert win.warnings == []


def test_settings_stay_out_of_registry(app_window):
    assert app_window.settings.fileName().endswith('settings.ini')


def test_cloud_welcome_survives_home_reload(app_window, qapp, newcomer):
    """Облако: проверка «новый ли пользователь» идёт в фоне, а за это время главная успевает загрузиться
    и заменить словарь профиля. Приветствие всё равно должно открыться (раньше молча не открывалось)."""
    win = app_window
    user = win.store.login(newcomer, PASSWORD)
    win.user = user
    win.store.cloud = True  # облачная ветка maybe_onboard; сам запрос подменён ниже
    pending = []
    win.cloud_request = lambda work, done, quiet=False: pending.append((work, done))
    shown = []
    win.show_onboarding = lambda step=0: shown.append(step)
    try:
        assert win.maybe_onboard() is False and len(pending) == 1
        work, done = pending[0]
        win.user = dict(user)  # главная загрузилась раньше ответа и положила новый словарь профиля
        done((win.store.accounts(), win.store.goals()), None)
        assert shown == [0]
        # Ответ после выхода из аккаунта ничего не показывает.
        win.user = None
        done((win.store.accounts(), win.store.goals()), None)
        assert shown == [0]
    finally:
        win.store.cloud = False
