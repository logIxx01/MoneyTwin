import { digest, loginName, newCode } from './security.js';
import { ApiError, email, id, option, text } from './validation.js';

const roles = ['user', 'admin'];

export async function requireAdmin(tx, user) {
  const [actor] = await tx`SELECT id,name FROM moneytwin.mt_users WHERE id=${user} AND role='admin' AND active`;
  if (!actor) throw new ApiError('Эта операция доступна администратору.', 403);
  return actor;
}

async function lockAdministration(tx, user) {
  await requireAdmin(tx, user);
  await tx`SELECT pg_advisory_xact_lock(188210449)`;
  return requireAdmin(tx, user);
}

export async function log(tx, actor, action, subject) {
  await tx`INSERT INTO moneytwin.mt_admin_log(actor_id,actor_name,action,subject)
    VALUES (${actor.id},${actor.name},${action},${subject})`;
}

export const admin = {
  async admin_users(tx, user) {
    await requireAdmin(tx, user);
    return tx`SELECT id,name,login,email,role,active,email_verified_at IS NOT NULL AS email_verified FROM moneytwin.mt_users ORDER BY id`;
  },

  async admin_log(tx, user) {
    await requireAdmin(tx, user);
    return tx`SELECT id,actor_name,action,subject,created_at FROM moneytwin.mt_admin_log ORDER BY id DESC LIMIT 500`;
  },

  async admin_invite(tx, user, args) {
    const actor = await lockAdministration(tx, user);
    const name = text(args.name, 'Имя', 100);
    const login = loginName(args.login);
    const address = email(args.email);
    const role = option(args.role, roles, 'Роль');
    const [profile] = await tx`INSERT INTO moneytwin.mt_users(name,login,email,role,password_hash)
      VALUES (${name},${login},${address},${role},'!activation-required') RETURNING id`;
    const code = newCode();
    await tx`INSERT INTO moneytwin.mt_invites(user_id,digest,expires_at)
      VALUES (${profile.id},${await digest(code)},now() + interval '7 days')`;
    await tx`INSERT INTO moneytwin.mt_accounts(user_id,name,name_key,kind)
      VALUES (${profile.id},'Банковский счёт','банковский счёт','bank'),(${profile.id},'Наличные','наличные','cash')`;
    await log(tx, actor, 'Создано приглашение', login);
    return code;
  },

  async admin_edit_user(tx, user, args) {
    const actor = await lockAdministration(tx, user);
    const target = id(args.user_id);
    const name = text(args.name, 'Имя', 100);
    const address = email(args.email);
    const role = option(args.role, roles, 'Роль');
    const active = option(args.active, [true, false], 'Доступ');
    const [previous] = await tx`SELECT id,login,role,active FROM moneytwin.mt_users WHERE id=${target} FOR UPDATE`;
    if (!previous) throw new ApiError('Пользователь не найден.', 404);
    if (String(actor.id) === String(target) && (role !== 'admin' || !active)) {
      throw new ApiError('Нельзя заблокировать себя или снять свою роль администратора.');
    }
    await tx`UPDATE moneytwin.mt_users SET name=${name},email=${address},role=${role},active=${active},
      email_verified_at=CASE WHEN email=${address} THEN email_verified_at END WHERE id=${target}`;
    if (previous.role !== role || previous.active !== active) {
      await tx`DELETE FROM moneytwin.mt_sessions WHERE user_id=${target}`;
    }
    const action = previous.active !== active ? (active ? 'Разблокирован аккаунт' : 'Заблокирован аккаунт')
      : previous.role !== role ? 'Изменена роль' : 'Изменён пользователь';
    await log(tx, actor, action, previous.login);
    return null;
  },

  async admin_save_category(tx, user, args) {
    const actor = await lockAdministration(tx, user);
    const category = id(args.category_id, true);
    const name = text(args.name, 'Название категории', 100);
    const kind = option(args.kind, ['expense', 'income'], 'Тип категории');
    const active = option(args.active, [true, false], 'Статус');
    let action = 'Создана категория';
    if (category === null) {
      await tx`INSERT INTO moneytwin.mt_categories (name,name_key,kind,active) VALUES (${name},${name.toLowerCase()},${kind},${active})`;
    } else {
      const [old] = await tx`SELECT kind,active FROM moneytwin.mt_categories WHERE id=${category} FOR UPDATE`;
      if (!old) throw new ApiError('Категория не найдена.', 404);
      if (old.kind !== kind) {
        const [used] = await tx`SELECT 1 FROM moneytwin.mt_budgets WHERE category_id=${category} LIMIT 1`;
        if (used) throw new ApiError('У категории с лимитом нельзя изменить тип.');
      }
      await tx`UPDATE moneytwin.mt_categories SET name=${name},name_key=${name.toLowerCase()},kind=${kind},active=${active} WHERE id=${category}`;
      action = old.active === active ? 'Изменена категория' : active ? 'Восстановлена категория' : 'Архивирована категория';
    }
    await log(tx, actor, action, name);
    return null;
  },
};
