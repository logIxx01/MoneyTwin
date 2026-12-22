"""Официальные курсы валют Национального банка Республики Казахстан.

Источник — открытый XML-сервис nationalbank.kz (без ключа). Запрос выполняется в фоновом
потоке, результат сохраняется в PostgreSQL (mt_rates), поэтому без интернета показывается
последний сохранённый курс.
"""
import logging
import threading
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal, InvalidOperation

from PySide6.QtCore import QObject, Signal


URL = 'https://nationalbank.kz/rss/get_rates.cfm?fdate={:%d.%m.%Y}'
CODES = ('USD', 'EUR', 'RUB', 'CNY')


def parse(payload):
    rates = {}
    for item in ET.fromstring(payload).iter('item'):
        code = (item.findtext('title') or '').strip()
        try:
            value = Decimal((item.findtext('description') or '').strip())
            quant = Decimal((item.findtext('quant') or '1').strip() or '1')
        except InvalidOperation:
            continue
        if code in CODES and value > 0 and quant > 0:
            rates[code] = (value / quant).quantize(Decimal('0.0001'))
    return rates


def fetch(day):
    request = urllib.request.Request(URL.format(day), headers={'User-Agent': 'MoneyTwin desktop'})
    with urllib.request.urlopen(request, timeout=8) as response:
        payload = response.read(1_000_000)
    rates = parse(payload)
    if not rates:
        raise ValueError('Ответ НБ РК не содержит курсов.')
    return rates


class RateLoader(QObject):
    """Загружает курсы в отдельном потоке и сообщает результат в поток интерфейса."""
    loaded = Signal(object, object)
    failed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.busy = False

    def start(self, day=None):
        if self.busy:
            return
        self.busy = True
        day = day or date.today()

        def work():
            try:
                rates = fetch(day)
            except Exception:
                logging.getLogger(__name__).warning('Курсы НБ РК недоступны', exc_info=True)
                self.busy = False
                self.failed.emit()
                return
            self.busy = False
            self.loaded.emit(day, rates)

        threading.Thread(target=work, name='moneytwin-rates', daemon=True).start()


def rate_text(value):
    text = f'{value:.2f}'.replace('.', ',')
    return text
