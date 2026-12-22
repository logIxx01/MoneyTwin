import { consumeAttempt, session } from './security.js';
import { ApiError, day, id, text } from './validation.js';

// ИИ-помощник на бесплатном Gemini API (Google AI Studio), классический generateContent.
// Ключ — секрет функции GEMINI_API_KEY, модель — GEMINI_MODEL (по умолчанию ниже). Бесплатный уровень Gemini использует
// присланные данные для улучшения продуктов Google, поэтому:
//   * ИИ работает только у пользователей, которые включили его в «Профиле» (mt_users.ai_enabled);
//   * в Google уходят только обезличенные данные: суммы, категории, даты, типы счетов. Имя, логин, почта, названия
//     счетов и комментарии к переводам людям не отправляются, длинные числа (карты, телефоны) маскируются.
// Цифры советник берёт только из функций ниже, которые читают данные этого пользователя.
const API = 'https://generativelanguage.googleapis.com/v1beta/models';
const DEFAULT_MODEL = 'gemini-3.8-flash';
const PEOPLE = new Set(['Переводы людям', 'Переводы от людей']);
const KINDS = { income: 'доход', expense: 'расход', to_goal: 'в цель', from_goal: 'из цели', transfer: 'перевод между своими счетами' };
const ACCOUNT_KINDS = { cash: 'наличные', bank: 'банковский счёт', other: 'другой счёт' };

// Запасные модели: если основная зависла, перегружена или снята, запрос идёт к следующей.
// Список можно заменить секретом GEMINI_FALLBACK_MODELS (через запятую).
const FALLBACK_MODELS = ['gemini-flash-latest', 'gemini-flash-lite-latest'];
const ATTEMPT_MS = 20_000;
let preferred = null; // модель, ответившая последней, — с неё начинается следующий запрос

function models() {
  const extra = Deno.env.get('GEMINI_FALLBACK_MODELS');
  const list = [Deno.env.get('GEMINI_MODEL') || DEFAULT_MODEL,
    ...(extra ? extra.split(',').map(name => name.trim()).filter(Boolean) : FALLBACK_MODELS)];
  if (preferred && list.includes(preferred)) list.unshift(preferred);
  return [...new Set(list)];
}

// Сегодня по времени Казахстана (UTC+5).
function today() {
  return new Date(Date.now() + 5 * 3600e3).toISOString().slice(0, 10);
}

function tenge(minor) {
  return Math.round(Number(minor ?? 0)) / 100;
}

// Комментарий без личного: почта, длинные числа (карты, телефоны, счета) и всё после «*» маскируются.
export function mask(value, limit = 60) {
  return String(value ?? '')
    .replace(/[\w.+-]+@[\w-]+(\.[\w-]+)+/g, '[почта]')
    .replace(/\+?\d[\d\s()-]{6,}\d/g, '[номер]')
    .replace(/\*\s?\d+/g, '*••••')
    .replace(/\d{4,}/g, digits => '•'.repeat(digits.length))
    .trim().slice(0, limit);
}

async function gemini(body) {
  const key = Deno.env.get('GEMINI_API_KEY');
  if (!key) throw new ApiError('ИИ в облаке ещё не настроен: администратору нужно добавить ключ Gemini.', 503);
  let failure = new ApiError('ИИ сейчас не отвечает. Повторите через минуту.', 503);
  for (const name of models()) {
    const started = Date.now();
    let response;
    try {
      response = await fetch(`${API}/${name}:generateContent`, {
        method: 'POST',
        headers: { 'x-goog-api-key': key, 'content-type': 'application/json' },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(ATTEMPT_MS),
      });
    } catch (error) {
      console.error('MoneyTwin ai request failed', { model: name, type: error?.name, ms: Date.now() - started });
      continue;
    }
    const data = await response.json().catch(() => ({}));
    if (response.ok) {
      if (preferred !== name) console.log('MoneyTwin ai model', { model: name, ms: Date.now() - started });
      preferred = name;
      return answerOf(data);
    }
    console.error('MoneyTwin ai rejected', { model: name, status: response.status, ms: Date.now() - started,
      message: String(data?.error?.message ?? '').slice(0, 300) });
    // 429 — лимит этой модели, 404 — модель снята, 5xx — сбой у Google: пробуем следующую модель.
    if (response.status === 429) failure = new ApiError('Бесплатный лимит запросов к ИИ сейчас исчерпан. Попробуйте позже.', 429);
    else if (response.status !== 404 && response.status < 500) throw new ApiError('ИИ не смог ответить. Повторите позже.', 503);
  }
  throw failure;
}

function answerOf(data) {
  const candidate = data.candidates?.[0];
  if (!candidate?.content?.parts) {
    console.error('MoneyTwin ai empty', { block: data.promptFeedback?.blockReason, finish: candidate?.finishReason });
    throw new ApiError('ИИ не дал ответа на этот запрос. Переформулируйте его.', 502);
  }
  return candidate;
}

function textOf(candidate) {
  return candidate.content.parts.filter(part => typeof part.text === 'string' && !part.thought).map(part => part.text).join('').trim();
}

function jsonOf(candidate) {
  const raw = textOf(candidate).replace(/^```(?:json)?\s*|\s*```$/g, '');
  try {
    return JSON.parse(raw);
  } catch {
    throw new ApiError('ИИ вернул ответ в неверном виде. Повторите запрос.', 502);
  }
}

// Пользователь сеанса, у которого включён ИИ; заодно ограничение частоты (общее и на пользователя).
async function aiUser(sql, header) {
  const { userId } = await session(sql, header);
  const [user] = await sql`SELECT ai_enabled FROM moneytwin.mt_users WHERE id=${userId} AND active`;
  if (!user?.ai_enabled) throw new ApiError('Сначала включите ИИ-помощника в «Профиле».', 403);
  await consumeAttempt(sql, 'ai:global', 300);
  await consumeAttempt(sql, `ai:${userId}`, 40);
  return userId;
}

// --- Функции, которые советник вызывает, чтобы получить данные пользователя -------------------------------

function monthStart(value) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}$/.test(value)) throw new ApiError('Месяц нужен в виде ГГГГ-ММ.');
  return day(`${value}-01`);
}

const TOOLS = [
  { name: 'balance', description: 'Текущие остатки: свободные деньги на счетах в тенге, деньги в целях, остатки валютных счетов по валютам.',
    parameters: { type: 'OBJECT', properties: {} } },
  { name: 'month_report', description: 'Итоги месяца: доходы, расходы, переводы между своими счетами и суммы по категориям.',
    parameters: { type: 'OBJECT', properties: { month: { type: 'STRING', description: 'Месяц в виде ГГГГ-ММ' } }, required: ['month'] } },
  { name: 'category_history', description: 'Сумма по одной категории по месяцам за последние N месяцев (до 12).',
    parameters: { type: 'OBJECT', properties: { category: { type: 'STRING', description: 'Точное название категории' },
      months: { type: 'INTEGER', description: 'Сколько месяцев, 1–12' } }, required: ['category'] } },
  { name: 'operations', description: 'Список операций (до 30) с фильтрами: месяц, категория, тип. Сначала новые.',
    parameters: { type: 'OBJECT', properties: { month: { type: 'STRING', description: 'ГГГГ-ММ, необязательно' },
      category: { type: 'STRING', description: 'Название категории, необязательно' },
      kind: { type: 'STRING', enum: ['income', 'expense'], description: 'income — доходы, expense — расходы' } } } },
  { name: 'averages', description: 'Средние доходы и расходы в месяц за последние завершённые месяцы (до 6).',
    parameters: { type: 'OBJECT', properties: { months: { type: 'INTEGER', description: 'Сколько завершённых месяцев, 1–6' } } } },
  { name: 'goals', description: 'Цели накопления: сумма цели, сколько накоплено, срок.', parameters: { type: 'OBJECT', properties: {} } },
  { name: 'recurring', description: 'Регулярные платежи и поступления: сумма, периодичность, ближайший срок.',
    parameters: { type: 'OBJECT', properties: {} } },
  { name: 'categories', description: 'Названия категорий доходов и расходов.', parameters: { type: 'OBJECT', properties: {} } },
];

async function runTool(sql, user, name, args) {
  if (name === 'balance') {
    const rows = await sql`SELECT a.currency,a.kind,a.opening_minor + coalesce((SELECT sum(m.change_minor) FROM moneytwin.mt_account_moves m
        WHERE m.account_id=a.id AND m.user_id=a.user_id),0) AS balance FROM moneytwin.mt_accounts a WHERE a.user_id=${user}`;
    const [goals] = await sql`SELECT coalesce(sum(CASE WHEN kind='to_goal' THEN amount_minor ELSE -amount_minor END),0) AS moved
      FROM moneytwin.mt_operations WHERE user_id=${user} AND goal_id IS NOT NULL`;
    const [initial] = await sql`SELECT coalesce(sum(saved_minor),0) AS saved FROM moneytwin.mt_goals WHERE user_id=${user}`;
    const free = rows.filter(r => r.currency === 'KZT').reduce((sum, r) => sum + Number(r.balance), 0);
    return {
      free_tenge: tenge(free), in_goals_tenge: tenge(Number(goals.moved) + Number(initial.saved)),
      accounts: rows.map(r => ({ type: ACCOUNT_KINDS[r.kind] ?? r.kind, currency: r.currency, balance: tenge(r.balance) })),
    };
  }
  if (name === 'month_report') {
    const start = monthStart(args.month);
    const [totals] = await sql`SELECT
        coalesce(sum(amount_minor) FILTER (WHERE kind='income'),0) AS income,
        coalesce(sum(amount_minor) FILTER (WHERE kind='expense'),0) AS expense
      FROM moneytwin.mt_operations WHERE user_id=${user} AND happened_on >= ${start}::date AND happened_on < ${start}::date + interval '1 month'`;
    const [moves] = await sql`SELECT coalesce(sum(amount_minor),0) AS total FROM moneytwin.mt_transfers
      WHERE user_id=${user} AND happened_on >= ${start}::date AND happened_on < ${start}::date + interval '1 month'`;
    const categories = await sql`SELECT c.name,o.kind,sum(o.amount_minor) AS total FROM moneytwin.mt_operations o
      JOIN moneytwin.mt_categories c ON c.id=o.category_id WHERE o.user_id=${user} AND o.kind IN ('income','expense')
        AND o.happened_on >= ${start}::date AND o.happened_on < ${start}::date + interval '1 month'
      GROUP BY c.name,o.kind ORDER BY total DESC`;
    return { month: args.month, income: tenge(totals.income), expense: tenge(totals.expense), transfers_between_own_accounts: tenge(moves.total),
      by_category: categories.map(r => ({ category: r.name, kind: KINDS[r.kind], total: tenge(r.total) })) };
  }
  if (name === 'category_history') {
    const category = text(args.category, 'Категория', 100);
    const months = Math.min(12, Math.max(1, Number.isInteger(args.months) ? args.months : 6));
    const rows = await sql`SELECT to_char(date_trunc('month',o.happened_on),'YYYY-MM') AS month,sum(o.amount_minor) AS total
      FROM moneytwin.mt_operations o JOIN moneytwin.mt_categories c ON c.id=o.category_id
      WHERE o.user_id=${user} AND lower(c.name)=lower(${category}) AND o.kind IN ('income','expense')
        AND o.happened_on >= date_trunc('month', ${today()}::date) - make_interval(months => ${months - 1}::int)
      GROUP BY 1 ORDER BY 1`;
    return { category, months: rows.map(r => ({ month: r.month, total: tenge(r.total) })) };
  }
  if (name === 'operations') {
    const start = args.month ? monthStart(args.month) : null;
    const category = args.category ? text(args.category, 'Категория', 100) : null;
    const kind = ['income', 'expense'].includes(args.kind) ? args.kind : null;
    const rows = await sql`SELECT o.happened_on,o.kind,o.amount_minor,o.memo,c.name AS category,a.kind AS account_kind,a.currency
      FROM moneytwin.mt_operations o LEFT JOIN moneytwin.mt_categories c ON c.id=o.category_id
      JOIN moneytwin.mt_accounts a ON a.id=o.account_id
      WHERE o.user_id=${user} AND (${start}::date IS NULL OR (o.happened_on >= ${start}::date AND o.happened_on < ${start}::date + interval '1 month'))
        AND (${category}::text IS NULL OR lower(c.name)=lower(${category})) AND (${kind}::text IS NULL OR o.kind=${kind})
      ORDER BY o.happened_on DESC,o.id DESC LIMIT 30`;
    return { operations: rows.map(r => ({ date: String(r.happened_on), kind: KINDS[r.kind] ?? r.kind, category: r.category ?? 'цель',
      amount_tenge: tenge(r.amount_minor), account: ACCOUNT_KINDS[r.account_kind] ?? 'счёт', currency: r.currency,
      comment: PEOPLE.has(r.category) ? '' : mask(r.memo) })) };
  }
  if (name === 'averages') {
    const months = Math.min(6, Math.max(1, Number.isInteger(args.months) ? args.months : 3));
    const rows = await sql`SELECT to_char(date_trunc('month',happened_on),'YYYY-MM') AS month,
        coalesce(sum(amount_minor) FILTER (WHERE kind='income'),0) AS income,
        coalesce(sum(amount_minor) FILTER (WHERE kind='expense'),0) AS expense
      FROM moneytwin.mt_operations WHERE user_id=${user}
        AND happened_on >= date_trunc('month', ${today()}::date) - make_interval(months => ${months}::int)
        AND happened_on < date_trunc('month', ${today()}::date)
      GROUP BY 1 ORDER BY 1`;
    const count = rows.length || 1;
    return { completed_months_with_data: rows.length,
      average_income: tenge(rows.reduce((s, r) => s + Number(r.income), 0) / count),
      average_expense: tenge(rows.reduce((s, r) => s + Number(r.expense), 0) / count),
      months: rows.map(r => ({ month: r.month, income: tenge(r.income), expense: tenge(r.expense) })) };
  }
  if (name === 'goals') {
    const rows = await sql`SELECT g.name,g.target_minor,g.due_on,g.saved_minor + coalesce(sum(CASE WHEN o.kind='to_goal' THEN o.amount_minor
        ELSE -o.amount_minor END),0) AS saved FROM moneytwin.mt_goals g
      LEFT JOIN moneytwin.mt_operations o ON o.goal_id=g.id AND o.user_id=g.user_id WHERE g.user_id=${user} GROUP BY g.id ORDER BY g.due_on`;
    return { goals: rows.map(r => ({ name: mask(r.name, 40), target: tenge(r.target_minor), saved: tenge(r.saved), due: String(r.due_on) })) };
  }
  if (name === 'recurring') {
    const rows = await sql`SELECT r.name,r.kind,r.amount_minor,r.cadence,r.next_on,c.name AS category FROM moneytwin.mt_recurring r
      JOIN moneytwin.mt_categories c ON c.id=r.category_id WHERE r.user_id=${user} ORDER BY r.next_on`;
    const cadence = { week: 'каждую неделю', month: 'каждый месяц', year: 'каждый год' };
    return { payments: rows.map(r => ({ name: mask(r.name, 40), kind: KINDS[r.kind], amount: tenge(r.amount_minor),
      period: cadence[r.cadence], next: String(r.next_on), category: r.category })) };
  }
  if (name === 'categories') {
    const rows = await sql`SELECT name,kind FROM moneytwin.mt_categories WHERE active ORDER BY kind,name`;
    return { income: rows.filter(r => r.kind === 'income').map(r => r.name), expense: rows.filter(r => r.kind === 'expense').map(r => r.name) };
  }
  throw new ApiError('Неизвестная функция.');
}

function system() {
  return `Ты — ИИ-советник в программе учёта личных финансов MoneyTwin (Казахстан, валюта — тенге, ₸). Сегодня ${today()}.
Отвечай по-русски, коротко и по делу, обычным текстом без разметки Markdown (можно короткие списки через «•»).
Все цифры о финансах пользователя бери только из функций. Ничего не выдумывай: если данных нет, так и скажи.
Месяц для функций указывай как ГГГГ-ММ. Суммы пиши с пробелами между разрядами и знаком ₸, например 1 250 000 ₸.
Переводы между своими счетами и в цели — не доходы и не расходы.
Можно советовать, как сократить расходы и копить, но не давай персональных рекомендаций купить или продать
конкретные ценные бумаги или криптовалюту. Не проси у пользователя пароли, номера карт и другие личные данные.`;
}

// --- Действия облачной функции ---------------------------------------------------------------------------

export const ai = {
  // Состояние ИИ для профиля; enabled: true / false — согласие пользователя на отправку обезличенных данных в Google.
  async ai_settings(sql, header, args) {
    const { userId } = await session(sql, header);
    if (typeof args.enabled === 'boolean') {
      await sql`UPDATE moneytwin.mt_users SET ai_enabled=${args.enabled} WHERE id=${userId}`;
    }
    const [user] = await sql`SELECT ai_enabled FROM moneytwin.mt_users WHERE id=${userId}`;
    return { enabled: user.ai_enabled, configured: Boolean(Deno.env.get('GEMINI_API_KEY')), model: models()[0] };
  },

  // Советник: вопрос и короткая история (только тексты), ответ — после вызова функций с данными пользователя.
  async ai_chat(sql, header, args) {
    const user = await aiUser(sql, header);
    const question = text(args.question, 'Вопрос', 1000);
    const history = (Array.isArray(args.history) ? args.history : []).slice(-10)
      .filter(turn => turn && typeof turn.text === 'string' && turn.text.trim() && ['user', 'model'].includes(turn.role))
      .map(turn => ({ role: turn.role, parts: [{ text: turn.text.slice(0, 2000) }] }));
    const contents = [...history, { role: 'user', parts: [{ text: question }] }];
    const used = [];
    for (let step = 0; step < 6; step++) {
      const candidate = await gemini({
        systemInstruction: { parts: [{ text: system() }] },
        contents,
        tools: [{ functionDeclarations: TOOLS }],
        generationConfig: { maxOutputTokens: 2048 },
      });
      contents.push(candidate.content);  // как есть: с подписями размышлений модели
      const calls = candidate.content.parts.filter(part => part.functionCall);
      if (!calls.length) {
        const answer = textOf(candidate);
        if (!answer) throw new ApiError('ИИ не дал ответа. Переформулируйте вопрос.', 502);
        return { answer, used };
      }
      const replies = [];
      for (const part of calls) {
        const call = part.functionCall;
        used.push(call.name);
        let result;
        try {
          result = await runTool(sql, user, call.name, call.args ?? {});
        } catch (error) {
          result = { error: error instanceof ApiError ? error.message : 'Не удалось получить данные.' };
          if (!(error instanceof ApiError)) console.error('MoneyTwin ai tool failed', { name: call.name, code: error?.code });
        }
        replies.push({ functionResponse: { ...(call.id ? { id: call.id } : {}), name: call.name, response: { result } } });
      }
      contents.push({ role: 'user', parts: replies });
    }
    throw new ApiError('ИИ не уложился в отведённое число шагов. Уточните вопрос.', 502);
  },

  // Категории для строк без категории (выписка, «Входящие», быстрый ввод). Пользователь потом проверяет предложение.
  async ai_categories(sql, header, args) {
    await aiUser(sql, header);
    const items = (Array.isArray(args.items) ? args.items : []).slice(0, 60)
      .map((item, index) => ({ index, kind: item?.kind === 'income' ? 'income' : 'expense', memo: mask(item?.memo, 120) }))
      .filter(item => item.memo);
    if (!items.length) return [];
    const rows = await sql`SELECT id,name,kind FROM moneytwin.mt_categories WHERE active ORDER BY name`;
    const names = { income: rows.filter(r => r.kind === 'income'), expense: rows.filter(r => r.kind === 'expense') };
    const prompt = `Подбери категорию для каждой строки из выписки или записи о деньгах (Казахстан).
Категории расходов: ${names.expense.map(r => r.name).join(', ')}.
Категории доходов: ${names.income.map(r => r.name).join(', ')}.
Для расхода выбирай только из категорий расходов, для дохода — только из категорий доходов. Если не подходит ничего — «Другое».
Строки:
${items.map(item => `${item.index}. [${item.kind === 'income' ? 'доход' : 'расход'}] ${item.memo}`).join('\n')}`;
    const candidate = await gemini({
      contents: [{ role: 'user', parts: [{ text: prompt }] }],
      generationConfig: { maxOutputTokens: 2048, responseMimeType: 'application/json',
        responseJsonSchema: { type: 'object', properties: { items: { type: 'array', items: { type: 'object',
          properties: { index: { type: 'integer' }, category: { type: 'string' } }, required: ['index', 'category'] } } },
          required: ['items'] } },
    });
    const answer = jsonOf(candidate);
    const byIndex = new Map(items.map(item => [item.index, item]));
    const result = [];
    for (const row of Array.isArray(answer?.items) ? answer.items : []) {
      const item = byIndex.get(row?.index);
      const found = item && names[item.kind].find(r => r.name.toLowerCase() === String(row.category ?? '').trim().toLowerCase());
      if (found) result.push({ index: item.index, category_id: found.id, category: found.name });
    }
    return result;
  },

  // План для цели: факты считает сервер, ИИ пишет вывод и советы.
  async ai_goal_plan(sql, header, args) {
    const user = await aiUser(sql, header);
    const goalId = id(args.goal_id);
    const [goal] = await sql`SELECT g.name,g.target_minor,g.due_on,g.saved_minor + coalesce((SELECT sum(CASE WHEN o.kind='to_goal'
        THEN o.amount_minor ELSE -o.amount_minor END) FROM moneytwin.mt_operations o WHERE o.goal_id=g.id AND o.user_id=g.user_id),0) AS saved
      FROM moneytwin.mt_goals g WHERE g.id=${goalId} AND g.user_id=${user}`;
    if (!goal) throw new ApiError('Цель не найдена.', 404);
    const averages = await runTool(sql, user, 'averages', { months: 3 });
    const balance = await runTool(sql, user, 'balance', {});
    const recurring = await runTool(sql, user, 'recurring', {});
    const need = Math.max(0, tenge(goal.target_minor) - tenge(goal.saved));
    const due = new Date(String(goal.due_on) + 'T00:00:00Z');
    const now = new Date(today() + 'T00:00:00Z');
    const monthsLeft = Math.max(1, (due.getUTCFullYear() - now.getUTCFullYear()) * 12 + due.getUTCMonth() - now.getUTCMonth());
    const facts = { need, months_left: monthsLeft, required_monthly: Math.ceil(need / monthsLeft),
      average_income: averages.average_income, average_expense: averages.average_expense,
      average_left: Math.round((averages.average_income - averages.average_expense) * 100) / 100,
      free: balance.free_tenge, months_of_data: averages.completed_months_with_data };
    const prompt = `Составь короткий план накопления на цель «${mask(goal.name, 40)}».
Данные (тенге): осталось накопить ${need}; до срока ${monthsLeft} мес.; нужно откладывать ${facts.required_monthly} в месяц;
средний доход ${facts.average_income}, средний расход ${facts.average_expense} (за ${facts.months_of_data} заверш. мес.);
в среднем остаётся ${facts.average_left} в месяц; свободно сейчас ${facts.free}.
Регулярные платежи: ${JSON.stringify(recurring.payments)}.
Расходы по категориям в прошлом месяце: ${JSON.stringify((await runTool(sql, user, 'month_report', { month: lastMonth() })).by_category)}.
Оцени, реалистичен ли план, и дай 2–4 конкретных совета, где взять деньги. Пиши по-русски, суммы с ₸.`;
    const candidate = await gemini({
      systemInstruction: { parts: [{ text: system() }] },
      contents: [{ role: 'user', parts: [{ text: prompt }] }],
      generationConfig: { maxOutputTokens: 2048, responseMimeType: 'application/json',
        responseJsonSchema: { type: 'object', properties: { verdict: { type: 'string', description: 'Реалистично ли, 1–2 предложения' },
          monthly: { type: 'number', description: 'Сколько откладывать в месяц, ₸' },
          tips: { type: 'array', items: { type: 'string' }, description: '2–4 конкретных совета' } },
          required: ['verdict', 'monthly', 'tips'] } },
    });
    const answer = jsonOf(candidate);
    return { facts, verdict: String(answer.verdict ?? '').slice(0, 600), monthly: Number(answer.monthly) || facts.required_monthly,
      tips: (Array.isArray(answer.tips) ? answer.tips : []).slice(0, 4).map(tip => String(tip).slice(0, 300)) };
  },
};

function lastMonth() {
  const now = new Date(today() + 'T00:00:00Z');
  now.setUTCDate(1);
  now.setUTCMonth(now.getUTCMonth() - 1);
  return now.toISOString().slice(0, 7);
}

// Telegram: сообщение, которое обычный разбор не понял или в котором несколько трат («такси 2400 и кофе 1200»).
// Возвращает черновики [{kind, amount (тиыны), day, memo}] или null, если ИИ у пользователя выключен.
export async function aiDrafts(sql, user, raw) {
  const [row] = await sql`SELECT ai_enabled FROM moneytwin.mt_users WHERE id=${user} AND active`;
  if (!row?.ai_enabled || !Deno.env.get('GEMINI_API_KEY')) return null;
  await consumeAttempt(sql, 'ai:global', 300);
  await consumeAttempt(sql, `ai:${user}`, 40);
  const now = today();
  const prompt = `Разбери сообщение о деньгах из Telegram на отдельные записи. Сегодня ${now} (время Казахстана).
Для каждой записи: kind — "expense" (трата) или "income" (доход, «+», зарплата, получил); amount — сумма в тенге числом
(«3,5к» = 3500, «2 400» = 2400); date — ГГГГ-ММ-ДД («вчера», «позавчера», «09.12» = этот год); memo — на что, 1–4 слова
с заглавной буквы. Если суммы нет, запись не добавляй. Не больше 10 записей.
Сообщение: ${mask(raw, 300)}`;
  const candidate = await gemini({
    contents: [{ role: 'user', parts: [{ text: prompt }] }],
    generationConfig: { maxOutputTokens: 1024, responseMimeType: 'application/json',
      responseJsonSchema: { type: 'object', properties: { items: { type: 'array', items: { type: 'object', properties: {
        kind: { type: 'string', enum: ['expense', 'income'] }, amount: { type: 'number' }, date: { type: 'string' },
        memo: { type: 'string' } }, required: ['kind', 'amount', 'date', 'memo'] } } }, required: ['items'] } },
  });
  const answer = jsonOf(candidate);
  const low = new Date(Date.parse(now) - 400 * 86400e3).toISOString().slice(0, 10);
  const drafts = [];
  for (const item of (Array.isArray(answer?.items) ? answer.items : []).slice(0, 10)) {
    const minor = Math.round(Number(item?.amount) * 100);
    let date;
    try { date = day(String(item?.date ?? '')); } catch { date = now; }
    if (date > now || date < low) date = now;
    if (!Number.isSafeInteger(minor) || minor <= 0 || minor > 99_999_999_999_999) continue;
    const memo = String(item?.memo ?? '').trim().slice(0, 100);
    drafts.push({ kind: item?.kind === 'income' ? 'income' : 'expense', amount: minor, day: date, memo });
  }
  return drafts;
}
