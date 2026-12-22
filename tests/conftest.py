"""Общие настройки тестов MoneyTwin.

PostgreSQL запускается из сборки (`..\\pgsql\\bin` или MONEYTWIN_PG_BIN) во временной папке:
рабочая база в %LOCALAPPDATA%\\MoneyTwin не затрагивается. Без PostgreSQL тесты базы и окон пропускаются.
"""
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Окна рисуются без показа на экране, анимации выключены: суммы сразу точные.
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ['MONEYTWIN_ANIMATIONS'] = '0'
if not os.environ.get('MONEYTWIN_PG_BIN'):
    for candidate in (ROOT / 'pgsql' / 'bin', ROOT.parent / 'pgsql' / 'bin'):
        if (candidate / 'pg_ctl.exe').is_file() or (candidate / 'pg_ctl').is_file():
            os.environ['MONEYTWIN_PG_BIN'] = str(candidate)
            break

# Папка данных — только временная, даже если в окружении задана своя.
_DATA = tempfile.TemporaryDirectory(prefix='mt_tests_', ignore_cleanup_errors=True)
os.environ['MONEYTWIN_DATA_DIR'] = _DATA.name
# Настройки окна (акцент, знакомство, подсказки) — во временном INI-файле, а не в реестре пользователя.
os.environ['MONEYTWIN_SETTINGS'] = str(Path(_DATA.name) / 'settings.ini')

from moneytwin.demo import DEMO_PASSWORD, seed_demo  # noqa: E402
from moneytwin.local_pg import LocalPostgres  # noqa: E402
from moneytwin.storage import Store  # noqa: E402


@pytest.fixture(scope='session')
def pg():
    server = LocalPostgres()
    if not any((server.bin / name).is_file() for name in ('pg_ctl.exe', 'pg_ctl')):
        pytest.skip('PostgreSQL из сборки не найден: задайте MONEYTWIN_PG_BIN')
    server.start()
    yield server
    server.close()


@pytest.fixture
def demo(pg):
    """Свежая демобаза на каждый тест, вход под olzhas."""
    store = Store(pg.database(True, reset=True))
    seed_demo(store)
    store.login('olzhas', DEMO_PASSWORD)
    yield store
    store.close()


@pytest.fixture(scope='session')
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])
