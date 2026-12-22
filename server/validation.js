export class ApiError extends Error {
  constructor(message, status = 400) {
    super(message);
    this.status = status;
  }
}

export function text(value, field, max, optional = false) {
  if (typeof value !== 'string' || value.includes('\0') || value.trim().length > max || (!optional && !value.trim())) {
    throw new ApiError(`Проверьте поле «${field}».`);
  }
  return value.trim();
}

export function option(value, choices, field) {
  if (!choices.includes(value)) throw new ApiError(`Проверьте поле «${field}».`);
  return value;
}

export function integer(value, field, min, max = Number.MAX_SAFE_INTEGER) {
  if (!Number.isSafeInteger(value) || value < min || value > max) throw new ApiError(`Проверьте поле «${field}».`);
  return value;
}

export function id(value, optional = false) {
  return value == null && optional ? null : integer(value, 'Идентификатор', 1);
}

export function amount(value, min = 1) {
  return integer(value, 'Сумма', min, 99_999_999_999_999);
}

export function day(value) {
  if (typeof value !== 'string' || !/^(1899|19\d{2}|2[01]\d{2}|2200)-\d{2}-\d{2}$/.test(value)) throw new ApiError('Проверьте дату.');
  const date = new Date(value + 'T00:00:00Z');
  if (!Number.isFinite(date.valueOf()) || date.toISOString().slice(0, 10) !== value) throw new ApiError('Проверьте дату.');
  return value;
}

export function month(value) {
  return day(value).slice(0, 7) + '-01';
}

export function object(value) {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) throw new ApiError('Проверьте данные.');
  return value;
}

export function email(value) {
  const address = text(value, 'Электронная почта', 200, true).toLowerCase();
  if (address && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(address)) throw new ApiError('Проверьте адрес электронной почты.');
  return address;
}
