"""Фоновые запросы к облаку, чтобы окно не замирало, пока идёт ответ сервера."""
import logging
from datetime import date

from PySide6.QtCore import QObject, QRunnable, Signal

from .finance import UserError


class RequestSignals(QObject):
    done = Signal(object, object, object)


class CloudRequest(QRunnable):
    def __init__(self, work):
        super().__init__()
        self.signals = RequestSignals()
        self.work = work

    def run(self):
        try:
            result = self.work()
        except UserError as error:
            self.signals.done.emit(self, None, error)
        except Exception:
            logging.exception('Background MoneyTwin request failed')
            self.signals.done.emit(self, None, UserError('Не удалось загрузить данные MoneyTwin.'))
        else:
            self.signals.done.emit(self, result, None)


def screen_plan(route, month, filters, analytics_tab, decision_tab='credit'):
    """Чтения, которые делает экран при построении. Всё, чего нет в плане, догружается отдельным запросом."""
    calls = [('profile', {})]
    if route == 'home':
        calls += [('summary', {'month': month}), ('operations', {'month': month}), ('goals', {}), ('accounts', {}),
                  ('monthly_totals', {'month': month, 'count': 1}), ('recurring', {})]
    elif route == 'operations':
        calls += [('categories', {'active_only': False}), ('accounts', {}),
                  ('operations', {'month': None if filters['all_time'] else month, 'kind': filters['kind'],
                                  'category_id': filters['category_id'], 'account_id': filters['account_id'],
                                  'query': filters['query']}), ('inbox_count', {})]
    elif route == 'goals':
        calls += [('goals', {}), ('summary', {'month': month}),
                  ('operations', {'kind': 'to_goal'}), ('operations', {'kind': 'from_goal'})]
    elif route == 'payments':
        calls += [('recurring', {}), ('summary', {'month': month}),
                  ('monthly_totals', {'month': date.today().replace(day=1), 'count': 3})]
    elif route == 'analytics':
        if analytics_tab == 'budget':
            calls += [('budgets', {'month': month})]
        elif analytics_tab == 'pivot':
            calls += [('category_months', {'month': month, 'count': 6})]
        elif analytics_tab == 'review':
            calls += [('category_months', {'month': month, 'count': 6}), ('budgets', {'month': month}), ('operations', {'month': month})]
        elif analytics_tab == 'accuracy':
            calls += [('monthly_totals', {'month': date.today().replace(day=1), 'count': 12})]
        else:
            calls += [('summary', {'month': month}), ('operations', {'month': month}), ('monthly_totals', {'month': month, 'count': 1})]
    elif route == 'decisions':
        calls += [('monthly_totals', {'month': date.today().replace(day=1), 'count': 3})]
        if decision_tab == 'goals':
            calls += [('goals', {})]
        if decision_tab in ('afford', 'credit', 'drop'):
            calls += [('summary', {'month': date.today().replace(day=1)}), ('recurring', {})]
    elif route == 'profile':
        calls += [('accounts', {}), ('telegram', {}), ('phone_app', {})]
    elif route == 'family':
        calls += [('family', {}), ('family_overview', {'month': month})]
    elif route == 'admin_home':
        calls += [('users', {}), ('categories', {'active_only': False}), ('admin_log', {}), ('telegram_bot', {})]
    elif route == 'admin_users':
        calls += [('users', {})]
    elif route == 'admin_categories':
        calls += [('categories', {'active_only': False})]
    elif route == 'admin_log':
        calls += [('admin_log', {})]
    return calls
