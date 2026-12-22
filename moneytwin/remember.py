"""«Запомнить меня» для облачного входа.

На компьютере хранится только ключ облачного сеанса (пароль — нигде), зашифрованный средствами Windows (DPAPI)
для текущей учётной записи Windows: другой пользователь этого компьютера и копия файла настроек на другом ПК
ключ не расшифруют. Ключ живёт столько же, сколько сеанс в облаке; «Выйти» удаляет его и закрывает сеанс.
"""
import base64
import ctypes
import json
import sys
from ctypes import wintypes

ENTROPY = b'MoneyTwin remember-me v1'


class _Blob(ctypes.Structure):
    _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]


def _blob(data):
    buffer = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer


def _dpapi(data, protect):
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    source, _keep = _blob(data)
    entropy, _keep_entropy = _blob(ENTROPY)
    result = _Blob()
    call = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    # 0x1 — CRYPTPROTECT_UI_FORBIDDEN: никаких окон Windows.
    if not call(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 0x1, ctypes.byref(result)):
        return None
    try:
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        kernel32.LocalFree(result.pbData)


def available():
    return sys.platform == 'win32'


def _key(store):
    """Ключ настроек для облака store; None — у хранилища нет адреса облака (локальная база)."""
    host = getattr(store, 'host', None)
    return f'remember/{host}{getattr(store, "path", "")}' if host else None


def save(settings, store, login):
    """Запомнить текущий сеанс store для этого пользователя Windows. False — шифрование недоступно."""
    if not available() or not getattr(store, '_token', None) or not _key(store):
        return False
    sealed = _dpapi(json.dumps({'token': store._token, 'login': login}).encode('utf-8'), True)
    if sealed is None:
        return False
    settings.setValue(_key(store), base64.b64encode(sealed).decode('ascii'))
    settings.sync()
    return True


def load(settings, store):
    """{'token', 'login'} или None, если ничего не запомнено или расшифровать не удалось."""
    value = settings.value(_key(store)) if _key(store) else None
    if not value or not available():
        return None
    try:
        opened = _dpapi(base64.b64decode(str(value)), False)
        data = json.loads(opened) if opened else None
    except (ValueError, TypeError):
        data = None
    if not isinstance(data, dict) or not isinstance(data.get('token'), str):
        forget(settings, store)
        return None
    return data


def forget(settings, store):
    if not _key(store):
        return
    settings.remove(_key(store))
    settings.sync()
