import { ApiError, amount, id, month, text } from './validation.js';

// Семейный бюджет, как раздел «Семейный бюджет» в moneytwin/storage.py. Участник видит только счета семьи с отметкой
// «Видно семье» (mt_accounts.shared) и операции по ним; изменять чужие записи нельзя.
const familyLimit = 10;

async function familyOf(tx, user) {
  const [row] = await tx`SELECT f.id,f.name,f.owner_id FROM moneytwin.mt_family_members m
    JOIN moneytwin.mt_families f ON f.id=m.family_id WHERE m.user_id=${user}`;
  return row ?? null;
}

async function myFamily(tx, user, owner = false) {
  const family = await familyOf(tx, user);
  if (!family) throw new ApiError('Вы не состоите в семье.');
  if (owner && String(family.owner_id) !== String(user)) throw new ApiError('Это может сделать только создатель семьи.');
  return family;
}

export const family = {
  async family(tx, user) {
    const own = await familyOf(tx, user);
    if (!own) {
      return {
        family: null, members: [], pending: [],
        invites: await tx`SELECT f.id AS family_id,f.name,o.name AS owner FROM moneytwin.mt_family_invites i
          JOIN moneytwin.mt_families f ON f.id=i.family_id JOIN moneytwin.mt_users o ON o.id=f.owner_id
          WHERE i.user_id=${user} ORDER BY i.created_at`,
      };
    }
    const members = await tx`SELECT u.id,u.name,u.login,(u.id=${own.owner_id}) AS owner,
        (SELECT count(*) FROM moneytwin.mt_accounts a WHERE a.user_id=u.id AND a.shared) AS shared_accounts
      FROM moneytwin.mt_family_members m JOIN moneytwin.mt_users u ON u.id=m.user_id
      WHERE m.family_id=${own.id} ORDER BY (u.id=${own.owner_id}) DESC,m.joined_at,u.id`;
    const pending = await tx`SELECT u.id,u.name,u.login FROM moneytwin.mt_family_invites i
      JOIN moneytwin.mt_users u ON u.id=i.user_id WHERE i.family_id=${own.id} ORDER BY i.created_at`;
    return { family: { id: own.id, name: own.name, owner: String(own.owner_id) === String(user) }, members, pending, invites: [] };
  },

  async create_family(tx, user, args) {
    const name = text(args.name, 'Название семьи', 100);
    await tx`SELECT pg_advisory_xact_lock(188210450, ${Number(user) % 2 ** 31}::int)`;
    if (await familyOf(tx, user)) throw new ApiError('Вы уже состоите в семье.');
    const [row] = await tx`INSERT INTO moneytwin.mt_families(name,owner_id) VALUES (${name},${user}) RETURNING id`;
    await tx`INSERT INTO moneytwin.mt_family_members(family_id,user_id) VALUES (${row.id},${user})`;
    await tx`DELETE FROM moneytwin.mt_family_invites WHERE user_id=${user}`;
    return row.id;
  },

  async invite_family_member(tx, user, args) {
    const login = typeof args.login === 'string' ? args.login.trim().toLowerCase() : '';
    const own = await myFamily(tx, user, true);
    const [target] = await tx`SELECT id FROM moneytwin.mt_users WHERE login=${login} AND active`;
    if (!target || String(target.id) === String(user)) throw new ApiError('Пользователь с таким логином не найден.');
    if (await familyOf(tx, target.id)) throw new ApiError('Этот пользователь уже состоит в семье.');
    const [count] = await tx`SELECT (SELECT count(*) FROM moneytwin.mt_family_members WHERE family_id=${own.id}) +
      (SELECT count(*) FROM moneytwin.mt_family_invites WHERE family_id=${own.id}) AS n`;
    if (Number(count.n) >= familyLimit) throw new ApiError(`В семье может быть до ${familyLimit} человек вместе с приглашёнными.`);
    const rows = await tx`INSERT INTO moneytwin.mt_family_invites(family_id,user_id,invited_by)
      VALUES (${own.id},${target.id},${user}) ON CONFLICT DO NOTHING RETURNING user_id`;
    if (!rows.length) throw new ApiError('Приглашение этому пользователю уже отправлено.');
    return null;
  },

  async answer_family_invite(tx, user, args) {
    const familyId = id(args.family_id);
    if (typeof args.accept !== 'boolean') throw new ApiError('Проверьте данные.');
    const [invite] = await tx`SELECT 1 FROM moneytwin.mt_family_invites WHERE family_id=${familyId} AND user_id=${user} FOR UPDATE`;
    if (!invite) throw new ApiError('Приглашение не найдено или отозвано.');
    if (!args.accept) {
      await tx`DELETE FROM moneytwin.mt_family_invites WHERE family_id=${familyId} AND user_id=${user}`;
      return null;
    }
    await tx`SELECT id FROM moneytwin.mt_families WHERE id=${familyId} FOR UPDATE`;
    if (await familyOf(tx, user)) throw new ApiError('Вы уже состоите в семье. Сначала выйдите из неё.');
    const [count] = await tx`SELECT count(*) AS n FROM moneytwin.mt_family_members WHERE family_id=${familyId}`;
    if (Number(count.n) >= familyLimit) throw new ApiError('В этой семье уже нет мест.');
    await tx`INSERT INTO moneytwin.mt_family_members(family_id,user_id) VALUES (${familyId},${user})`;
    await tx`DELETE FROM moneytwin.mt_family_invites WHERE user_id=${user}`;
    return null;
  },

  async cancel_family_invite(tx, user, args) {
    const own = await myFamily(tx, user, true);
    const rows = await tx`DELETE FROM moneytwin.mt_family_invites WHERE family_id=${own.id} AND user_id=${id(args.user_id)} RETURNING user_id`;
    if (!rows.length) throw new ApiError('Приглашение не найдено.');
    return null;
  },

  async remove_family_member(tx, user, args) {
    const member = id(args.user_id);
    const own = await myFamily(tx, user, true);
    if (String(member) === String(user)) throw new ApiError('Чтобы выйти самому, нажмите «Выйти из семьи».');
    const rows = await tx`DELETE FROM moneytwin.mt_family_members WHERE family_id=${own.id} AND user_id=${member} RETURNING user_id`;
    if (!rows.length) throw new ApiError('Участник не найден.');
    return null;
  },

  async leave_family(tx, user) {
    // Создатель распускает семью: участники, приглашения и общие лимиты удаляются каскадом.
    const own = await myFamily(tx, user);
    if (String(own.owner_id) === String(user)) await tx`DELETE FROM moneytwin.mt_families WHERE id=${own.id}`;
    else await tx`DELETE FROM moneytwin.mt_family_members WHERE family_id=${own.id} AND user_id=${user}`;
    return null;
  },

  async family_overview(tx, user, args) {
    const start = month(args.month);
    const own = await familyOf(tx, user);
    if (!own) return null;
    const accounts = await tx`SELECT a.id,a.name,a.currency,u.name AS member,a.opening_minor + coalesce((SELECT sum(x.change_minor)
        FROM moneytwin.mt_account_moves x WHERE x.account_id=a.id AND x.user_id=a.user_id),0) AS balance
      FROM moneytwin.mt_accounts a JOIN moneytwin.mt_family_members m ON m.user_id=a.user_id JOIN moneytwin.mt_users u ON u.id=a.user_id
      WHERE m.family_id=${own.id} AND a.shared ORDER BY (a.user_id=${own.owner_id}) DESC,m.joined_at,a.user_id,a.id`;
    const shared = accounts.map(a => a.id);
    const ids = shared.length ? shared : [0];
    const members = await tx`SELECT u.id,u.name,coalesce(sum(o.amount_minor) FILTER (WHERE o.kind='income'),0) AS income,
        coalesce(sum(o.amount_minor) FILTER (WHERE o.kind='expense'),0) AS expense
      FROM moneytwin.mt_family_members m JOIN moneytwin.mt_users u ON u.id=m.user_id
      LEFT JOIN moneytwin.mt_operations o ON o.user_id=u.id AND o.account_id IN ${tx(ids)}
        AND o.happened_on >= ${start}::date AND o.happened_on < ${start}::date + interval '1 month'
      WHERE m.family_id=${own.id} GROUP BY u.id,u.name,m.joined_at ORDER BY (u.id=${own.owner_id}) DESC,m.joined_at,u.id`;
    const categories = await tx`SELECT c.id AS category_id,c.name AS category,sum(o.amount_minor) AS total
      FROM moneytwin.mt_operations o JOIN moneytwin.mt_categories c ON c.id=o.category_id
      WHERE o.kind='expense' AND o.account_id IN ${tx(ids)}
        AND o.happened_on >= ${start}::date AND o.happened_on < ${start}::date + interval '1 month'
      GROUP BY c.id,c.name ORDER BY total DESC,c.name`;
    const budgets = await tx`SELECT b.category_id,c.name AS category,b.limit_minor,coalesce((SELECT sum(o.amount_minor)
        FROM moneytwin.mt_operations o WHERE o.kind='expense' AND o.category_id=b.category_id AND o.account_id IN ${tx(ids)}
        AND o.happened_on >= ${start}::date AND o.happened_on < ${start}::date + interval '1 month'),0) AS spent
      FROM moneytwin.mt_family_budgets b JOIN moneytwin.mt_categories c ON c.id=b.category_id
      WHERE b.family_id=${own.id} AND b.month=${start} ORDER BY c.name`;
    const operations = await tx`SELECT o.id,o.kind,o.amount_minor,o.foreign_minor,o.happened_on,o.memo,c.name AS category,
        a.name AS account,a.currency,u.name AS member
      FROM moneytwin.mt_operations o JOIN moneytwin.mt_categories c ON c.id=o.category_id
      JOIN moneytwin.mt_accounts a ON a.id=o.account_id JOIN moneytwin.mt_users u ON u.id=o.user_id
      WHERE o.account_id IN ${tx(ids)} AND o.happened_on >= ${start}::date AND o.happened_on < ${start}::date + interval '1 month'
      ORDER BY o.happened_on DESC,o.id DESC LIMIT 300`;
    return { accounts, members, categories, budgets, operations };
  },

  async save_family_budget(tx, user, args) {
    const category = id(args.category_id);
    const start = month(args.month);
    const limit = amount(args.limit);
    const own = await myFamily(tx, user);
    const [row] = await tx`SELECT 1 FROM moneytwin.mt_categories WHERE id=${category} AND kind='expense' AND active`;
    if (!row) throw new ApiError('Выберите активную категорию расходов.');
    await tx`INSERT INTO moneytwin.mt_family_budgets(family_id,category_id,month,limit_minor) VALUES (${own.id},${category},${start},${limit})
      ON CONFLICT (family_id,category_id,month) DO UPDATE SET limit_minor=excluded.limit_minor`;
    return null;
  },

  async delete_family_budget(tx, user, args) {
    const own = await myFamily(tx, user);
    await tx`DELETE FROM moneytwin.mt_family_budgets WHERE family_id=${own.id} AND category_id=${id(args.category_id)}
      AND month=${month(args.month)}`;
    return null;
  },
};
