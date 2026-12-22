"""«Запомнить меня»: ключ сеанса шифруется Windows, следующий запуск входит сам, «Выйти» и истёкший сеанс его забывают.
Облако подменено простым объектом: настоящих запросов нет."""
import sys
import time

import pytest

from moneytwin import remember
from moneytwin.cloud import CloudSessionExpired

pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='шифрование DPAPI есть только в Windows')

PROFILE = {'id': 7, 'name': 'Проверка', 'login': 'mtcheck', 'email': '', 'role': 'user', 'theme': 'light',
           'email_verified': False, 'ai_enabled': False}


class FakeCloud:
    cloud = True
    host, path = 'cloud.invalid', '/functions/v1/moneytwin'

    def __init__(self, valid=True):
        self._token = self.user_id = None
        self.valid = valid
        self.calls = []

    def configured(self):
        return True

    def rates(self):
        return None, {}

    def login(self, identity, password, remember=False):
        self.calls.append(('login', identity, remember))
        self._token, self.user_id = 'a' * 64, PROFILE['id']
        return dict(PROFILE)

    def resume(self, token):
        self.calls.append(('resume', token))
        if not self.valid:
            raise CloudSessionExpired('Сеанс завершён. Войдите снова.')
        self._token, self.user_id = token, PROFILE['id']
        return dict(PROFILE)

    def clear_session(self):
        self._token = self.user_id = None

    def logout(self):
        if self._token:
            self.calls.append(('server_logout',))
        self.clear_session()

    def close(self):
        self.logout()


@pytest.fixture
def make_window(qapp, monkeypatch):
    from moneytwin.app import MoneyTwinWindow
    monkeypatch.setattr('moneytwin.rates.RateLoader.start', lambda self, day=None: None)
    started = []
    # Сам вход в облако (загрузка главной) здесь не проверяется — только то, что он начат с нужным профилем.
    monkeypatch.setattr(MoneyTwinWindow, 'start_session', lambda self, user: (started.append(user), setattr(self, 'user', user)))
    windows = []

    def make(store):
        win = MoneyTwinWindow(qapp, lambda demo: store, demo=False)
        win.warning = lambda *a, **k: None
        windows.append(win)
        wait(qapp, win)
        return win

    yield make, started
    for win in windows:
        win.close()
    remember.forget(windows[0].settings, FakeCloud()) if windows else None


def wait(qapp, win, seconds=3):
    end = time.time() + seconds
    while win._jobs and time.time() < end:
        qapp.processEvents()
        time.sleep(0.01)
    qapp.processEvents()


def sign_in(qapp, win, keep):
    from PySide6.QtWidgets import QCheckBox, QLineEdit, QPushButton
    shell = win.centralWidget()
    shell.findChild(QLineEdit, 'login').setText('mtcheck')
    shell.findChild(QLineEdit, 'password').setText('Secret-pass-42')
    shell.findChild(QCheckBox, 'rememberMe').setChecked(keep)
    shell.findChild(QPushButton, 'signIn').click()
    wait(qapp, win)


def test_token_is_sealed_for_this_windows_user(make_window):
    make, _ = make_window
    store = FakeCloud()
    win = make(store)
    store._token = 'b' * 64
    assert remember.save(win.settings, store, 'mtcheck')
    raw = str(win.settings.value(remember._key(store)))
    assert 'b' * 16 not in raw and 'mtcheck' not in raw  # в файле настроек ни ключа, ни логина открытым текстом
    assert remember.load(win.settings, store) == {'token': 'b' * 64, 'login': 'mtcheck'}
    win.settings.setValue(remember._key(store), 'испорчено')
    assert remember.load(win.settings, store) is None and win.settings.value(remember._key(store)) is None


def test_remembered_login_opens_next_launch(qapp, make_window):
    make, started = make_window
    first = FakeCloud()
    win = make(first)
    sign_in(qapp, win, keep=True)
    assert first.calls == [('login', 'mtcheck', True)] and started == [PROFILE]
    win.close()  # закрытие программы не закрывает запомненный сеанс в облаке
    assert ('server_logout',) not in first.calls

    second = FakeCloud()
    make(second)
    assert second.calls == [('resume', 'a' * 64)] and started[-1] == PROFILE and len(started) == 2


def test_without_remember_nothing_is_kept(qapp, make_window):
    make, started = make_window
    store = FakeCloud()
    win = make(store)
    sign_in(qapp, win, keep=False)
    assert store.calls == [('login', 'mtcheck', False)]
    assert remember.load(win.settings, store) is None
    win.close()
    assert ('server_logout',) in store.calls  # обычный сеанс закрывается вместе с программой
    again = FakeCloud()
    make(again)
    assert again.calls == [] and len(started) == 1


def test_logout_forgets(qapp, make_window):
    make, started = make_window
    store = FakeCloud()
    win = make(store)
    sign_in(qapp, win, keep=True)
    assert remember.load(win.settings, store)
    win.logout()
    wait(qapp, win)
    assert remember.load(win.settings, store) is None and ('server_logout',) in store.calls


def test_expired_session_is_forgotten(qapp, make_window):
    make, started = make_window
    store = FakeCloud()
    win = make(store)
    sign_in(qapp, win, keep=True)
    win.close()
    stale = FakeCloud(valid=False)
    later = make(stale)
    assert stale.calls == [('resume', 'a' * 64)] and len(started) == 1
    assert remember.load(later.settings, stale) is None and later.user is None
