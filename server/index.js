import postgres from 'npm:postgres@3.4.7';
import { admin } from './admin.js';
import { ai } from './ai.js';
import { emailCodeRequest, emailConfirm, resetConfirm, resetRequest, sendReport, signupConfirm, signupRequest } from './email.js';
import { family } from './family.js';
import { inbox, telegramWebhook } from './inbox.js';
import { phone, phoneCalls } from './phone.js';
import { records } from './records.js';
import { authUser, changePassword, session } from './security.js';
import { ApiError, object } from './validation.js';

const sql = postgres(Deno.env.get('SUPABASE_DB_URL'), {
  max: 3, prepare: false, connect_timeout: 5, idle_timeout: 20,
  types: { date: { to: 1082, from: [1082], serialize: value => String(value), parse: value => value } },
});

// Чтения, которые приложение собирает в один запрос при открытии экрана.
const READS = new Set(['profile', 'summary', 'operations', 'goals', 'accounts', 'categories', 'budgets', 'admin_users', 'admin_log',
  'recurring', 'monthly_totals', 'category_months', 'family', 'family_overview', 'inbox', 'inbox_count', 'telegram', 'telegram_bot',
  'phone_app']);

async function requestBody(request) {
  const max = 1024 * 1024; // выписка за месяц — несколько сотен строк
  if (!request.body || Number(request.headers.get('content-length')) > max) throw new ApiError('Запрос слишком большой.', 413);
  const reader = request.body.getReader();
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let size = 0;
  let body = '';
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > max) {
        await reader.cancel();
        throw new ApiError('Запрос слишком большой.', 413);
      }
      body += decoder.decode(value, { stream: true });
    }
    return object(JSON.parse(body + decoder.decode()));
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new ApiError('Некорректный запрос.');
  } finally {
    reader.releaseLock();
  }
}

function handler(action) {
  if (Object.hasOwn(admin, action)) return admin[action];
  if (Object.hasOwn(records, action)) return records[action];
  if (Object.hasOwn(family, action)) return family[action];
  if (Object.hasOwn(inbox, action)) return inbox[action];
  if (Object.hasOwn(phone, action)) return phone[action];
  throw new ApiError('Неизвестная операция.', 404);
}

async function batch(tx, userId, args) {
  const calls = args.calls;
  if (!Array.isArray(calls) || calls.length === 0 || calls.length > 20) throw new ApiError('Проверьте данные.');
  const results = [];
  for (const call of calls) {
    const { action, args: callArgs } = object(call);
    if (!READS.has(action)) throw new ApiError('Неизвестная операция.', 404);
    results.push(await handler(action)(tx, userId, object(callArgs ?? {})));
  }
  return results;
}

function json(data, status = 200) {
  return Response.json(data, { status, headers: { 'Cache-Control': 'no-store' } });
}

Deno.serve(async request => {
  // Сообщения Telegram-бота: .../functions/v1/moneytwin/telegram, проверка по секрету вебхука.
  if (new URL(request.url).pathname.endsWith('/telegram')) {
    try {
      return await telegramWebhook(sql, request, requestBody);
    } catch (error) {
      console.error('MoneyTwin telegram webhook failed', { type: error?.name, code: error?.code });
      return new Response(null, { status: 200 });
    }
  }
  if (request.method !== 'POST') return json({ error: 'Используйте POST.' }, 405);
  try {
    const body = await requestBody(request);
    const args = object(body.args ?? {});
    const action = body.action;
    if (typeof action !== 'string') throw new ApiError('Неизвестная операция.', 404);
    if (action === 'login' || action === 'activate') return json({ data: await authUser(sql, args, action === 'activate') });
    if (action === 'signup_request') return json({ data: await signupRequest(sql, args) });
    if (action === 'signup_confirm') return json({ data: await signupConfirm(sql, args) });
    if (action === 'reset_request') return json({ data: await resetRequest(sql, args) });
    if (action === 'reset_confirm') return json({ data: await resetConfirm(sql, args) });
    if (action === 'confirm_email') return json({ data: await emailConfirm(sql, request.headers.get('Authorization'), args) });
    // Письмо с отчётом отправляется вне транзакции: Brevo отвечает до нескольких секунд.
    if (action === 'send_report') return json({ data: await sendReport(sql, request.headers.get('Authorization'), args) });
    // Приложение для Android: вместо сеанса — код привязки или ключ телефона.
    if (Object.hasOwn(phoneCalls, action)) return json({ data: await phoneCalls[action](sql, request.headers.get('Authorization'), args) });
    // ИИ: запросы к Gemini идут несколько секунд, поэтому вне общей транзакции; сеанс проверяется внутри.
    if (Object.hasOwn(ai, action)) return json({ data: await ai[action](sql, request.headers.get('Authorization'), args) });

    const data = await sql.begin(async tx => {
      if (action === 'batch') await tx`SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY`;
      const { userId, key } = await session(tx, request.headers.get('Authorization'));
      if (action === 'batch') return batch(tx, userId, args);
      if (action === 'logout') {
        await tx`DELETE FROM moneytwin.mt_sessions WHERE digest=${key} AND user_id=${userId}`;
        return null;
      }
      if (action === 'change_password') return changePassword(tx, userId, key, args);
      if (action === 'email_code') return emailCodeRequest(tx, userId);
      return handler(action)(tx, userId, args);
    });
    return json({ data });
  } catch (error) {
    if (error instanceof ApiError) return json({ error: error.message }, error.status);
    if (error?.code === '23505') return json({ error: 'Запись с такими данными уже существует.' }, 409);
    if (error?.code === '23503' || error?.code === '23514') return json({ error: 'Проверьте данные записи.' }, 400);
    console.error('MoneyTwin request failed', { type: error?.name, code: error?.code });
    return json({ error: 'Сервер MoneyTwin временно недоступен.' }, 503);
  }
});
