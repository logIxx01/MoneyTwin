import { ApiError, text } from './validation.js';

const encoder = new TextEncoder();
const iterations = 600_000;
const dummyHash = `${iterations}$${'00'.repeat(16)}$${'00'.repeat(32)}`;

function hex(bytes) {
  return Array.from(bytes, value => value.toString(16).padStart(2, '0')).join('');
}

export async function digest(value) {
  return hex(new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(value))));
}

export async function passwordHash(password, salt = hex(crypto.getRandomValues(new Uint8Array(16)))) {
  const key = await crypto.subtle.importKey('raw', encoder.encode(password), 'PBKDF2', false, ['deriveBits']);
  const bytes = Uint8Array.from(salt.match(/../g), part => parseInt(part, 16));
  const bits = await crypto.subtle.deriveBits({ name: 'PBKDF2', hash: 'SHA-256', salt: bytes, iterations }, key, 256);
  return `${iterations}$${salt}$${hex(new Uint8Array(bits))}`;
}

export function fixedMatch(left, right) {
  if (left.length !== right.length) return false;
  let mismatch = 0;
  for (let i = 0; i < left.length; i++) mismatch |= left.charCodeAt(i) ^ right.charCodeAt(i);
  return mismatch === 0;
}

export function validPassword(value, create = false) {
  if (typeof value !== 'string' || !value.trim() || value.length > 128 || (create && value.length < 8)) {
    throw new ApiError(create ? 'Пароль должен содержать от 8 до 128 символов.' : 'Неверный логин или пароль.');
  }
  return value;
}

async function matchesPassword(password, encoded) {
  const ready = /^600000\$[a-f0-9]{32}\$[a-f0-9]{64}$/.test(encoded ?? '');
  const expected = ready ? encoded : dummyHash;
  return fixedMatch(await passwordHash(password, expected.split('$')[1]), expected) && ready;
}

export async function consumeAttempt(sql, scope, limit, minutes = 10, message = 'Слишком много попыток. Повторите через несколько минут.') {
  const [row] = await sql`
    INSERT INTO moneytwin.mt_auth_rate AS r (scope, retry_after, attempts)
    VALUES (${scope}, now() + make_interval(mins => ${minutes}::int), 1)
    ON CONFLICT (scope) DO UPDATE SET
      attempts = CASE WHEN r.retry_after <= now() THEN 1 ELSE least(r.attempts + 1, ${limit + 1}) END,
      retry_after = CASE WHEN r.retry_after <= now() THEN excluded.retry_after ELSE r.retry_after END
    RETURNING attempts`;
  if (row.attempts > limit) throw new ApiError(message, 429);
}

export function loginName(value) {
  const login = text(value, 'Логин', 32).toLowerCase();
  if (!/^[a-z0-9_.-]{3,32}$/.test(login)) throw new ApiError('Проверьте логин.');
  return login;
}

export function newCode() {
  return hex(crypto.getRandomValues(new Uint8Array(16))).match(/.{4}/g).join('-').toUpperCase();
}

async function checkAttempts(sql, login) {
  await consumeAttempt(sql, 'global', 160);
  const [candidate] = await sql`SELECT id FROM moneytwin.mt_users WHERE login = ${login}`;
  if (candidate) await consumeAttempt(sql, `user:${candidate.id}`, 12);
}

export async function authUser(sql, args, activating) {
  const login = loginName(args.login);
  const password = validPassword(args.password, activating);
  await checkAttempts(sql, login);

  return sql.begin(async tx => {
    const [user] = await tx`SELECT id,name,login,email,role,theme,active,password_hash,email_verified_at,ai_enabled
      FROM moneytwin.mt_users WHERE login=${login} FOR UPDATE`;
    if (activating) {
      const code = text(args.code, 'Код активации', 100);
      const [invite] = user?.active && user.password_hash === '!activation-required'
        ? await tx`SELECT digest FROM moneytwin.mt_invites WHERE user_id=${user.id} AND expires_at > now()` : [];
      if (!invite || !fixedMatch(await digest(code), invite.digest)) throw new ApiError('Код активации неверен или уже использован.');
      const hash = await passwordHash(password);
      await tx`UPDATE moneytwin.mt_users SET password_hash=${hash} WHERE id=${user.id}`;
      await tx`DELETE FROM moneytwin.mt_invites WHERE user_id=${user.id}`;
    } else if (!await matchesPassword(password, user?.password_hash) || !user.active) {
      throw new ApiError('Неверный логин или пароль.');
    }
    return openSession(tx, user, args.remember === true);
  });
}

// Новый сеанс на 12 часов: вход, активация приглашения и подтверждённая регистрация.
// «Запомнить меня» при входе (remember) — 30 дней: программа хранит ключ зашифрованным на компьютере.
export async function openSession(tx, user, remember = false) {
  const token = hex(crypto.getRandomValues(new Uint8Array(32)));
  await tx`DELETE FROM moneytwin.mt_sessions WHERE user_id=${user.id} AND expires_at <= now()`;
  await tx`INSERT INTO moneytwin.mt_sessions(digest,user_id,expires_at)
    VALUES (${await digest(token)},${user.id},now() + ${remember ? '30 days' : '12 hours'}::interval)`;
  await tx`DELETE FROM moneytwin.mt_auth_rate WHERE scope=${`user:${user.id}`}`;
  return { token, profile: { id: user.id, name: user.name, login: user.login, email: user.email, role: user.role, theme: user.theme,
    email_verified: user.email_verified_at != null, ai_enabled: Boolean(user.ai_enabled) } };
}

export async function session(tx, header) {
  const token = /^Bearer ([a-f0-9]{64})$/.exec(header ?? '')?.[1];
  if (!token) throw new ApiError('Войдите в MoneyTwin.', 401);
  const key = await digest(token);
  const [user] = await tx`SELECT u.id FROM moneytwin.mt_sessions s JOIN moneytwin.mt_users u ON u.id=s.user_id
    WHERE s.digest=${key} AND s.expires_at > now() AND u.active`;
  if (!user) throw new ApiError('Сеанс завершён. Войдите снова.', 401);
  return { userId: user.id, key };
}

export async function changePassword(tx, userId, key, args) {
  const previous = validPassword(args.previous);
  const password = validPassword(args.password, true);
  const [user] = await tx`SELECT password_hash FROM moneytwin.mt_users WHERE id=${userId} AND active FOR UPDATE`;
  const [active] = await tx`SELECT 1 FROM moneytwin.mt_sessions WHERE digest=${key} AND expires_at > now()`;
  if (!active) throw new ApiError('Сеанс завершён. Войдите снова.', 401);
  if (!await matchesPassword(previous, user?.password_hash)) throw new ApiError('Текущий пароль введён неверно.');
  await tx`UPDATE moneytwin.mt_users SET password_hash=${await passwordHash(password)} WHERE id=${userId}`;
  await tx`DELETE FROM moneytwin.mt_sessions WHERE user_id=${userId} AND digest <> ${key}`;
  return null;
}
