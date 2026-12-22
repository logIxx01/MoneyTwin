"""Хранилище на временном PostgreSQL: подключение, схема, балансы, запреты, транзакции, изоляция."""
from datetime import date

import psycopg
import pytest

from moneytwin.demo import DEMO_PASSWORD
from moneytwin.finance import UserError, shift_month
from moneytwin.storage import Store


def account(store, kind):
    return next(a for a in store.accounts() if a['kind'] == kind and a['currency'] == 'KZT')


def balances(store):
    return {a['id']: a['balance'] for a in store.accounts()}


def category(store, name):
    return next(c for c in store.categories() if c['name'] == name)


# --- Подключение и схема -----------------------------------------------------------------------

def test_reset_touches_only_demo_database(pg):
    personal = psycopg.connect(pg.database(False), autocommit=True)
    personal.execute('CREATE TABLE IF NOT EXISTS keep_me (x int)')
    personal.close()
    pg.database(True, reset=True)
    with psycopg.connect(pg.database(False)) as again:
        assert again.execute("SELECT to_regclass('keep_me') IS NOT NULL").fetchone()[0]
        again.execute('DROP TABLE keep_me')
        again.commit()


def test_schema_is_idempotent(demo, pg):
    count = demo.one('SELECT COUNT(*) AS n FROM mt_categories')['n']
    second = Store(pg.database(True))  # повторный запуск программы на той же базе
    try:
        assert second.one('SELECT COUNT(*) AS n FROM mt_categories')['n'] == count
        assert second.configured()
    finally:
        second.close()


def test_login_errors(demo):
    with pytest.raises(UserError):
        demo.login('olzhas', 'wrong-password')
    assert demo.user_id is None
    with pytest.raises(UserError, match='Войдите'):
        demo.summary(date.today())
    with pytest.raises(UserError, match='заняты'):
        demo.register('Двойник', 'olzhas', DEMO_PASSWORD, '')
    assert demo.login('OLZHAS ', DEMO_PASSWORD)['login'] == 'olzhas'


# --- Демо и балансы ----------------------------------------------------------------------------

def test_demo_balance_is_free_plus_goals(demo):
    today = date.today()
    summary = demo.summary(today)
    assert summary['balance'] == summary['free'] + summary['in_goals']
    accounts = demo.accounts()
    assert all(a['balance'] >= 0 for a in accounts)
    assert summary['free'] == sum(a['balance'] for a in accounts if a['currency'] == 'KZT') + sum(
        f['value'] for f in summary['foreign'])
    expenses = {o['happened_on'].replace(day=1) for o in demo.operations() if o['kind'] == 'expense'}
    assert len([m for m in expenses if m < today.replace(day=1)]) >= 3
    assert all(o['happened_on'] <= today for o in demo.operations())


def test_monthly_totals_match_operations(demo):
    month = date.today().replace(day=1)
    totals = demo.monthly_totals(month, 3)
    assert [row['month'] for row in totals] == [shift_month(month, k) for k in (-3, -2, -1)]
    for row in totals:
        ops = demo.operations(row['month'])
        assert row['income'] == sum(o['amount_minor'] for o in ops if o['kind'] == 'income')
        assert row['expense'] == sum(o['amount_minor'] for o in ops if o['kind'] == 'expense')
    with pytest.raises(UserError):
        demo.monthly_totals(month, 0)


def test_operation_edit_and_delete(demo):
    today = date.today()
    cash = account(demo, 'cash')
    food = category(demo, 'Продукты')
    before = demo.summary(today)
    op = demo.save_operation('expense', 123_400, today, food['id'], cash['id'], 'тест')
    assert demo.summary(today)['expense'] == before['expense'] + 123_400
    demo.save_operation('expense', 100_000, today, food['id'], cash['id'], 'тест', op)
    assert demo.summary(today)['expense'] == before['expense'] + 100_000
    with pytest.raises(UserError):
        demo.save_operation('expense', 100, today, category(demo, 'Зарплата')['id'], cash['id'], '')
    demo.delete_operation(op)
    assert demo.summary(today) == before
    with pytest.raises(UserError):
        demo.delete_operation(op)


# --- Переводы ----------------------------------------------------------------------------------

def test_transfer_moves_money_between_accounts_only(demo):
    today = date.today()
    bank, cash = account(demo, 'bank'), account(demo, 'cash')
    before, start = demo.summary(today), balances(demo)
    tid = demo.save_transfer(bank['id'], cash['id'], 500_000, today, 'перевод')
    assert demo.summary(today) == before
    moved = balances(demo)
    assert moved[bank['id']] == start[bank['id']] - 500_000 and moved[cash['id']] == start[cash['id']] + 500_000
    with pytest.raises(UserError):
        demo.save_transfer(cash['id'], bank['id'], 9_000_000_000, today, '')
    demo.delete_transfer(tid)
    assert balances(demo) == start


def spend_everything(demo, cash, today):
    """Убирает весь остаток счёта в цель: после этого счёт не может уйти в минус."""
    goal = demo.goals()[0]
    return demo.save_goal_move(goal['id'], 'to_goal', balances(demo)[cash['id']], today, cash['id'], '')


def test_editing_transfer_cannot_overdraw_previous_destination(demo):
    """Ошибка до 18.12.2026: изменение перевода проверяло только счёт списания, и прежний
    счёт зачисления уходил в минус, хотя удаление того же перевода это запрещало."""
    today = date.today()
    bank, cash = account(demo, 'bank'), account(demo, 'cash')
    tid = demo.save_transfer(bank['id'], cash['id'], 1_000_000, today, '')
    spend_everything(demo, cash, today)
    assert balances(demo)[cash['id']] == 0
    start = balances(demo)
    with pytest.raises(UserError, match='минус'):
        demo.delete_transfer(tid)
    with pytest.raises(UserError, match='минус'):
        demo.save_transfer(bank['id'], cash['id'], 400_000, today, '', tid)  # меньшая сумма
    demo.save_account('Копилка', 'other', 0)
    savings = next(a['id'] for a in demo.accounts() if a['name'] == 'Копилка')
    start = balances(demo)
    with pytest.raises(UserError, match='минус'):
        demo.save_transfer(bank['id'], savings, 1_000_000, today, '', tid)  # другой получатель
    assert balances(demo) == start  # отказ ничего не меняет
    demo.save_transfer(bank['id'], cash['id'], 1_500_000, today, '', tid)  # увеличить можно
    assert balances(demo)[cash['id']] == 500_000


# --- Цели --------------------------------------------------------------------------------------

def test_goal_moves_keep_total_balance(demo):
    today = date.today()
    bank = account(demo, 'bank')
    goal = demo.goals()[0]
    before = demo.summary(today)
    move = demo.save_goal_move(goal['id'], 'to_goal', 1_000_000, today, bank['id'], '')
    after = demo.summary(today)
    assert after['balance'] == before['balance'] and before['free'] - after['free'] == 1_000_000
    count = len(demo.operations())
    with pytest.raises(UserError):
        demo.save_goal_move(goal['id'], 'from_goal', 900_000_000, today, bank['id'], '')
    with pytest.raises(UserError):
        demo.save_goal_move(goal['id'], 'to_goal', 9_000_000_000, today, bank['id'], '')
    assert len(demo.operations()) == count  # отказ откатил транзакцию целиком
    demo.delete_operation(move)
    assert demo.summary(today) == before


# --- Регулярные платежи ------------------------------------------------------------------------

def test_recurring_payment_is_atomic(demo):
    item = demo.recurring()[0]
    count = len(demo.operations())
    op = demo.pay_recurring(item['id'], item['next_on'], item['amount_minor'], date.today(), item['account_id'])
    paid = next(r for r in demo.recurring() if r['id'] == item['id'])
    assert paid['next_on'] > item['next_on'] and len(demo.operations()) == count + 1
    assert any(o['id'] == op and o['memo'] == item['name'] for o in demo.operations())
    with pytest.raises(UserError, match='уже отмечен'):
        demo.pay_recurring(item['id'], item['next_on'], item['amount_minor'], date.today(), item['account_id'])
    assert len(demo.operations()) == count + 1


# --- Резервная копия ---------------------------------------------------------------------------

def test_backup_restore_roundtrip(demo, tmp_path):
    from datetime import datetime

    from moneytwin.backup import make_backup, read_backup, write_backup

    today = date.today()
    path = tmp_path / 'copy.json'
    write_backup(path, make_backup(demo.backup(), demo.profile(), datetime.now()))
    data = read_backup(path)
    before = (demo.summary(today), sorted(balances(demo).values()), [g['saved_minor'] for g in demo.goals()])
    for op in demo.operations(kind='expense')[:5]:
        demo.delete_operation(op['id'])
    demo.restore_backup(data)
    after = (demo.summary(today), sorted(balances(demo).values()), [g['saved_minor'] for g in demo.goals()])
    assert after == before
    with pytest.raises(UserError):
        demo.restore_backup({'format': 'something-else'})
    assert (demo.summary(today), sorted(balances(demo).values())) == before[:2]


# --- Изоляция пользователей --------------------------------------------------------------------

def test_users_cannot_touch_each_other(demo):
    today = date.today()
    own = {o['id'] for o in demo.operations() if o['id'] > 0}
    goal = demo.goals()[0]
    bank = account(demo, 'bank')
    recurring = demo.recurring()[0]
    demo.login('kaidar', DEMO_PASSWORD)
    me = demo.profile()['id']
    assert all(o['user_id'] == me for o in demo.operations())
    mine = account(demo, 'bank')
    with pytest.raises(UserError):
        demo.delete_operation(next(iter(own)))
    with pytest.raises(UserError):
        demo.save_transfer(mine['id'], bank['id'], 100, today, '')
    with pytest.raises(UserError):
        demo.save_goal_move(goal['id'], 'to_goal', 100, today, mine['id'], '')
    with pytest.raises(UserError):
        demo.pay_recurring(recurring['id'], recurring['next_on'], 100, today, mine['id'])
    with pytest.raises(UserError):
        demo.delete_account(bank['id'])
    demo.login('olzhas', DEMO_PASSWORD)
    assert own <= {o['id'] for o in demo.operations()}


def test_regular_user_has_no_admin_access(demo):
    with pytest.raises(UserError):
        demo.users()
    with pytest.raises(UserError):
        demo.admin_log()
    demo.login('kaidar', DEMO_PASSWORD)
    assert {u['login'] for u in demo.users()} >= {'kaidar', 'olzhas'}
