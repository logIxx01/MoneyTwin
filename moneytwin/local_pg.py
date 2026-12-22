import os
import secrets
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryFile

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from .finance import UserError


def postgres_path(path):
    text = str(path)
    if os.name != 'nt' or text.isascii():
        return text
    import ctypes

    base = path
    tail = []
    while not base.exists() and base != base.parent:
        tail.append(base.name)
        base = base.parent
    buffer = ctypes.create_unicode_buffer(32768)
    size = ctypes.windll.kernel32.GetShortPathNameW(str(base), buffer, len(buffer))
    if size and size < len(buffer):
        shortened = str(Path(buffer.value).joinpath(*reversed(tail)))
        if shortened.isascii():
            return shortened
    raise UserError('PostgreSQL нужен путь без кириллицы. Переместите папку приложения или задайте MONEYTWIN_DATA_DIR.')


class LocalPostgres:
    """Starts the PostgreSQL binaries shipped next to the Windows app."""

    def __init__(self):
        root = Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[1]
        self.bin = Path(os.environ.get('MONEYTWIN_PG_BIN', root / 'pgsql' / 'bin'))
        self.home = Path(os.environ.get('MONEYTWIN_DATA_DIR', Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'MoneyTwin'))
        self.cluster = self.home / 'postgres'
        self.process_started = False
        self.lock = None
        self.port = None
        self.password = None

    def command(self, program, *arguments):
        exe = self.bin / (program + ('.exe' if os.name == 'nt' else ''))
        args = [postgres_path(value) if isinstance(value, Path) else str(value) for value in arguments]
        # On Windows a running server can retain inherited pipe handles after pg_ctl exits.
        with TemporaryFile() as log:
            result = subprocess.run([postgres_path(exe), *args], stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, timeout=75,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            log.seek(0)
            result.stdout = log.read().decode('utf-8', errors='replace')
            return result

    def acquire(self):
        self.home.mkdir(parents=True, exist_ok=True)
        self.lock = (self.home / 'desktop.lock').open('a+b')
        if os.name == 'nt':
            import msvcrt

            try:
                self.lock.seek(0)
                msvcrt.locking(self.lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                self.lock.close()
                self.lock = None
                raise UserError('MoneyTwin уже открыт в другом окне.') from error

    def start(self):
        if not (self.bin / 'pg_ctl.exe').is_file() or not (self.bin / 'initdb.exe').is_file():
            raise UserError('Рядом с MoneyTwin нужна папка pgsql, либо укажите MONEYTWIN_DATABASE_URL для своего PostgreSQL.')
        self.acquire()
        key_file = self.home / 'postgres.key'
        if not key_file.exists():
            if (self.cluster / 'PG_VERSION').exists():
                raise UserError('Для существующей базы отсутствует файл postgres.key.')
            key_file.write_text(secrets.token_urlsafe(32) + '\n', encoding='ascii')
        self.password = key_file.read_text(encoding='ascii').strip()
        if not (self.cluster / 'PG_VERSION').exists():
            result = self.command('initdb', '-D', self.cluster, '--encoding=UTF8', '--locale-provider=builtin',
                                  '--builtin-locale=C.UTF-8', '--auth=scram-sha-256', '-U', 'moneytwin', '--pwfile', key_file)
            if result.returncode:
                raise UserError('Не удалось подготовить PostgreSQL. ' + (result.stderr or result.stdout).strip()[-450:])

        # Recover an instance left running by an interrupted desktop process.
        status = self.command('pg_ctl', 'status', '-D', self.cluster)
        if status.returncode == 0:
            pid_file = (self.cluster / 'postmaster.pid').read_text(encoding='utf-8').splitlines()
            self.port = int(pid_file[3])
            self.process_started = True
            return
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            self.port = listener.getsockname()[1]
        result = self.command('pg_ctl', 'start', '-D', self.cluster, '-l', self.home / 'postgres.log',
                              '-o', f'-h 127.0.0.1 -p {self.port}', '-w', '-t', '30')
        if result.returncode:
            raise UserError('PostgreSQL не запустился. Подробности в postgres.log в папке данных MoneyTwin.')
        self.process_started = True

    def database(self, demo=False, reset=False):
        name = 'moneytwin_demo' if demo else 'moneytwin'
        options = dict(host='127.0.0.1', port=self.port, user='moneytwin', password=self.password, connect_timeout=5)
        with psycopg.connect(dbname='postgres', autocommit=True, **options) as connection:
            if reset and demo:
                # Пересоздаётся только демонстрационная база; личная база не затрагивается.
                connection.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))
            if connection.execute('SELECT 1 FROM pg_database WHERE datname=%s', (name,)).fetchone() is None:
                connection.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        return make_conninfo(dbname=name, **options)

    def close(self):
        try:
            if self.process_started:
                self.command('pg_ctl', 'stop', '-D', self.cluster, '-m', 'fast', '-w', '-t', '20')
                self.process_started = False
        finally:
            if self.lock:
                self.lock.close()
                self.lock = None
