import logging
import os
import sys

from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QMessageBox

from moneytwin.app import MoneyTwinWindow
from moneytwin.cloud import CloudStore, cloud_url
from moneytwin.demo import seed_demo
from moneytwin.finance import UserError
from moneytwin.local_pg import LocalPostgres
from moneytwin.storage import Store
from moneytwin.theme import FONT_FAMILY


def main():
    app = QApplication(sys.argv)
    app.setApplicationName('MoneyTwin')
    app.setStyle('Fusion')
    QLocale.setDefault(QLocale('ru_KZ'))
    # Стандартные надписи Qt по-русски: меню правой кнопки в полях («Вырезать», «Копировать», «Вставить»),
    # кнопки системных окон. Без перевода это меню показывалось по-английски (Cut, Copy, Paste).
    translator = QTranslator(app)
    if translator.load(QLocale('ru'), 'qtbase', '_', QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translator)
    families = QFontDatabase.families()
    font = QFont(next((name for name in (FONT_FAMILY, 'Segoe UI Variable', 'Segoe UI') if name in families), 'Segoe UI'))
    font.setPixelSize(14)
    app.setFont(font)
    dsn = os.environ.get('MONEYTWIN_DATABASE_URL')
    demo_dsn = os.environ.get('MONEYTWIN_DEMO_DATABASE_URL')
    reset_demo = '--reset-demo' in sys.argv
    demo = '--demo' in sys.argv or reset_demo
    pg = None
    try:
        # Облако включается адресом в cloud.txt или MONEYTWIN_CLOUD_URL; --local открывает личную базу на этом ПК.
        url = None if dsn or '--local' in sys.argv else cloud_url()
        if not dsn:
            pg = LocalPostgres()
        elif reset_demo:
            raise UserError('--reset-demo работает только с локальным PostgreSQL из сборки.')

        def open_store(is_demo):
            nonlocal reset_demo
            if url and not is_demo:
                return CloudStore(url)
            if pg and not pg.process_started:
                pg.start()
            url_db = pg.database(is_demo, reset=is_demo and reset_demo) if pg else demo_dsn if is_demo else dsn
            if is_demo:
                reset_demo = False
            if not url_db:
                raise UserError('Для отдельного демо укажите MONEYTWIN_DEMO_DATABASE_URL.')
            store = Store(url_db)
            try:
                if is_demo:
                    seed_demo(store)
            except Exception:
                store.close()
                raise
            return store

        demo_available = bool(demo_dsn or (pg and (pg.bin / 'pg_ctl.exe').is_file()))
        window = MoneyTwinWindow(app, open_store, demo=demo, demo_available=demo_available, cloud_available=bool(url))
        window.show()
        return app.exec()
    except UserError as error:
        QMessageBox.critical(None, 'MoneyTwin', str(error))
        return 1
    except Exception:
        # Connection strings can contain passwords. Keep the startup dialog generic.
        logging.getLogger(__name__).error('MoneyTwin startup failed')
        QMessageBox.critical(None, 'MoneyTwin', 'Не удалось запустить MoneyTwin. Проверьте доступ к PostgreSQL и настройки запуска.')
        return 1
    finally:
        if pg:
            pg.close()


if __name__ == '__main__':
    sys.exit(main())
