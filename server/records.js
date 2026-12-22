import { removeInbox } from './inbox.js';
import { ApiError, amount, day, email, id, integer, month, object, option, text } from './validation.js';

// Те же правила, что у moneytwin/storage.py (локальная база). Суммы — целые тиыны.
const kinds = ['income', 'expense'];
const goalKinds = ['to_goal', 'from_goal'];
const accountKinds = ['cash', 'bank', 'other'];
const cadences = ['week', 'month', 'year'];
const currencies = ['KZT', 'USD', 'EUR', 'RUB', 'CNY'];
const tengeOnly = 'Для этого выберите счёт в тенге: цели, регулярные платежи, импорт выписки и быстрый ввод ведутся в тенге.';

// Валюта своего счёта; суммы операций (amount_minor) всегда в тенге, у валютного счёта — ещё foreign_minor в его валюте.
async function accountCurrency(tx, user, account) {
  const [row] = await tx`SELECT currency FROM moneytwin.mt_accounts WHERE id=${account} AND user_id=${user}`;
  if (!row) throw new ApiError('Выберите свой счёт.');
  return row.currency;
}

async function tengeAccount(tx, user, account) {
  if (await accountCurrency(tx, user, account) !== 'KZT') throw new ApiError(tengeOnly);
}

// Следующий срок регулярного платежа, как next_due в moneytwin/finance.py: 31.01 → 28.02 → 31.03.
function nextDue(value, cadence, anchor) {
  const date = new Date(value + 'T00:00:00Z');
  if (cadence === 'week') {
    date.setUTCDate(date.getUTCDate() + 7);
    return date.toISOString().slice(0, 10);
  }
  const index = date.getUTCFullYear() * 12 + date.getUTCMonth() + (cadence === 'month' ? 1 : 12);
  const year = Math.floor(index / 12);
  const monthIndex = index % 12;
  const last = new Date(Date.UTC(year, monthIndex + 1, 0)).getUTCDate();
  return new Date(Date.UTC(year, monthIndex, Math.min(Number(anchor), last))).toISOString().slice(0, 10);
}

function found(rows, label, status = 404) {
  if (!rows.length) throw new ApiError(`${label} не найден${['Операция', 'Цель'].includes(label) ? 'а' : ''}.`, status);
  return rows[0];
}

async function accountBalance(tx, user, account) {
  const [row] = await tx`SELECT a.opening_minor + coalesce((SELECT sum(m.change_minor) FROM moneytwin.mt_account_moves m
      WHERE m.account_id=a.id AND m.user_id=a.user_id),0) AS balance
    FROM moneytwin.mt_accounts a WHERE a.id=${account} AND a.user_id=${user}`;
  if (!row) throw new ApiError('Выберите свой счёт.');
  return BigInt(row.balance);
}

async function goalSaved(tx, user, goal) {
  const [row] = await tx`SELECT g.saved_minor + coalesce((SELECT sum(CASE WHEN o.kind='to_goal' THEN o.amount_minor ELSE -o.amount_minor END)
      FROM moneytwin.mt_operations o WHERE o.goal_id=g.id AND o.user_id=g.user_id),0) AS saved
    FROM moneytwin.mt_goals g WHERE g.id=${goal} AND g.user_id=${user}`;
  if (!row) throw new ApiError('Цель не найдена.', 404);
  return BigInt(row.saved);
}

async function saveOperation(tx, user, args) {
  const operationId = id(args.operation_id, true);
  const kind = option(args.kind, kinds, 'Тип операции');
  const value = amount(args.amount);
  const happenedOn = day(args.day);
  const category = id(args.category_id);
  const account = id(args.account_id);
  const memo = text(args.memo, 'Комментарий', 500, true);
  const previous = operationId === null ? null : found(await tx`
    SELECT category_id,goal_id FROM moneytwin.mt_operations WHERE id=${operationId} AND user_id=${user} FOR UPDATE`, 'Операция');
  if (previous && previous.goal_id !== null) throw new ApiError('Перевод в цель изменяется в разделе «Цели».');
  const [categoryRow] = await tx`SELECT id,active FROM moneytwin.mt_categories WHERE id=${category} AND kind=${kind}`;
  if (!categoryRow || (!categoryRow.active && String(previous?.category_id) !== String(category))) {
    throw new ApiError('Выберите активную категорию выбранного типа.');
  }
  const foreignAccount = await accountCurrency(tx, user, account) !== 'KZT';
  const foreign = args.foreign == null ? null : amount(args.foreign);
  if (foreignAccount !== (foreign !== null)) {
    throw new ApiError(foreignAccount ? 'Для валютного счёта укажите сумму в его валюте.' : 'Сумма в валюте указывается только для валютного счёта.');
  }
  if (operationId !== null) {
    await tx`UPDATE moneytwin.mt_operations SET kind=${kind},amount_minor=${value},foreign_minor=${foreign},happened_on=${happenedOn},
      category_id=${category},account_id=${account},memo=${memo} WHERE id=${operationId} AND user_id=${user}`;
    return operationId;
  }
  const [row] = await tx`INSERT INTO moneytwin.mt_operations(user_id,kind,amount_minor,foreign_minor,happened_on,category_id,account_id,memo)
    VALUES (${user},${kind},${value},${foreign},${happenedOn},${category},${account},${memo}) RETURNING id`;
  return row.id;
}

async function saveGoalMove(tx, user, args) {
  const operationId = id(args.operation_id, true);
  const goal = id(args.goal_id);
  const kind = option(args.kind, goalKinds, 'Направление');
  const value = amount(args.amount);
  const happenedOn = day(args.day);
  const account = id(args.account_id);
  const memo = text(args.memo, 'Комментарий', 500, true);
  found(await tx`SELECT id FROM moneytwin.mt_goals WHERE id=${goal} AND user_id=${user} FOR UPDATE`, 'Цель');
  found(await tx`SELECT id FROM moneytwin.mt_accounts WHERE id=${account} AND user_id=${user} FOR UPDATE`, 'Счёт', 400);
  await tengeAccount(tx, user, account);
  let previous = null;
  let operation = operationId;
  if (operationId === null) {
    const [row] = await tx`INSERT INTO moneytwin.mt_operations(user_id,kind,amount_minor,happened_on,goal_id,account_id,memo)
      VALUES (${user},${kind},${value},${happenedOn},${goal},${account},${memo}) RETURNING id`;
    operation = row.id;
  } else {
    previous = found(await tx`SELECT goal_id FROM moneytwin.mt_operations
      WHERE id=${operationId} AND user_id=${user} AND goal_id IS NOT NULL FOR UPDATE`, 'Перевод');
    await tx`UPDATE moneytwin.mt_operations SET kind=${kind},amount_minor=${value},happened_on=${happenedOn},
      goal_id=${goal},account_id=${account},memo=${memo} WHERE id=${operationId} AND user_id=${user}`;
  }
  for (const touched of new Set([String(goal), previous ? String(previous.goal_id) : null])) {
    if (touched !== null && await goalSaved(tx, user, touched) < 0n) throw new ApiError('В цели недостаточно денег для снятия.');
  }
  if (kind === 'to_goal' && await accountBalance(tx, user, account) < 0n) {
    throw new ApiError('На выбранном счёте недостаточно свободных денег.');
  }
  return operation;
}

async function saveTransfer(tx, user, args) {
  const transfer = id(args.transfer_id, true);
  const source = id(args.source);
  const destination = id(args.destination);
  const value = amount(args.amount);
  const happenedOn = day(args.day);
  const memo = text(args.memo, 'Комментарий', 500, true);
  if (source === destination) throw new ApiError('Выберите два разных счёта, проверьте сумму и дату.');
  const owned = await tx`SELECT id,currency FROM moneytwin.mt_accounts WHERE user_id=${user} AND id IN (${source},${destination}) FOR UPDATE`;
  if (owned.length !== 2) throw new ApiError('Выберите два своих счёта.');
  // Обмен валюты: received — сколько зачислено в валюте счёта зачисления; одна из валют должна быть тенге.
  const pair = new Set(owned.map(r => r.currency));
  let received = null;
  if (pair.size === 1) {
    if (args.received != null) throw new ApiError('Сумма зачисления указывается только при обмене валюты.');
  } else if (!pair.has('KZT')) {
    throw new ApiError('Обменять одну валюту на другую можно только через счёт в тенге.');
  } else if (!Number.isSafeInteger(args.received) || args.received < 1 || args.received > 99_999_999_999_999) {
    throw new ApiError('Укажите, сколько зачислено на счёт в другой валюте.');
  } else {
    received = args.received;
  }
  // Изменение перевода может уменьшить зачисление на прежний счёт — как при удалении, минус там запрещён.
  const previous = transfer === null ? null
    : found(await tx`SELECT destination_id FROM moneytwin.mt_transfers WHERE id=${transfer} AND user_id=${user} FOR UPDATE`, 'Перевод');
  const rows = transfer === null
    ? await tx`INSERT INTO moneytwin.mt_transfers(user_id,source_id,destination_id,amount_minor,received_minor,happened_on,memo)
        VALUES (${user},${source},${destination},${value},${received},${happenedOn},${memo}) RETURNING id`
    : await tx`UPDATE moneytwin.mt_transfers SET source_id=${source},destination_id=${destination},amount_minor=${value},
        received_minor=${received},happened_on=${happenedOn},memo=${memo} WHERE id=${transfer} AND user_id=${user} RETURNING id`;
  const saved = found(rows, 'Перевод').id;
  if (await accountBalance(tx, user, source) < 0n) throw new ApiError('На счёте списания недостаточно свободных денег.');
  if (previous && await accountBalance(tx, user, previous.destination_id) < 0n) {
    throw new ApiError('После изменения на прежнем счёте зачисления получится минус. Сначала измените его расходы.');
  }
  return saved;
}

// Сколько записей удалится вместе со счётом, как Store.account_usage.
async function accountUsage(tx, user, account) {
  const [row] = await tx`SELECT
      (SELECT count(*)::int FROM moneytwin.mt_operations WHERE user_id=${user} AND account_id=a.id AND goal_id IS NULL) AS operations,
      (SELECT count(*)::int FROM moneytwin.mt_operations WHERE user_id=${user} AND account_id=a.id AND goal_id IS NOT NULL) AS goal_moves,
      (SELECT count(*)::int FROM moneytwin.mt_transfers WHERE user_id=${user} AND a.id IN (source_id,destination_id)) AS transfers,
      (SELECT count(*)::int FROM moneytwin.mt_recurring WHERE user_id=${user} AND account_id=a.id) AS recurring
    FROM moneytwin.mt_accounts a WHERE a.id=${account} AND a.user_id=${user}`;
  if (!row) throw new ApiError('Счёт не найден.', 404);
  return row;
}

// Удаление счёта вместе с его записями, как Store.delete_account: отказ для последнего счёта и если цель
// или счёт, получавший переводы с этого счёта, уйдут в минус.
async function deleteAccount(tx, user, args) {
  const account = id(args.account_id);
  const mine = await tx`SELECT id,name FROM moneytwin.mt_accounts WHERE user_id=${user} ORDER BY id FOR UPDATE`;
  if (!mine.some(row => String(row.id) === String(account))) throw new ApiError('Счёт не найден.', 404);
  if (mine.length === 1) throw new ApiError('Нельзя удалить единственный счёт: операции некуда будет записывать. Сначала добавьте другой.');
  const usage = await accountUsage(tx, user, account);
  const goals = await tx`SELECT DISTINCT o.goal_id,g.name FROM moneytwin.mt_operations o JOIN moneytwin.mt_goals g ON g.id=o.goal_id
    WHERE o.user_id=${user} AND o.account_id=${account} AND o.goal_id IS NOT NULL`;
  const receivers = await tx`SELECT DISTINCT t.destination_id,a.name FROM moneytwin.mt_transfers t
    JOIN moneytwin.mt_accounts a ON a.id=t.destination_id WHERE t.user_id=${user} AND t.source_id=${account}`;
  await tx`DELETE FROM moneytwin.mt_recurring WHERE user_id=${user} AND account_id=${account}`;
  await tx`DELETE FROM moneytwin.mt_transfers WHERE user_id=${user} AND ${account} IN (source_id,destination_id)`;
  await tx`DELETE FROM moneytwin.mt_operations WHERE user_id=${user} AND account_id=${account}`;
  await tx`DELETE FROM moneytwin.mt_accounts WHERE user_id=${user} AND id=${account}`;
  for (const goal of goals) {
    if (await goalSaved(tx, user, goal.goal_id) < 0n) {
      throw new ApiError(`После удаления в цели «${goal.name}» получится отрицательная сумма: из неё снимали деньги, `
        + 'отложенные с этого счёта. Сначала удалите или уменьшите эти снятия в разделе «Цели».');
    }
  }
  for (const other of receivers) {
    if (await accountBalance(tx, user, other.destination_id) < 0n) {
      throw new ApiError(`После удаления на счёте «${other.name}» получится минус: на него переводили деньги с этого счёта, `
        + 'и они уже потрачены. Сначала перенесите эти расходы на другой счёт.');
    }
  }
  return usage;
}

// Импорт выписки одной транзакцией: те же проверки, что у Store.import_statement.
async function importStatement(tx, user, args) {
  const rows = Array.isArray(args.rows) ? args.rows : [];
  const rules = Array.isArray(args.rules) ? args.rules : [];
  const fresh = object(args.new_accounts ?? {});
  if (rows.length === 0 || rows.length > 3000 || rules.length > 3000 || Object.keys(fresh).length > 3) {
    throw new ApiError('В выписке должно быть от 1 до 3000 строк.');
  }
  const created = {};
  for (const [key, spec] of Object.entries(fresh)) {
    const name = text(object(spec).name, 'Название счёта', 100);
    const kind = option(spec.kind, accountKinds, 'Тип счёта');
    const opening = amount(spec.opening, 0);
    const [taken] = await tx`SELECT 1 FROM moneytwin.mt_accounts WHERE user_id=${user} AND name_key=${name.toLowerCase()}`;
    if (taken) throw new ApiError(`Счёт «${name}» уже есть. Выберите его в списке счетов.`);
    const [row] = await tx`INSERT INTO moneytwin.mt_accounts(user_id,name,name_key,kind,opening_minor)
      VALUES (${user},${name},${name.toLowerCase()},${kind},${opening}) RETURNING id`;
    created[key] = String(row.id);
  }
  const mine = await tx`SELECT id,currency FROM moneytwin.mt_accounts WHERE user_id=${user}`;
  const owned = new Set(mine.map(r => String(r.id)));
  const tenge = new Set(mine.filter(r => r.currency === 'KZT').map(r => String(r.id)));
  const active = new Set((await tx`SELECT id,kind FROM moneytwin.mt_categories WHERE active`).map(r => `${r.id}:${r.kind}`));
  const account = value => {
    const found = typeof value === 'string' ? created[value] : String(id(value));
    if (!owned.has(found)) throw new ApiError('Выберите свои счета для выписки.');
    if (!tenge.has(found)) throw new ApiError(tengeOnly);
    return found;
  };
  const operations = [];
  const transfers = [];
  for (const raw of rows) {
    const row = object(raw);
    const value = amount(row.amount);
    const happenedOn = day(row.day);
    const memo = text(row.memo ?? '', 'Комментарий', 500, true);
    if (row.kind === 'transfer') {
      const source = account(row.source);
      const destination = account(row.destination);
      if (source === destination) throw new ApiError('Счёт карты и счёт для банкомата или депозита должны быть разными.');
      transfers.push({ user_id: user, source_id: source, destination_id: destination, amount_minor: value, happened_on: happenedOn, memo });
    } else if (kinds.includes(row.kind) && active.has(`${row.category_id}:${row.kind}`)) {
      operations.push({ user_id: user, account_id: account(row.account), category_id: String(row.category_id), kind: row.kind,
        amount_minor: value, happened_on: happenedOn, memo });
    } else {
      throw new ApiError('У каждой строки дохода или расхода должна быть активная категория своего типа.');
    }
  }
  for (let i = 0; i < operations.length; i += 500) {
    await tx`INSERT INTO moneytwin.mt_operations ${tx(operations.slice(i, i + 500),
      'user_id', 'account_id', 'category_id', 'kind', 'amount_minor', 'happened_on', 'memo')}`;
  }
  for (let i = 0; i < transfers.length; i += 500) {
    await tx`INSERT INTO moneytwin.mt_transfers ${tx(transfers.slice(i, i + 500),
      'user_id', 'source_id', 'destination_id', 'amount_minor', 'happened_on', 'memo')}`;
  }
  for (const raw of rules) {
    const rule = object(raw);
    const pattern = typeof rule.pattern === 'string' ? rule.pattern.trim().slice(0, 200) : '';
    if (pattern && kinds.includes(rule.kind) && active.has(`${rule.category_id}:${rule.kind}`)) {
      await tx`INSERT INTO moneytwin.mt_import_rules(user_id,pattern,kind,category_id)
        VALUES (${user},${pattern},${rule.kind},${String(rule.category_id)})
        ON CONFLICT (user_id,pattern,kind) DO UPDATE SET category_id=excluded.category_id`;
    }
  }
  for (const source of new Set(transfers.map(t => t.source_id))) {
    if (await accountBalance(tx, user, source) < 0n) {
      const [row] = await tx`SELECT name FROM moneytwin.mt_accounts WHERE id=${source}`;
      throw new ApiError(`После импорта на счёте «${row.name}» получится минус. Проверьте его начальный остаток или выберите другой счёт.`);
    }
  }
  await removeInbox(tx, user, args.inbox); // разобранные черновики «Входящих» удаляются в той же транзакции
  return { operations: operations.length, transfers: transfers.length, accounts: created };
}

// Изменение сразу многих доходов и расходов, как Store.update_operations.
async function updateOperations(tx, user, args) {
  const ids = Array.isArray(args.ids) ? [...new Set(args.ids.map(value => id(value)))] : [];
  if (ids.length === 0 || ids.length > 1000) throw new ApiError('Выберите от 1 до 1000 операций.');
  const category = id(args.category_id, true);
  const account = id(args.account_id, true);
  const happenedOn = args.day == null ? null : day(args.day);
  if (category === null && account === null && happenedOn === null) {
    throw new ApiError('Выберите, что изменить: категорию, счёт или дату.');
  }
  const rows = await tx`SELECT id,kind,goal_id FROM moneytwin.mt_operations WHERE user_id=${user} AND id IN ${tx(ids)} FOR UPDATE`;
  if (rows.length !== ids.length || rows.some(r => r.goal_id !== null)) {
    throw new ApiError('Изменить сразу можно только свои доходы и расходы. Обновите список.');
  }
  if (category !== null) {
    const [row] = await tx`SELECT kind,active FROM moneytwin.mt_categories WHERE id=${category}`;
    const chosen = new Set(rows.map(r => r.kind));
    if (!row || !row.active || chosen.size !== 1 || !chosen.has(row.kind)) {
      throw new ApiError('Категорию можно сменить, только если все выбранные записи одного типа, а категория этого типа активна.');
    }
  }
  if (account !== null) {
    const target = await accountCurrency(tx, user, account);
    const sources = await tx`SELECT DISTINCT a.currency FROM moneytwin.mt_operations o JOIN moneytwin.mt_accounts a ON a.id=o.account_id
      WHERE o.user_id=${user} AND o.id IN ${tx(ids)}`;
    if (sources.length !== 1 || sources[0].currency !== target) throw new ApiError('Перенести записи можно только на счёт в той же валюте.');
  }
  await tx`UPDATE moneytwin.mt_operations SET category_id=coalesce(${category}::bigint,category_id),
      account_id=coalesce(${account}::bigint,account_id),happened_on=coalesce(${happenedOn}::date,happened_on)
    WHERE user_id=${user} AND id IN ${tx(ids)}`;
  return ids.length;
}

// Резервная копия: те же разделы, что у Store.backup (moneytwin/backup.py собирает из них файл).
async function backup(tx, user) {
  return {
    accounts: await tx`SELECT id AS key,name,kind,opening_minor AS opening,currency,shared FROM moneytwin.mt_accounts
      WHERE user_id=${user} ORDER BY id`,
    goals: await tx`SELECT id AS key,name,target_minor AS target,saved_minor AS saved,due_on AS due
      FROM moneytwin.mt_goals WHERE user_id=${user} ORDER BY id`,
    operations: await tx`SELECT o.kind,o.amount_minor AS amount,o.foreign_minor AS foreign,o.happened_on AS day,c.name AS category,o.account_id AS account,
        o.goal_id AS goal,o.memo FROM moneytwin.mt_operations o LEFT JOIN moneytwin.mt_categories c ON c.id=o.category_id
      WHERE o.user_id=${user} ORDER BY o.id`,
    transfers: await tx`SELECT source_id AS source,destination_id AS destination,amount_minor AS amount,received_minor AS received,
        happened_on AS day,memo
      FROM moneytwin.mt_transfers WHERE user_id=${user} ORDER BY id`,
    budgets: await tx`SELECT c.name AS category,b.month,b.limit_minor AS amount FROM moneytwin.mt_budgets b
      JOIN moneytwin.mt_categories c ON c.id=b.category_id WHERE b.user_id=${user} ORDER BY b.month,c.name`,
    recurring: await tx`SELECT r.name,r.kind,r.amount_minor AS amount,c.name AS category,r.account_id AS account,r.cadence,
        r.next_on,r.anchor_day FROM moneytwin.mt_recurring r JOIN moneytwin.mt_categories c ON c.id=r.category_id
      WHERE r.user_id=${user} ORDER BY r.id`,
    rules: await tx`SELECT r.pattern,r.kind,c.name AS category FROM moneytwin.mt_import_rules r
      JOIN moneytwin.mt_categories c ON c.id=r.category_id WHERE r.user_id=${user} ORDER BY r.pattern,r.kind`,
  };
}

const backupLimits = { accounts: 100, goals: 200, operations: 20000, transfers: 20000, budgets: 5000, recurring: 500, rules: 3000 };
const brokenBackup = 'Файл не похож на резервную копию MoneyTwin или повреждён.';

// Восстановление: заменяет все записи пользователя данными копии в одной транзакции, проверки как в parse_backup.
async function restoreBackup(tx, user, args) {
  const data = object(args.data);
  const check = (condition, message = brokenBackup) => { if (!condition) throw new ApiError(message); };
  const guard = fn => { try { return fn(); } catch (error) { throw error instanceof ApiError ? new ApiError(brokenBackup) : error; } };
  check(data.format === 'moneytwin-backup');
  check(data.version === 1 || data.version === 2, 'Эта копия сделана другой версией MoneyTwin.');
  for (const [name, limit] of Object.entries(backupLimits)) {
    check(Array.isArray(data[name]) && data[name].length <= limit && data[name].every(item => item && typeof item === 'object'));
  }
  const accountKeys = new Set();
  const names = new Set();
  const currencyOf = new Map();
  for (const a of data.accounts) {
    const key = guard(() => id(a.key));
    const name = guard(() => text(a.name, 'Счёт', 100));
    check(!accountKeys.has(key) && !names.has(name.toLowerCase()), 'В копии повторяются счета.');
    guard(() => { option(a.kind, accountKinds, 'Тип'); amount(a.opening, 0); });
    a.currency = a.currency ?? 'KZT';
    a.shared = a.shared ?? false;
    check(currencies.includes(a.currency) && typeof a.shared === 'boolean');
    accountKeys.add(key);
    currencyOf.set(key, a.currency);
    names.add(name.toLowerCase());
  }
  const optionalAmount = value => value == null ? null : guard(() => amount(value));
  const saved = new Map();
  for (const g of data.goals) {
    const key = guard(() => id(g.key));
    check(!saved.has(key));
    guard(() => { text(g.name, 'Цель', 100); amount(g.target); day(g.due); });
    saved.set(key, BigInt(guard(() => amount(g.saved, 0))));
  }
  const account = value => { check(accountKeys.has(value)); return value; };
  for (const o of data.operations) {
    guard(() => { option(o.kind, [...kinds, ...goalKinds], 'Тип'); amount(o.amount); day(o.day); text(o.memo ?? '', 'Комментарий', 500, true); });
    account(o.account);
    o.foreign = optionalAmount(o.foreign);
    check((currencyOf.get(o.account) !== 'KZT') === (o.foreign !== null) && (kinds.includes(o.kind) || o.foreign === null));
    if (kinds.includes(o.kind)) {
      check(o.goal == null);
      guard(() => text(o.category, 'Категория', 100));
    } else {
      check(saved.has(o.goal));
      saved.set(o.goal, saved.get(o.goal) + (o.kind === 'to_goal' ? 1n : -1n) * BigInt(o.amount));
    }
  }
  for (const [key, value] of saved) {
    const goal = data.goals.find(g => g.key === key);
    check(value >= 0n, `В копии из цели «${goal.name.trim()}» снято больше, чем отложено.`);
  }
  for (const t of data.transfers) {
    check(account(t.source) !== account(t.destination));
    guard(() => { amount(t.amount); day(t.day); text(t.memo ?? '', 'Комментарий', 500, true); });
    t.received = optionalAmount(t.received);
    const pair = new Set([currencyOf.get(t.source), currencyOf.get(t.destination)]);
    check((pair.size === 1) === (t.received === null) && (pair.size === 1 || pair.has('KZT')));
  }
  const budgetKeys = new Set();
  for (const b of data.budgets) {
    const first = guard(() => day(b.month));
    const key = `${guard(() => text(b.category, 'Категория', 100)).toLowerCase()}|${first}`;
    check(first.endsWith('-01') && !budgetKeys.has(key));
    guard(() => amount(b.amount));
    budgetKeys.add(key);
  }
  for (const r of data.recurring) {
    guard(() => { text(r.name, 'Платёж', 100); option(r.kind, kinds, 'Тип'); amount(r.amount); text(r.category, 'Категория', 100);
      option(r.cadence, cadences, 'Периодичность'); day(r.next_on); integer(r.anchor_day, 'День', 1, 31); });
    check(currencyOf.get(account(r.account)) === 'KZT');
  }
  const ruleKeys = new Set();
  for (const r of data.rules) {
    const key = `${guard(() => text(r.pattern, 'Правило', 200))}|${guard(() => option(r.kind, kinds, 'Тип'))}`;
    guard(() => text(r.category, 'Категория', 100));
    check(!ruleKeys.has(key));
    ruleKeys.add(key);
  }

  const known = new Map((await tx`SELECT id,name,kind FROM moneytwin.mt_categories`).map(r => [`${r.name.toLowerCase()}|${r.kind}`, String(r.id)]));
  const category = (name, kind) => {
    const found = known.get(`${name.trim().toLowerCase()}|${kind}`);
    if (!found) throw new ApiError(`Категории «${name.trim()}» нет в этой базе.`);
    return found;
  };
  await tx`DELETE FROM moneytwin.mt_recurring WHERE user_id=${user}`;
  await tx`DELETE FROM moneytwin.mt_import_rules WHERE user_id=${user}`;
  await tx`DELETE FROM moneytwin.mt_transfers WHERE user_id=${user}`;
  await tx`DELETE FROM moneytwin.mt_operations WHERE user_id=${user}`;
  await tx`DELETE FROM moneytwin.mt_goals WHERE user_id=${user}`;
  await tx`DELETE FROM moneytwin.mt_budgets WHERE user_id=${user}`;
  await tx`DELETE FROM moneytwin.mt_accounts WHERE user_id=${user}`;
  const accounts = new Map();
  for (const a of data.accounts) {
    const name = a.name.trim();
    const [row] = await tx`INSERT INTO moneytwin.mt_accounts(user_id,name,name_key,kind,opening_minor,currency,shared)
      VALUES (${user},${name},${name.toLowerCase()},${a.kind},${a.opening},${a.currency},${a.shared}) RETURNING id`;
    accounts.set(a.key, String(row.id));
  }
  const goals = new Map();
  for (const g of data.goals) {
    const [row] = await tx`INSERT INTO moneytwin.mt_goals(user_id,name,target_minor,saved_minor,due_on)
      VALUES (${user},${g.name.trim()},${g.target},${g.saved},${g.due}) RETURNING id`;
    goals.set(g.key, String(row.id));
  }
  const insert = async (write, rows) => {
    for (let i = 0; i < rows.length; i += 500) await write(rows.slice(i, i + 500));
  };
  await insert(rows => tx`INSERT INTO moneytwin.mt_operations ${tx(rows,
    'user_id', 'kind', 'amount_minor', 'foreign_minor', 'happened_on', 'account_id', 'category_id', 'goal_id', 'memo')}`, data.operations.map(o => ({
    user_id: user, kind: o.kind, amount_minor: o.amount, foreign_minor: o.foreign, happened_on: o.day, account_id: accounts.get(o.account),
    category_id: kinds.includes(o.kind) ? category(o.category, o.kind) : null,
    goal_id: kinds.includes(o.kind) ? null : goals.get(o.goal), memo: (o.memo ?? '').trim(),
  })));
  await insert(rows => tx`INSERT INTO moneytwin.mt_transfers ${tx(rows,
    'user_id', 'source_id', 'destination_id', 'amount_minor', 'received_minor', 'happened_on', 'memo')}`, data.transfers.map(t => ({
    user_id: user, source_id: accounts.get(t.source), destination_id: accounts.get(t.destination), amount_minor: t.amount,
    received_minor: t.received,
    happened_on: t.day, memo: (t.memo ?? '').trim(),
  })));
  await insert(rows => tx`INSERT INTO moneytwin.mt_budgets ${tx(rows, 'user_id', 'category_id', 'month', 'limit_minor')}`,
    data.budgets.map(b => ({
    user_id: user, category_id: category(b.category, 'expense'), month: b.month, limit_minor: b.amount,
  })));
  await insert(rows => tx`INSERT INTO moneytwin.mt_recurring ${tx(rows,
    'user_id', 'name', 'kind', 'amount_minor', 'category_id', 'account_id', 'cadence', 'next_on', 'anchor_day')}`, data.recurring.map(r => ({
    user_id: user, name: r.name.trim(), kind: r.kind, amount_minor: r.amount, category_id: category(r.category, r.kind),
    account_id: accounts.get(r.account), cadence: r.cadence, next_on: r.next_on, anchor_day: r.anchor_day,
  })));
  await insert(rows => tx`INSERT INTO moneytwin.mt_import_rules ${tx(rows, 'user_id', 'pattern', 'kind', 'category_id')}`,
    data.rules.map(r => ({
    user_id: user, pattern: r.pattern.trim(), kind: r.kind, category_id: category(r.category, r.kind),
  })));
  return Object.fromEntries(Object.keys(backupLimits).map(name => [name, data[name].length]));
}

async function saveRecurring(tx, user, args) {
  const recurring = id(args.recurring_id, true);
  const name = text(args.name, 'Название платежа', 100);
  const kind = option(args.kind, kinds, 'Тип платежа');
  const value = amount(args.amount);
  const category = id(args.category_id);
  const account = id(args.account_id);
  const cadence = option(args.cadence, cadences, 'Периодичность');
  const nextOn = day(args.next_on);
  const previous = recurring === null ? null : found(await tx`
    SELECT category_id FROM moneytwin.mt_recurring WHERE id=${recurring} AND user_id=${user} FOR UPDATE`, 'Платёж');
  const [categoryRow] = await tx`SELECT active FROM moneytwin.mt_categories WHERE id=${category} AND kind=${kind}`;
  if (!categoryRow || (!categoryRow.active && String(previous?.category_id) !== String(category))) {
    throw new ApiError('Выберите активную категорию выбранного типа.');
  }
  await tengeAccount(tx, user, account);
  const anchor = Number(nextOn.slice(8, 10));
  if (recurring === null) {
    const [row] = await tx`INSERT INTO moneytwin.mt_recurring(user_id,name,kind,amount_minor,category_id,account_id,cadence,next_on,anchor_day)
      VALUES (${user},${name},${kind},${value},${category},${account},${cadence},${nextOn},${anchor}) RETURNING id`;
    return row.id;
  }
  await tx`UPDATE moneytwin.mt_recurring SET name=${name},kind=${kind},amount_minor=${value},category_id=${category},
    account_id=${account},cadence=${cadence},next_on=${nextOn},anchor_day=${anchor} WHERE id=${recurring} AND user_id=${user}`;
  return recurring;
}

async function recurringDue(tx, user, args) {
  const recurring = id(args.recurring_id);
  const due = day(args.due);
  const item = found(await tx`SELECT r.*,c.active FROM moneytwin.mt_recurring r JOIN moneytwin.mt_categories c ON c.id=r.category_id
    WHERE r.id=${recurring} AND r.user_id=${user} FOR UPDATE OF r`, 'Платёж');
  if (item.next_on !== due) throw new ApiError('Этот срок уже отмечен. Обновите экран «Платежи».', 409);
  return { item, due };
}

async function payRecurring(tx, user, args) {
  const value = amount(args.amount);
  const happenedOn = day(args.day);
  const account = id(args.account_id);
  const { item, due } = await recurringDue(tx, user, args);
  if (!item.active) throw new ApiError('Категория платежа в архиве. Выберите другую категорию в настройках платежа.');
  await tengeAccount(tx, user, account);
  const [row] = await tx`INSERT INTO moneytwin.mt_operations(user_id,kind,amount_minor,happened_on,category_id,account_id,memo)
    VALUES (${user},${item.kind},${value},${happenedOn},${item.category_id},${account},${item.name}) RETURNING id`;
  await tx`UPDATE moneytwin.mt_recurring SET next_on=${nextDue(due, item.cadence, item.anchor_day)} WHERE id=${item.id}`;
  return row.id;
}

async function saveGoal(tx, user, args) {
  const goal = id(args.goal_id, true);
  const name = text(args.name, 'Название цели', 100);
  const target = amount(args.target);
  const due = day(args.due);
  if (goal === null) {
    await tx`INSERT INTO moneytwin.mt_goals(user_id,name,target_minor,saved_minor,due_on) VALUES (${user},${name},${target},0,${due})`;
  } else {
    found(await tx`UPDATE moneytwin.mt_goals SET name=${name},target_minor=${target},due_on=${due}
      WHERE id=${goal} AND user_id=${user} RETURNING id`, 'Цель');
  }
  return null;
}

async function saveBudget(tx, user, args) {
  const category = id(args.category_id);
  const start = month(args.month);
  const limit = amount(args.limit);
  const [row] = await tx`SELECT c.active, b.category_id AS existing FROM moneytwin.mt_categories c
    LEFT JOIN moneytwin.mt_budgets b ON b.category_id=c.id AND b.user_id=${user} AND b.month=${start}
    WHERE c.id=${category} AND c.kind='expense'`;
  if (!row || (!row.active && row.existing === null)) throw new ApiError('Выберите активную категорию расходов.');
  await tx`INSERT INTO moneytwin.mt_budgets(user_id,category_id,month,limit_minor)
    VALUES (${user},${category},${start},${limit})
    ON CONFLICT (user_id,category_id,month) DO UPDATE SET limit_minor=excluded.limit_minor`;
  return null;
}

export const records = {
  async profile(tx, user) {
    return found(await tx`SELECT id,name,login,email,role,theme,email_verified_at IS NOT NULL AS email_verified,ai_enabled
      FROM moneytwin.mt_users WHERE id=${user} AND active`, 'Профиль', 401);
  },

  async change_profile(tx, user, args) {
    const name = text(args.name, 'Имя', 100);
    const address = email(args.email);
    // Новый адрес нужно подтвердить заново.
    await tx`UPDATE moneytwin.mt_users SET name=${name},email=${address},
      email_verified_at=CASE WHEN email=${address} THEN email_verified_at END WHERE id=${user}`;
    return null;
  },

  async set_theme(tx, user, args) {
    const theme = option(args.theme, ['dark', 'light'], 'Тема');
    await tx`UPDATE moneytwin.mt_users SET theme=${theme} WHERE id=${user}`;
    return null;
  },

  async categories(tx, _user, args) {
    const kind = args.kind == null ? null : option(args.kind, kinds, 'Тип категории');
    const onlyActive = args.active_only !== false;
    return tx`SELECT id,name,kind,active FROM moneytwin.mt_categories WHERE (${kind}::text IS NULL OR kind=${kind})
      AND (NOT ${onlyActive} OR active) ORDER BY name`;
  },

  async accounts(tx, user) {
    return tx`SELECT a.id,a.name,a.kind,a.currency,a.shared,a.opening_minor,
      a.opening_minor + coalesce((SELECT sum(m.change_minor) FROM moneytwin.mt_account_moves m
        WHERE m.account_id=a.id AND m.user_id=a.user_id),0) AS balance,
      coalesce((SELECT sum(CASE WHEN o.kind='to_goal' THEN o.amount_minor ELSE -o.amount_minor END)
        FROM moneytwin.mt_operations o WHERE o.account_id=a.id AND o.user_id=a.user_id
        AND o.kind IN ('to_goal','from_goal')),0) AS in_goals
      FROM moneytwin.mt_accounts a WHERE a.user_id=${user} ORDER BY a.id`;
  },

  async save_account(tx, user, args) {
    const account = id(args.account_id, true);
    const name = text(args.name, 'Название счёта', 100);
    const key = name.toLowerCase();
    const kind = option(args.kind, accountKinds, 'Тип счёта');
    const opening = amount(args.opening, 0);
    const currency = option(args.currency ?? 'KZT', currencies, 'Валюта');
    const shared = args.shared ?? false;
    if (typeof shared !== 'boolean') throw new ApiError('Проверьте поле «Видно семье».');
    if (account === null) {
      await tx`INSERT INTO moneytwin.mt_accounts(user_id,name,name_key,kind,opening_minor,currency,shared)
        VALUES (${user},${name},${key},${kind},${opening},${currency},${shared})`;
      return null;
    }
    const old = found(await tx`SELECT currency FROM moneytwin.mt_accounts WHERE id=${account} AND user_id=${user} FOR UPDATE`, 'Счёт');
    if (old.currency !== currency) {
      const [used] = await tx`SELECT (EXISTS (SELECT 1 FROM moneytwin.mt_operations WHERE user_id=${user} AND account_id=${account})
        OR EXISTS (SELECT 1 FROM moneytwin.mt_transfers WHERE user_id=${user} AND ${account} IN (source_id,destination_id))
        OR EXISTS (SELECT 1 FROM moneytwin.mt_recurring WHERE user_id=${user} AND account_id=${account})) AS used`;
      if (used.used) throw new ApiError('Валюту можно сменить только у счёта без записей.');
    }
    await tx`UPDATE moneytwin.mt_accounts SET name=${name},name_key=${key},kind=${kind},opening_minor=${opening},currency=${currency},
      shared=${shared} WHERE id=${account} AND user_id=${user}`;
    return null;
  },

  async account_usage(tx, user, args) {
    return accountUsage(tx, user, id(args.account_id));
  },

  delete_account: deleteAccount,

  async operations(tx, user, args) {
    const start = args.month == null ? null : month(args.month);
    const kind = args.kind == null ? null : option(args.kind, [...kinds, ...goalKinds, 'transfer'], 'Тип операции');
    const category = id(args.category_id, true);
    const account = id(args.account_id, true);
    const search = text(args.query ?? '', 'Поиск', 500, true);
    return tx`SELECT o.* FROM moneytwin.mt_activity o
      WHERE o.user_id=${user} AND (${start}::date IS NULL OR
        (o.happened_on >= ${start}::date AND o.happened_on < ${start}::date + interval '1 month'))
        AND (${kind}::text IS NULL OR o.kind=${kind}) AND (${category}::bigint IS NULL OR o.category_id=${category})
        AND (${account}::bigint IS NULL OR o.account_id=${account} OR o.destination_id=${account}) AND (${search}='' OR
        position(lower(${search}) in lower(concat_ws(' ',o.memo,o.category,o.account,abs(o.id)::text))) > 0)
      ORDER BY o.happened_on DESC,abs(o.id) DESC,o.id DESC`;
  },

  save_operation: saveOperation,

  async delete_operation(tx, user, args) {
    const row = found(await tx`DELETE FROM moneytwin.mt_operations WHERE id=${id(args.operation_id)} AND user_id=${user}
      RETURNING goal_id`, 'Операция');
    if (row.goal_id !== null && await goalSaved(tx, user, row.goal_id) < 0n) {
      throw new ApiError('После удаления в цели получится отрицательная сумма. Сначала удалите снятие из этой цели.');
    }
    return null;
  },

  save_transfer: saveTransfer,

  async delete_transfer(tx, user, args) {
    const row = found(await tx`DELETE FROM moneytwin.mt_transfers WHERE id=${id(args.transfer_id)} AND user_id=${user}
      RETURNING destination_id`, 'Перевод');
    if (await accountBalance(tx, user, row.destination_id) < 0n) {
      throw new ApiError('После удаления на счёте зачисления получится минус. Сначала измените его расходы.');
    }
    return null;
  },

  async summary(tx, user, args) {
    const start = month(args.month);
    const [row] = await tx`WITH totals AS (
        SELECT coalesce(sum(amount_minor) FILTER (WHERE kind='income' AND happened_on >= ${start}::date
          AND happened_on < ${start}::date + interval '1 month'),0) AS income,
        coalesce(sum(amount_minor) FILTER (WHERE kind='expense' AND happened_on >= ${start}::date
          AND happened_on < ${start}::date + interval '1 month'),0) AS expense,
        coalesce(sum(CASE WHEN kind IN ('income','from_goal') THEN amount_minor ELSE -amount_minor END),0) AS net,
        coalesce(sum(CASE WHEN kind='to_goal' THEN amount_minor WHEN kind='from_goal' THEN -amount_minor ELSE 0 END),0) AS in_goals
        FROM moneytwin.mt_operations WHERE user_id=${user}
      )
      SELECT income,expense,net,in_goals FROM totals`;
    // free — только счета в тенге; валютные остатки приложение оценивает по курсу НБ РК (value_summary в finance.py).
    const balances = await tx`SELECT a.currency,sum(a.opening_minor + coalesce((SELECT sum(m.change_minor) FROM moneytwin.mt_account_moves m
        WHERE m.account_id=a.id AND m.user_id=a.user_id),0)) AS balance FROM moneytwin.mt_accounts a WHERE a.user_id=${user}
      GROUP BY a.currency ORDER BY a.currency`;
    const samples = await tx`SELECT DISTINCT ON (a.currency) a.currency,o.amount_minor AS tenge,o.foreign_minor AS units
      FROM moneytwin.mt_operations o JOIN moneytwin.mt_accounts a ON a.id=o.account_id
      WHERE o.user_id=${user} AND o.foreign_minor IS NOT NULL ORDER BY a.currency,o.happened_on DESC,o.id DESC`;
    row.free = balances.find(b => b.currency === 'KZT')?.balance ?? '0';
    row.foreign = balances.filter(b => b.currency !== 'KZT').map(b => {
      const sample = samples.find(s => s.currency === b.currency);
      return { currency: b.currency, balance: b.balance, tenge: sample?.tenge ?? null, units: sample?.units ?? null };
    });
    return row;
  },

  async goals(tx, user) {
    const rows = await tx`SELECT g.id,g.name,g.target_minor,g.due_on,g.saved_minor AS initial_minor,
        coalesce(sum(CASE WHEN o.kind='to_goal' THEN o.amount_minor ELSE -o.amount_minor END),0) AS moved_minor
      FROM moneytwin.mt_goals g LEFT JOIN moneytwin.mt_operations o ON o.goal_id=g.id AND o.user_id=g.user_id
      WHERE g.user_id=${user} GROUP BY g.id ORDER BY g.due_on,g.id`;
    const sources = await tx`SELECT o.goal_id,a.name,
        sum(CASE WHEN o.kind='to_goal' THEN o.amount_minor ELSE -o.amount_minor END) AS amount
      FROM moneytwin.mt_operations o JOIN moneytwin.mt_accounts a ON a.id=o.account_id AND a.user_id=o.user_id
      WHERE o.user_id=${user} AND o.goal_id IS NOT NULL GROUP BY o.goal_id,a.id,a.name ORDER BY a.id`;
    return rows.map(row => ({
      ...row,
      saved_minor: String(BigInt(row.initial_minor) + BigInt(row.moved_minor)),
      sources: sources.filter(source => String(source.goal_id) === String(row.id) && BigInt(source.amount) !== 0n)
        .map(source => ({ name: source.name, amount: String(source.amount) })),
    }));
  },

  save_goal: saveGoal,

  save_goal_move: saveGoalMove,

  async delete_goal(tx, user, args) {
    // Переводы цели удаляются каскадом, деньги возвращаются на счета.
    found(await tx`DELETE FROM moneytwin.mt_goals WHERE id=${id(args.goal_id)} AND user_id=${user} RETURNING id`, 'Цель');
    return null;
  },

  async budgets(tx, user, args) {
    const start = month(args.month);
    return tx`SELECT b.category_id,c.name AS category,b.limit_minor,coalesce(sum(o.amount_minor),0) AS spent
      FROM moneytwin.mt_budgets b JOIN moneytwin.mt_categories c ON c.id=b.category_id
      LEFT JOIN moneytwin.mt_operations o ON o.user_id=b.user_id AND o.category_id=b.category_id AND o.kind='expense'
      AND o.happened_on >= ${start}::date AND o.happened_on < ${start}::date + interval '1 month'
      WHERE b.user_id=${user} AND b.month=${start} GROUP BY b.category_id,c.name,b.limit_minor ORDER BY c.name`;
  },

  save_budget: saveBudget,

  async recurring(tx, user) {
    return tx`SELECT r.id,r.name,r.kind,r.amount_minor,r.category_id,c.name AS category,r.account_id,a.name AS account,
        r.cadence,r.next_on,r.anchor_day FROM moneytwin.mt_recurring r
      JOIN moneytwin.mt_categories c ON c.id=r.category_id
      JOIN moneytwin.mt_accounts a ON a.id=r.account_id AND a.user_id=r.user_id
      WHERE r.user_id=${user} ORDER BY r.next_on,r.id`;
  },

  save_recurring: saveRecurring,

  async delete_recurring(tx, user, args) {
    found(await tx`DELETE FROM moneytwin.mt_recurring WHERE id=${id(args.recurring_id)} AND user_id=${user} RETURNING id`, 'Платёж');
    return null;
  },

  pay_recurring: payRecurring,

  async skip_recurring(tx, user, args) {
    const { item, due } = await recurringDue(tx, user, args);
    await tx`UPDATE moneytwin.mt_recurring SET next_on=${nextDue(due, item.cadence, item.anchor_day)} WHERE id=${item.id}`;
    return null;
  },

  async monthly_totals(tx, user, args) {
    const end = month(args.month);
    const count = integer(args.count ?? 3, 'Число месяцев', 1, 24);
    return tx`SELECT date_trunc('month',happened_on)::date AS month,
        coalesce(sum(amount_minor) FILTER (WHERE kind='income'),0) AS income,
        coalesce(sum(amount_minor) FILTER (WHERE kind='expense'),0) AS expense
      FROM moneytwin.mt_operations WHERE user_id=${user}
        AND happened_on >= ${end}::date - make_interval(months => ${count}::int) AND happened_on < ${end}::date
      GROUP BY 1 ORDER BY 1`;
  },

  async category_months(tx, user, args) {
    const last = month(args.month);
    const count = integer(args.count ?? 6, 'Число месяцев', 1, 24);
    return tx`SELECT date_trunc('month',o.happened_on)::date AS month,o.kind,o.category_id,c.name AS category,
        sum(o.amount_minor) AS total
      FROM moneytwin.mt_operations o JOIN moneytwin.mt_categories c ON c.id=o.category_id
      WHERE o.user_id=${user} AND o.kind IN ('income','expense')
        AND o.happened_on >= ${last}::date - make_interval(months => ${count}::int - 1)
        AND o.happened_on < ${last}::date + interval '1 month'
      GROUP BY 1,2,3,4 ORDER BY 1,4`;
  },

  async import_rules(tx, user) {
    return tx`SELECT pattern,kind,category_id FROM moneytwin.mt_import_rules WHERE user_id=${user}`;
  },

  import_statement: importStatement,

  update_operations: updateOperations,

  backup,

  restore_backup: restoreBackup,

  async delete_budget(tx, user, args) {
    await tx`DELETE FROM moneytwin.mt_budgets WHERE user_id=${user} AND category_id=${id(args.category_id)} AND month=${month(args.month)}`;
    return null;
  },
};
