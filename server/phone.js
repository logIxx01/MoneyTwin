import { insertInbox, newLinkCode } from './inbox.js';
import { consumeAttempt, digest } from './security.js';
import { ApiError, amount, day, option, text } from './validation.js';

// Приложение «MoneyTwin Kaspi» для Android (папка android): передаёт операции из уведомлений Kaspi во «Входящие».
// Телефон получает свой ключ по одноразовому коду из программы. Ключ умеет только добавлять черновики и отключать
// телефон: прочитать данные или войти в аккаунт по нему нельзя. Хранится SHA-256 ключа, текст уведомлений не приходит.

function newToken() {
  return Array.from(crypto.getRandomValues(new Uint8Array(32)), value => value.toString(16).padStart(2, '0')).join('');
}

async function phoneOwner(tx, header) {
  const token = /^Bearer ([a-f0-9]{64})$/.exec(header ?? '')?.[1];
  const [found] = token ? await tx`SELECT l.user_id FROM moneytwin.mt_phone_links l JOIN moneytwin.mt_users u ON u.id=l.user_id
    WHERE l.digest=${await digest(token)} AND u.active` : [];
  if (!found) throw new ApiError('Телефон отключён от MoneyTwin. Подключите его новым кодом.', 401);
  return found.user_id;
}

// Действия с компьютера: обычный сеанс пользователя.
export const phone = {
  async phone_app(tx, user) {
    const [link] = await tx`SELECT device,linked_at,last_at FROM moneytwin.mt_phone_links WHERE user_id=${user}`;
    return { linked: Boolean(link), device: link?.device ?? null, linked_at: link?.linked_at ?? null, last_at: link?.last_at ?? null };
  },

  async phone_code(tx, user) {
    const code = newLinkCode();
    await tx`INSERT INTO moneytwin.mt_phone_codes AS c(user_id,digest,expires_at)
      VALUES (${user},${await digest(code)},now() + interval '15 minutes')
      ON CONFLICT (user_id) DO UPDATE SET digest=excluded.digest,expires_at=excluded.expires_at`;
    return { code };
  },

  async unlink_phone(tx, user) {
    await tx`DELETE FROM moneytwin.mt_phone_links WHERE user_id=${user}`;
    await tx`DELETE FROM moneytwin.mt_phone_codes WHERE user_id=${user}`;
    return null;
  },
};

// Действия с телефона: вместо сеанса — код привязки или ключ телефона.
export const phoneCalls = {
  async phone_link(sql, _header, args) {
    const code = text(args.code, 'Код', 20).toUpperCase().replace(/[\s-]/g, '');
    const device = text(args.device ?? '', 'Телефон', 60, true) || 'Android';
    await consumeAttempt(sql, 'phone_link', 100);
    return sql.begin(async tx => {
      await tx`DELETE FROM moneytwin.mt_phone_codes WHERE expires_at < now()`;
      const [found] = /^[A-Z0-9]{10}$/.test(code)
        ? await tx`DELETE FROM moneytwin.mt_phone_codes WHERE digest=${await digest(code)} RETURNING user_id` : [];
      const [user] = found ? await tx`SELECT id,name FROM moneytwin.mt_users WHERE id=${found.user_id} AND active` : [];
      if (!user) throw new ApiError('Код не подошёл или устарел. Создайте новый в программе: «Профиль» → «Подключить Android».');
      const token = newToken();
      await tx`INSERT INTO moneytwin.mt_phone_links AS l(user_id,digest,device) VALUES (${user.id},${await digest(token)},${device})
        ON CONFLICT (user_id) DO UPDATE SET digest=excluded.digest,device=excluded.device,linked_at=now(),last_at=NULL`;
      return { token, name: user.name };
    });
  },

  // Одна операция за запрос. Повтор с тем же ref (телефон не получил ответ) второй раз не записывается.
  async phone_add(sql, header, args) {
    const user = await phoneOwner(sql, header);
    if (typeof args.ref !== 'string' || !/^[a-f0-9-]{36}$/.test(args.ref)) throw new ApiError('Проверьте запись.');
    const entry = { kind: option(args.kind, ['income', 'expense'], 'Тип'), amount: amount(args.amount), day: day(args.day),
      memo: text(args.memo ?? '', 'Комментарий', 200, true), source: 'kaspi', ref: `app:${args.ref}` };
    await consumeAttempt(sql, `phone:${user}`, 300);
    return sql.begin(async tx => {
      const saved = await insertInbox(tx, user, entry);
      await tx`UPDATE moneytwin.mt_phone_links SET last_at=now() WHERE user_id=${user}`;
      return { count: saved.count };
    });
  },

  async phone_stop(sql, header) {
    const user = await phoneOwner(sql, header);
    await sql`DELETE FROM moneytwin.mt_phone_links WHERE user_id=${user}`;
    return null;
  },
};
