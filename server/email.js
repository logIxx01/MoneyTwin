import { consumeAttempt, digest, fixedMatch, loginName, openSession, passwordHash, session, validPassword } from './security.js';
import { ApiError, email, text } from './validation.js';

// Коды из писем: регистрация (до создания аккаунта), восстановление пароля и подтверждение почты в профиле.
// Код — 6 цифр, хранится как SHA-256 от «ключ:код», действует 15 минут, 5 попыток, новый — не чаще раза в минуту.
// Письма уходят через HTTP API Brevo: секреты функции BREVO_API_KEY и MONEYTWIN_MAIL_FROM (адрес отправителя,
// подтверждённый в Brevo), необязательно MONEYTWIN_MAIL_NAME. Адреса в зарезервированном домене .test (RFC 2606)
// не отправляются: на них работают проверки.
const MINUTES = 15;
const ATTEMPTS = 5;
const wrongCode = 'Код неверен или устарел. Проверьте последнее письмо или запросите новый код.';

function newCode() {
  return String(crypto.getRandomValues(new Uint32Array(1))[0] % 1_000_000).padStart(6, '0');
}

function escapeHtml(value) {
  return value.replace(/[&<>"]/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[char]);
}

async function deliver(to, subject, textContent, htmlContent, extra = {}) {
  if (to.endsWith('.test')) return;
  const key = Deno.env.get('BREVO_API_KEY');
  const from = Deno.env.get('MONEYTWIN_MAIL_FROM');
  if (!key || !from) throw new ApiError('Отправка писем в облаке ещё не настроена. Сообщите администратору MoneyTwin.', 503);
  let response;
  try {
    response = await fetch('https://api.brevo.com/v3/smtp/email', {
      method: 'POST',
      headers: { 'api-key': key, 'content-type': 'application/json', accept: 'application/json' },
      body: JSON.stringify({ sender: { name: Deno.env.get('MONEYTWIN_MAIL_NAME') || 'MoneyTwin', email: from },
        to: [{ email: to }], subject, textContent, htmlContent, ...extra }),
      signal: AbortSignal.timeout(15_000),
    });
  } catch (error) {
    console.error('MoneyTwin mail request failed', { type: error?.name });
    throw new ApiError('Не удалось отправить письмо. Повторите через минуту.', 503);
  }
  if (!response.ok) {
    console.error('MoneyTwin mail rejected', { status: response.status, body: (await response.text()).slice(0, 300) });
    throw new ApiError('Не удалось отправить письмо. Повторите через минуту.', 503);
  }
}

function layout(content) {
  return `<div style="font-family:Segoe UI,Arial,sans-serif;color:#1F2937;max-width:480px">
    <p style="font-size:16px;font-weight:600;color:#4F46E5;margin:0 0 12px">MoneyTwin</p>
    ${content}
  </div>`;
}

export function sendMail(to, subject, lead, code) {
  const note = `Код действует ${MINUTES} минут. Если вы не запрашивали код, просто удалите это письмо.`;
  return deliver(to, subject, `${lead}\n\nКод: ${code}\n\n${note}`, layout(`<p style="font-size:14px;margin:0 0 16px">${escapeHtml(lead)}</p>
    <p style="font-size:30px;font-weight:700;letter-spacing:6px;margin:0 0 16px">${code}</p>
    <p style="font-size:12px;color:#6B7280;margin:0">${note}</p>`));
}

// Отчёт уходит только на подтверждённую почту самого аккаунта: адрес из запроса не принимается, поэтому рассылать
// письма посторонним через MoneyTwin нельзя. Файл проходит через функцию и нигде не сохраняется.
// Лимиты берегут общую квоту Brevo (300 писем в день) для кодов входа.
const DAY = 24 * 60;
const REPORT_SIZE = 960_000; // символов base64, вместе с остальным запросом меньше 1 МБ
const signatures = { pdf: 'JVBERi', xlsx: 'UEsDB' }; // «%PDF-» и «PK» в base64

export async function sendReport(sql, header, args) {
  const { userId } = await session(sql, header);
  const title = text(args.title, 'Название отчёта', 80);
  const name = text(args.name, 'Имя файла', 80);
  const kind = /^[A-Za-z0-9_-]+\.(pdf|xlsx)$/.exec(name)?.[1];
  const content = args.content;
  if (!kind || typeof content !== 'string' || !content.startsWith(signatures[kind]) || !/^[A-Za-z0-9+/]+={0,2}$/.test(content)) {
    throw new ApiError('Проверьте файл отчёта.');
  }
  if (content.length > REPORT_SIZE) throw new ApiError('Отчёт слишком большой для письма. Сохраните его файлом.', 413);
  const [user] = await sql`SELECT email,email_verified_at FROM moneytwin.mt_users WHERE id=${userId} AND active`;
  if (!user?.email || !user.email_verified_at) throw new ApiError('Сначала укажите и подтвердите почту в профиле.');
  const spent = 'Лимит писем с отчётами на сегодня исчерпан. Сохраните отчёт файлом.';
  await consumeAttempt(sql, `report:${userId}`, 20, DAY, spent);
  await consumeAttempt(sql, 'reports', 150, DAY, spent);
  const lead = `${title}. Файл во вложении.`;
  const note = 'Письмо отправлено по вашей просьбе из программы MoneyTwin.';
  await deliver(user.email, title, `${lead}\n\n${note}`, layout(`<p style="font-size:14px;margin:0 0 16px">${escapeHtml(lead)}</p>
    <p style="font-size:12px;color:#6B7280;margin:0">${note}</p>`), { attachment: [{ name, content }] });
  return { email: user.email };
}

// Новый код по ключу (signup:почта, reset:id, verify:id). quiet — не сообщать, что код уже отправлен (восстановление).
async function storeCode(tx, key, fields, quiet = false) {
  await tx`DELETE FROM moneytwin.mt_email_codes WHERE expires_at < now() - interval '1 day'`;
  const [prior] = await tx`SELECT created_at > now() - interval '1 minute' AS recent FROM moneytwin.mt_email_codes
    WHERE key=${key} FOR UPDATE`;
  if (prior?.recent) {
    if (quiet) return null;
    throw new ApiError('Код уже отправлен. Новый можно запросить через минуту.', 429);
  }
  const code = newCode();
  await tx`INSERT INTO moneytwin.mt_email_codes(key,purpose,email,login,user_id,name,password_hash,digest,attempts,expires_at,created_at)
    VALUES (${key},${fields.purpose},${fields.email},${fields.login ?? null},${fields.user_id ?? null},${fields.name ?? null},
      ${fields.password_hash ?? null},${await digest(`${key}:${code}`)},0,now() + make_interval(mins => ${MINUTES}::int),now())
    ON CONFLICT (key) DO UPDATE SET purpose=excluded.purpose,email=excluded.email,login=excluded.login,user_id=excluded.user_id,
      name=excluded.name,password_hash=excluded.password_hash,digest=excluded.digest,attempts=0,
      expires_at=excluded.expires_at,created_at=excluded.created_at`;
  return code;
}

// Проверка кода внутри транзакции. Неверная попытка не бросает исключение, а возвращает { error },
// чтобы счётчик попыток сохранился вместе с транзакцией.
async function checkCode(tx, key, value) {
  const [row] = await tx`SELECT * FROM moneytwin.mt_email_codes WHERE key=${key} AND expires_at > now() FOR UPDATE`;
  const code = typeof value === 'string' ? value.replace(/\s+/g, '') : '';
  if (!row) return { error: wrongCode };
  if (/^\d{6}$/.test(code) && fixedMatch(await digest(`${key}:${code}`), row.digest)) return { row };
  if (row.attempts + 1 >= ATTEMPTS) {
    await tx`DELETE FROM moneytwin.mt_email_codes WHERE key=${key}`;
    return { error: 'Слишком много неверных попыток. Запросите новый код.' };
  }
  await tx`UPDATE moneytwin.mt_email_codes SET attempts=attempts + 1 WHERE key=${key}`;
  return { error: wrongCode };
}

function required(address, message) {
  if (!address) throw new ApiError(message);
  return address;
}

// Регистрация: шаг 1 — данные аккаунта и код на почту. Аккаунт создаётся только после ввода кода.
export async function signupRequest(sql, args) {
  const name = text(args.name, 'Имя', 100);
  const login = loginName(args.login);
  const address = required(email(args.email), 'Укажите электронную почту: на неё придёт код подтверждения.');
  const password = validPassword(args.password, true);
  await consumeAttempt(sql, 'global', 160);
  await consumeAttempt(sql, `mail:${address}`, 6);
  const hash = await passwordHash(password);
  await sql.begin(async tx => {
    const [taken] = await tx`SELECT EXISTS (SELECT 1 FROM moneytwin.mt_users WHERE login=${login}) AS login,
      EXISTS (SELECT 1 FROM moneytwin.mt_users WHERE email=${address}) AS email`;
    if (taken.login) throw new ApiError('Этот логин уже занят. Придумайте другой.');
    if (taken.email) throw new ApiError('Эта почта уже привязана к аккаунту. Войдите или восстановите пароль.');
    const code = await storeCode(tx, `signup:${address}`, { purpose: 'signup', email: address, login, name, password_hash: hash });
    await sendMail(address, 'Код подтверждения MoneyTwin', `Код для регистрации в MoneyTwin (логин ${login}):`, code);
  });
  return null;
}

// Регистрация: шаг 2 — код из письма. Создаёт аккаунт с подтверждённой почтой и сразу открывает сеанс.
export async function signupConfirm(sql, args) {
  const address = required(email(args.email), 'Укажите электронную почту.');
  await consumeAttempt(sql, 'global', 160);
  const result = await sql.begin(async tx => {
    const checked = await checkCode(tx, `signup:${address}`, args.code);
    if (checked.error) return checked;
    const row = checked.row;
    await tx`DELETE FROM moneytwin.mt_email_codes WHERE key=${row.key}`;
    const [taken] = await tx`SELECT 1 FROM moneytwin.mt_users WHERE login=${row.login} OR email=${address}`;
    if (taken) return { error: 'Пока вы вводили код, этот логин или почту заняли. Зарегистрируйтесь заново.' };
    const [user] = await tx`INSERT INTO moneytwin.mt_users(name,login,email,role,password_hash,email_verified_at)
      VALUES (${row.name},${row.login},${address},'user',${row.password_hash},now())
      RETURNING id,name,login,email,role,theme,email_verified_at,ai_enabled`;
    await tx`INSERT INTO moneytwin.mt_accounts(user_id,name,name_key,kind)
      VALUES (${user.id},'Банковский счёт','банковский счёт','bank'),(${user.id},'Наличные','наличные','cash')`;
    return { data: await openSession(tx, user) };
  });
  if (result.error) throw new ApiError(result.error);
  return result.data;
}

// Восстановление: логин и почта. Код уходит только на подтверждённую почту этого логина; ответ всегда одинаковый.
export async function resetRequest(sql, args) {
  const login = loginName(args.login);
  const address = required(email(args.email), 'Укажите почту, привязанную к аккаунту.');
  await consumeAttempt(sql, 'global', 160);
  await consumeAttempt(sql, `reset:${login}`, 6);
  await sql.begin(async tx => {
    const [user] = await tx`SELECT id FROM moneytwin.mt_users
      WHERE login=${login} AND email=${address} AND active AND email_verified_at IS NOT NULL FOR UPDATE`;
    if (!user) return;
    const code = await storeCode(tx, `reset:${user.id}`, { purpose: 'reset', email: address, login, user_id: user.id }, true);
    if (code) await sendMail(address, 'Восстановление пароля MoneyTwin', `Код для смены пароля в MoneyTwin (логин ${login}):`, code);
  });
  return null;
}

export async function resetConfirm(sql, args) {
  const login = loginName(args.login);
  const address = required(email(args.email), 'Укажите почту, привязанную к аккаунту.');
  const password = validPassword(args.password, true);
  await consumeAttempt(sql, 'global', 160);
  const [user] = await sql`SELECT id FROM moneytwin.mt_users WHERE login=${login} AND email=${address} AND active`;
  const hash = await passwordHash(password);
  const result = await sql.begin(async tx => {
    const checked = await checkCode(tx, `reset:${user?.id ?? 0}`, args.code);
    if (checked.error) return checked;
    await tx`UPDATE moneytwin.mt_users SET password_hash=${hash} WHERE id=${user.id}`;
    await tx`DELETE FROM moneytwin.mt_email_codes WHERE key=${checked.row.key}`;
    await tx`DELETE FROM moneytwin.mt_sessions WHERE user_id=${user.id}`;
    await tx`DELETE FROM moneytwin.mt_auth_rate WHERE scope=${`user:${user.id}`}`;
    return { data: null };
  });
  if (result.error) throw new ApiError(result.error);
  return null;
}

// Подтверждение почты из профиля (аккаунты, созданные приглашением, и после смены адреса).
export async function emailCodeRequest(tx, userId) {
  const [user] = await tx`SELECT login,email,email_verified_at FROM moneytwin.mt_users WHERE id=${userId} AND active FOR UPDATE`;
  if (!user?.email) throw new ApiError('Сначала укажите почту в профиле.');
  if (user.email_verified_at) throw new ApiError('Почта уже подтверждена.');
  await consumeAttempt(tx, `mail:${user.email}`, 6);
  const code = await storeCode(tx, `verify:${userId}`, { purpose: 'verify', email: user.email, user_id: userId });
  await sendMail(user.email, 'Подтверждение почты MoneyTwin', `Код для подтверждения почты в MoneyTwin (логин ${user.login}):`, code);
  return null;
}

export async function emailConfirm(sql, header, args) {
  const result = await sql.begin(async tx => {
    const { userId } = await session(tx, header);
    const checked = await checkCode(tx, `verify:${userId}`, args.code);
    if (checked.error) return checked;
    await tx`DELETE FROM moneytwin.mt_email_codes WHERE key=${checked.row.key}`;
    const rows = await tx`UPDATE moneytwin.mt_users SET email_verified_at=now() WHERE id=${userId} AND email=${checked.row.email}
      RETURNING id`;
    return rows.length ? { data: null } : { error: 'Почта в профиле изменилась. Запросите код для нового адреса.' };
  });
  if (result.error) throw new ApiError(result.error);
  return null;
}
