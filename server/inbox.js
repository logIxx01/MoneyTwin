import { log, requireAdmin } from './admin.js';
import { aiDrafts } from './ai.js';
import { digest } from './security.js';
import { ApiError, amount, day, id, option, text } from './validation.js';

// «Входящие»: черновики доходов и расходов с телефона. Те же правила, что у Store в moneytwin/storage.py.
const LIMIT = 300;
const kinds = ['income', 'expense'];
const codeLetters = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';

// Сегодня по времени Казахстана (UTC+5): сообщения приходят в функцию со временем UTC.
export function today() {
  return new Date(Date.now() + 5 * 3600e3).toISOString().slice(0, 10);
}

function shift(value, days) {
  const date = new Date(value + 'T00:00:00Z');
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

function money(minor) {
  const whole = String(Math.floor(minor / 100)).replace(/\B(?=(\d{3})+(?!\d))/g, ' ');
  const cents = minor % 100;
  return `${whole}${cents ? ',' + String(cents).padStart(2, '0') : ''} ₸`;
}

function dayText(value) {
  const now = today();
  if (value === now) return 'сегодня';
  if (value === shift(now, -1)) return 'вчера';
  return `${value.slice(8, 10)}.${value.slice(5, 7)}.${value.slice(0, 4)}`;
}

function describe(row) {
  const parts = [`${row.kind === 'income' ? 'Доход' : 'Расход'} ${money(Number(row.amount_minor))}`];
  if (row.memo) parts.push(row.memo);
  parts.push(dayText(String(row.happened_on)));
  return parts.join(' · ');
}

// Разбор строки из Telegram: «кофе 1500», «такси 2 400 вчера», «+250000 зарплата», «обед 3,5к 09.12».
// Сумма — число со знаком или последнее число в строке; «к» после числа — тысячи. Остальное — комментарий.
export function parseMessage(raw, now = today()) {
  const hint = 'Напишите сумму и на что: «кофе 1500», «такси 2400 вчера». Доход — со знаком плюс: «+250000 зарплата».';
  if (typeof raw !== 'string' || !raw.trim()) throw new ApiError(hint);
  if (raw.length > 300) throw new ApiError('Слишком длинное сообщение: до 300 символов.');
  let rest = ` ${raw.replace(/\s+/g, ' ').trim()} `;
  let happened = now;
  let kind = null;
  const relative = { 'сегодня': 0, 'вчера': -1, 'позавчера': -2 };
  rest = rest.replace(/ (сегодня|позавчера|вчера)(?=[ ,.!])/iu, (_, word) => {
    happened = shift(now, relative[word.toLowerCase()]);
    return ' ';
  });
  rest = rest.replace(/ (доход|расход)(?=[ ,.:!])/iu, (_, word) => {
    kind = word.toLowerCase() === 'доход' ? 'income' : 'expense';
    return ' ';
  });
  rest = rest.replace(/(\d)\s?(₸|тг\.?|тенге|kzt)(?=[ ,.!]|$)/giu, '$1').replace(/ (₸|тг\.?|тенге|kzt)(?=[ ,.!])/giu, ' ');
  const numbers = [];
  const pattern = / ([+\-−]?)(\d{1,3}(?: \d{3})+|\d+)(?:[.,](\d{1,2}))? ?(к|k|тыс\.?)?(?=[ ,!?;:]|\.(?= |$))/giu;
  for (const match of rest.matchAll(pattern)) {
    numbers.push({ start: match.index, end: match.index + match[0].length, sign: match[1], whole: match[2],
      cents: match[3], thousands: Boolean(match[4]) });
  }
  // Дата 09.12 или 09.12.2026 — только если в строке есть ещё одно число для суммы.
  const datePattern = / (\d{1,2})[./](\d{1,2})(?:[./](\d{4}|\d{2}))?(?=[ ,!])/gu;
  for (const match of rest.matchAll(datePattern)) {
    const year = match[3] ? (match[3].length === 2 ? 2000 + Number(match[3]) : Number(match[3])) : Number(now.slice(0, 4));
    const value = `${year}-${match[2].padStart(2, '0')}-${match[1].padStart(2, '0')}`;
    let valid = true;
    try { day(value); } catch { valid = false; }
    const others = numbers.filter(n => n.end <= match.index || n.start >= match.index + match[0].length);
    if (valid && others.length) {
      happened = value;
      rest = rest.slice(0, match.index) + ' '.repeat(match[0].length) + rest.slice(match.index + match[0].length);
      numbers.splice(0, numbers.length, ...others);
      break;
    }
  }
  if (!numbers.length) throw new ApiError(`Не нашёл сумму. ${hint}`);
  const chosen = numbers.find(n => n.sign) ?? numbers[numbers.length - 1];
  let minor = Number(chosen.whole.replace(/ /g, '')) * 100 + (chosen.cents ? Number(chosen.cents.padEnd(2, '0')) : 0);
  if (chosen.thousands) minor *= 1000;
  if (!Number.isSafeInteger(minor) || minor <= 0 || minor > 99_999_999_999_999) throw new ApiError('Сумма должна быть больше нуля.');
  if (chosen.sign === '+') kind = 'income';
  else if (chosen.sign) kind = 'expense';
  let memo = (rest.slice(0, chosen.start) + ' ' + rest.slice(chosen.end)).replace(/\s+/g, ' ')
    .replace(/^[\s,.;:!\-—]+|[\s,.;:\-—]+$/g, '');
  memo = memo ? memo[0].toUpperCase() + memo.slice(1) : '';
  return { kind: kind ?? 'expense', amount: minor, day: day(happened), memo: memo.slice(0, 500) };
}

async function countInbox(tx, user) {
  const [row] = await tx`SELECT count(*)::int AS n FROM moneytwin.mt_inbox WHERE user_id=${user}`;
  return row.n;
}

export async function insertInbox(tx, user, entry) {
  await tx`SELECT pg_advisory_xact_lock(188210451, ${Number(user)}::int)`;
  const count = await countInbox(tx, user);
  if (count >= LIMIT) throw new ApiError(`Во входящих уже ${LIMIT} записей. Разберите их на компьютере.`, 409);
  const [row] = await tx`INSERT INTO moneytwin.mt_inbox(user_id,kind,amount_minor,happened_on,memo,source,ref)
    VALUES (${user},${entry.kind},${entry.amount},${entry.day},${entry.memo},${entry.source},${entry.ref ?? null})
    ON CONFLICT (user_id,ref) DO NOTHING RETURNING id`;
  return { id: row ? String(row.id) : null, count: count + (row ? 1 : 0) };
}

function inboxIds(value, allowEmpty = false) {
  const ids = Array.isArray(value) ? [...new Set(value.map(item => String(id(item))))] : null;
  if (!ids || ids.length > 3000 || (!ids.length && !allowEmpty)) throw new ApiError('Выберите записи из входящих.');
  return ids;
}

// Удаление разобранных черновиков в транзакции импорта (records.importStatement).
export async function removeInbox(tx, user, value) {
  const ids = inboxIds(value ?? [], true);
  if (ids.length) await tx`DELETE FROM moneytwin.mt_inbox WHERE user_id=${user} AND id IN ${tx(ids)}`;
}

async function bot(tx) {
  const [row] = await tx`SELECT username,updated_at FROM moneytwin.mt_telegram_bot WHERE id=1`;
  return row ?? null;
}

export function newLinkCode() {
  return Array.from(crypto.getRandomValues(new Uint8Array(10)), value => codeLetters[value % codeLetters.length]).join('');
}

export const inbox = {
  async inbox(tx, user) {
    return tx`SELECT id,kind,amount_minor,happened_on,memo,source,created_at FROM moneytwin.mt_inbox
      WHERE user_id=${user} ORDER BY happened_on,id`;
  },

  async inbox_count(tx, user) {
    return countInbox(tx, user);
  },

  // Черновик из формы по Wi-Fi. Telegram пишет черновики только через telegramWebhook.
  async add_inbox(tx, user, args) {
    return insertInbox(tx, user, { kind: option(args.kind, kinds, 'Тип'), amount: amount(args.amount), day: day(args.day),
      memo: text(args.memo ?? '', 'Комментарий', 500, true), source: option(args.source ?? 'wifi', ['wifi'], 'Источник') });
  },

  async delete_inbox(tx, user, args) {
    const ids = inboxIds(args.ids);
    await tx`DELETE FROM moneytwin.mt_inbox WHERE user_id=${user} AND id IN ${tx(ids)}`;
    return null;
  },

  async telegram(tx, user) {
    const current = await bot(tx);
    const [link] = await tx`SELECT 1 FROM moneytwin.mt_telegram_links WHERE user_id=${user}`;
    return { available: Boolean(current), bot: current?.username ?? null, linked: Boolean(link) };
  },

  // Одноразовый код привязки чата на 15 минут: /start КОД или ссылка t.me/<бот>?start=КОД.
  async telegram_code(tx, user) {
    const current = await bot(tx);
    if (!current) throw new ApiError('Telegram-бот ещё не подключён. Попросите администратора подключить его.');
    const code = newLinkCode();
    await tx`INSERT INTO moneytwin.mt_telegram_codes AS c(user_id,digest,expires_at)
      VALUES (${user},${await digest(code)},now() + interval '15 minutes')
      ON CONFLICT (user_id) DO UPDATE SET digest=excluded.digest,expires_at=excluded.expires_at`;
    return { code, bot: current.username, link: `https://t.me/${current.username}?start=${code}` };
  },

  async unlink_telegram(tx, user) {
    await tx`DELETE FROM moneytwin.mt_telegram_links WHERE user_id=${user}`;
    await tx`DELETE FROM moneytwin.mt_telegram_codes WHERE user_id=${user}`;
    return null;
  },

  async telegram_bot(tx, user) {
    await requireAdmin(tx, user);
    const current = await bot(tx);
    const [links] = await tx`SELECT count(*)::int AS n FROM moneytwin.mt_telegram_links`;
    return { bot: current?.username ?? null, updated_at: current?.updated_at ?? null, linked: links.n };
  },

  // Токен бота в облако не передаётся: программа сама вызывает setWebhook, а сюда присылает только секрет вебхука.
  async set_telegram_bot(tx, user, args) {
    const actor = await requireAdmin(tx, user);
    const username = text(args.username, 'Имя бота', 32);
    if (!/^[A-Za-z][A-Za-z0-9_]{3,31}$/.test(username)) throw new ApiError('Проверьте имя бота.');
    if (typeof args.secret !== 'string' || !/^[A-Za-z0-9_-]{32,256}$/.test(args.secret)) throw new ApiError('Проверьте секрет вебхука.');
    await tx`INSERT INTO moneytwin.mt_telegram_bot AS b(id,username,secret_digest) VALUES (1,${username},${await digest(args.secret)})
      ON CONFLICT (id) DO UPDATE SET username=excluded.username,secret_digest=excluded.secret_digest,updated_at=now()`;
    await log(tx, actor, 'Подключён Telegram-бот', '@' + username);
    return null;
  },

  async clear_telegram_bot(tx, user) {
    const actor = await requireAdmin(tx, user);
    const current = await bot(tx);
    await tx`DELETE FROM moneytwin.mt_telegram_bot WHERE id=1`;
    if (current) await log(tx, actor, 'Отключён Telegram-бот', '@' + current.username);
    return null;
  },
};

// --- Вебхук Telegram -------------------------------------------------------------------------

const help = 'Пишите траты одной строкой: «кофе 1500», «такси 2400 вчера», «обед 3,5к 09.12». '
  + 'Доход — со знаком плюс: «+250000 зарплата». Записи попадают во «Входящие» MoneyTwin на компьютере, '
  + 'там вы выберете категорию и счёт.\n/list — что во входящих\n/undo — удалить последнюю запись';

async function linkChat(tx, chat, code) {
  await tx`DELETE FROM moneytwin.mt_telegram_codes WHERE expires_at < now()`;
  const [found] = /^[A-Z0-9]{10}$/.test(code)
    ? await tx`DELETE FROM moneytwin.mt_telegram_codes WHERE digest=${await digest(code)} RETURNING user_id` : [];
  if (!found) return 'Код не подошёл или устарел. Создайте новый в MoneyTwin: «Профиль» → «Подключить Telegram».';
  const [user] = await tx`SELECT id,name FROM moneytwin.mt_users WHERE id=${found.user_id} AND active`;
  if (!user) return 'Аккаунт MoneyTwin заблокирован.';
  await tx`DELETE FROM moneytwin.mt_telegram_links WHERE chat_id=${chat} OR user_id=${user.id}`;
  await tx`INSERT INTO moneytwin.mt_telegram_links(user_id,chat_id) VALUES (${user.id},${chat})`;
  return `Готово, ${user.name}! Чат привязан к MoneyTwin.\n\n${help}`;
}

async function handleMessage(tx, chat, update, message) {
  const raw = typeof message.text === 'string' ? message.text.trim() : '';
  const command = raw.match(/^\/([a-z]+)(?:@\w+)?(?:\s+(.*))?$/i);
  if (command?.[1].toLowerCase() === 'start' && command[2]) return linkChat(tx, chat, command[2].trim().toUpperCase());
  const [user] = await tx`SELECT u.id,u.active,u.ai_enabled FROM moneytwin.mt_telegram_links l JOIN moneytwin.mt_users u ON u.id=l.user_id
    WHERE l.chat_id=${chat}`;
  if (!user) {
    return 'Этот чат ещё не привязан к MoneyTwin. В программе откройте «Профиль» → «Подключить Telegram» и отсканируйте код камерой телефона '
      + 'или отправьте сюда /start КОД.';
  }
  if (!user.active) return 'Аккаунт MoneyTwin заблокирован.';
  if (command) {
    const name = command[1].toLowerCase();
    if (name === 'undo') {
      const [last] = await tx`DELETE FROM moneytwin.mt_inbox WHERE id=(SELECT id FROM moneytwin.mt_inbox
          WHERE user_id=${user.id} AND source='telegram' ORDER BY id DESC LIMIT 1)
        RETURNING kind,amount_minor,happened_on,memo`;
      if (!last) return 'Удалять нечего: записей из Telegram во входящих нет.';
      return `Удалено: ${describe(last)}.\nВо входящих: ${await countInbox(tx, user.id)}.`;
    }
    if (name === 'list') {
      const rows = await tx`SELECT kind,amount_minor,happened_on,memo FROM moneytwin.mt_inbox WHERE user_id=${user.id}
        ORDER BY id DESC LIMIT 10`;
      if (!rows.length) return 'Входящие пусты.';
      const total = await countInbox(tx, user.id);
      return `Во входящих: ${total}${total > rows.length ? ', последние ' + rows.length : ''}.\n`
        + rows.map(row => '• ' + describe(row)).join('\n');
    }
    return help;
  }
  if (!raw) return 'Пока понимаю только текст: «кофе 1500».';
  let entry = null;
  let hint = null;
  try {
    entry = parseMessage(raw);
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    hint = error.message;
  }
  // Несколько трат в одном сообщении или фраза, которую обычный разбор не понял, — к ИИ, если пользователь его включил.
  if (user.ai_enabled && (!entry || severalAmounts(raw))) return { ai: true, user: user.id, raw, entry, hint };
  if (!entry) return hint;
  return saveEntry(tx, user.id, entry, `tg:${update}`);
}

function severalAmounts(raw) {
  return raw.split(/,\s|;|\n|\s+и\s+/).filter(part => /\d/.test(part)).length >= 2;
}

async function saveEntry(tx, user, entry, ref) {
  const saved = await insertInbox(tx, user, { ...entry, source: 'telegram', ref });
  if (!saved.id) return null; // Telegram прислал то же сообщение повторно
  return `✓ ${describe({ kind: entry.kind, amount_minor: entry.amount, happened_on: entry.day, memo: entry.memo })}\n`
    + `Во входящих: ${saved.count}. Отменить — /undo`;
}

// Разбор через ИИ вне транзакции: запрос к Gemini может идти несколько секунд.
async function handleWithAi(sql, update, marker) {
  const [again] = await sql`SELECT 1 FROM moneytwin.mt_inbox WHERE user_id=${marker.user}
    AND (ref=${`tg:${update}`} OR ref LIKE ${`tg:${update}:%`}) LIMIT 1`;
  if (again) return null;
  let drafts = null;
  try {
    drafts = await aiDrafts(sql, marker.user, marker.raw);
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    if (!marker.entry) return `${error.message}\n\n${marker.hint ?? help}`;
  }
  if (!drafts?.length) {
    if (marker.entry) return sql.begin(tx => saveEntry(tx, marker.user, marker.entry, `tg:${update}`));
    return marker.hint ?? help;
  }
  return sql.begin(async tx => {
    const lines = [];
    let count = 0;
    for (const [index, draft] of drafts.entries()) {
      const saved = await insertInbox(tx, marker.user, { ...draft, source: 'telegram', ref: `tg:${update}:${index}` });
      if (saved.id) {
        count = saved.count;
        lines.push(`✓ ${describe({ kind: draft.kind, amount_minor: draft.amount, happened_on: draft.day, memo: draft.memo })}`);
      }
    }
    if (!lines.length) return null;
    return `${lines.join('\n')}\nВо входящих: ${count}. Разобрал ИИ — проверьте суммы. Отменить последнюю — /undo`;
  });
}

export async function telegramWebhook(sql, request, readBody) {
  if (request.method !== 'POST') return new Response(null, { status: 405 });
  const secret = request.headers.get('X-Telegram-Bot-Api-Secret-Token') ?? '';
  const [config] = await sql`SELECT secret_digest FROM moneytwin.mt_telegram_bot WHERE id=1`;
  if (!config || !secret || await digest(secret) !== config.secret_digest) return new Response(null, { status: 401 });
  let update;
  try {
    update = await readBody(request);
  } catch {
    return new Response(null, { status: 200 });
  }
  const message = update.message;
  const chat = message?.chat?.id;
  if (!message || message.chat.type !== 'private' || !Number.isSafeInteger(chat) || !Number.isSafeInteger(update.update_id)) {
    return new Response(null, { status: 200 });
  }
  let reply;
  try {
    reply = await sql.begin(tx => handleMessage(tx, chat, update.update_id, message));
    if (reply && typeof reply === 'object' && reply.ai) reply = await handleWithAi(sql, update.update_id, reply);
  } catch (error) {
    if (error instanceof ApiError) reply = error.message;
    else {
      console.error('MoneyTwin telegram failed', { type: error?.name, code: error?.code });
      reply = 'Не получилось сохранить запись. Попробуйте ещё раз через минуту.';
    }
  }
  // Ответ уходит прямо в ответе на вебхук: функции не нужен токен бота.
  return reply ? Response.json({ method: 'sendMessage', chat_id: chat, text: reply }) : new Response(null, { status: 200 });
}
