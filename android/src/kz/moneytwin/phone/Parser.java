package kz.moneytwin.phone;

import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Разбор текста уведомления Kaspi. Без классов Android: проверяется на компьютере (test/ParserTest.java).
 * Правило простое: лучше не распознать, чем записать неверную сумму. Нераспознанное видно в приложении.
 */
final class Parser {
    static final int OPERATION = 0, SKIP = 1, UNKNOWN = 2;

    static final class Result {
        int status = UNKNOWN;
        String kind, memo = "", reason = "";
        long minor;
    }

    private static final int FLAGS = Pattern.CASE_INSENSITIVE | Pattern.UNICODE_CASE;
    private static final String TENGE = "(?:₸|тг|тенге|теңге|kzt|[tт])(?![\\p{L}\\d])\\.?";
    private static final Pattern AMOUNT = Pattern.compile(
            "(?<![\\d.,])([+−–-]?) ?(\\d{1,3}(?: \\d{3})+|\\d+)(?:[.,](\\d{1,2}))? ?" + TENGE, FLAGS);
    // Суммы после этих слов — не сама операция: остаток, комиссия, бонусы, «до 500 000 ₸» из рекламы.
    private static final Pattern NOT_OPERATION = Pattern.compile(
            "(?:доступно|остаток|остатк\\p{L}*|баланс|қолжетімді|қалдық|комисси\\p{L}*|бонус\\p{L}*|лимит\\p{L}*|(?<!\\p{L})до|(?<!\\p{L})свыше)[^\\d\\n]{0,20}$", FLAGS);
    private static final Pattern REFUSED = Pattern.compile(
            "(?<!\\p{L})(?:код(?!\\p{L})|парол|отклон|отказ|отмен|недостаточно|не удалось|не прош|ошибк|қате)", FLAGS);
    private static final Pattern REMINDER = Pattern.compile(
            "(?<!\\p{L})(?:оплатите|погасите|внесите|пополните|напомина|ожидает|выставил|запрос|одобрен|предодобрен|акци[яию]|скидк|выигр|предстоит|завтра)", FLAGS);
    private static final Pattern OWN = Pattern.compile(
            "депозит|между своими|со своего|на свой сч|свою карт|своей карт", FLAGS);
    private static final Pattern REFUND = Pattern.compile("(?<!\\p{L})(?:возврат|қайтар)\\p{L}*", FLAGS);
    private static final Pattern INCOME = Pattern.compile(
            "(?<!\\p{L})(?:пополнен|поступ|зачислен|получен|получил|вам перев|перевод от|входящ|толықтыр|түсті|түсім)\\p{L}*", FLAGS);
    private static final Pattern EXPENSE = Pattern.compile(
            "(?<!\\p{L})(?:покупк|оплат|оплач|плат[её]ж|списан|снят|перевод|вы перев[её]л|перев[её]л|отправлен|сатып алу|төлем|аударым)\\p{L}*", FLAGS);
    private static final Pattern NOISE = Pattern.compile(
            "(?<!\\p{L})(?:kaspi(?:\\.kz| gold| bank)?|карт[аыуе]|с карты|на карту|сумма|успешно|выполнен\\p{L}*|совершен\\p{L}*|на сумму)(?!\\p{L})|[*•]+ ?\\d{4}", FLAGS);

    private Parser() { }

    static Result parse(String title, String body) {
        Result result = new Result();
        String text = clean(title) + "\n" + clean(body);
        if (REFUSED.matcher(text).find()) return skip(result, "код, отказ или отмена");
        if (REMINDER.matcher(text).find()) return skip(result, "напоминание или реклама");

        long value = -1;
        String sign = "";
        boolean several = false;
        StringBuilder rest = new StringBuilder();
        int end = 0;
        Matcher amounts = AMOUNT.matcher(text);
        while (amounts.find()) {
            rest.append(text, end, amounts.start()).append(' ');
            end = amounts.end();
            if (NOT_OPERATION.matcher(text.substring(0, amounts.start())).find()) continue;
            long found = minor(amounts.group(2), amounts.group(3));
            if (value >= 0 && found != value) several = true;
            value = found;
            if (!amounts.group(1).isEmpty()) sign = amounts.group(1);
        }
        rest.append(text.substring(end));

        int income = start(INCOME, text), expense = start(EXPENSE, text);
        boolean refund = REFUND.matcher(text).find();
        boolean operation = refund || income >= 0 || expense >= 0 || !sign.isEmpty();
        if (value < 0 && !operation) return skip(result, "не операция");
        if (value < 0) { result.reason = "не нашлась сумма в тенге"; return result; }
        if (several) { result.reason = "в тексте несколько сумм"; return result; }
        if (value == 0 || value > 99_999_999_999_999L) { result.reason = "необычная сумма"; return result; }
        if (OWN.matcher(text).find()) return skip(result, "перевод между своими счетами");
        if (!operation) { result.reason = "непонятно, доход это или расход"; return result; }

        boolean in = refund || (income >= 0 && (expense < 0 || income <= expense)) || (income < 0 && expense < 0 && sign.equals("+"));
        if (!refund && !sign.isEmpty() && sign.equals("+") != in) { result.reason = "непонятно, доход это или расход"; return result; }
        result.status = OPERATION;
        result.kind = in ? "income" : "expense";
        result.minor = value;
        result.memo = memo(rest.toString(), text, in, refund);
        return result;
    }

    private static Result skip(Result result, String reason) {
        result.status = SKIP;
        result.reason = reason;
        return result;
    }

    private static int start(Pattern pattern, String text) {
        Matcher matcher = pattern.matcher(text);
        return matcher.find() ? matcher.start() : -1;
    }

    private static long minor(String whole, String cents) {
        String digits = whole.replace(" ", "");
        if (digits.length() > 12) return Long.MAX_VALUE;
        long part = cents == null ? 0 : Long.parseLong(cents.length() == 1 ? cents + "0" : cents);
        return Long.parseLong(digits) * 100 + part;
    }

    static String clean(String value) {
        if (value == null) return "";
        return value.replaceAll("[\\u00A0\\u2007\\u2009\\u202F\\t]", " ").replaceAll("[\\u200B-\\u200F\\u2060\\uFEFF]", "")
                .replaceAll("\\r", "\n").replaceAll(" {2,}", " ").trim();
    }

    /** Описание: магазин или имя. Слово «Перевод» нужно программе, чтобы подставить категорию. */
    private static String memo(String rest, String text, boolean in, boolean refund) {
        String name = "";
        for (String part : rest.split("\\n|(?<=\\p{L}{3})\\. |; ")) {
            if (NOT_OPERATION.matcher(part).find()) part = part.replaceAll("(?iu)(доступно|остаток|баланс|қолжетімді|қалдық|комисси\\p{L}*|бонус\\p{L}*).*$", "");
            for (Pattern pattern : new Pattern[]{REFUND, INCOME, EXPENSE, NOISE}) part = pattern.matcher(part).replaceAll(" ");
            part = part.replaceAll("(?iu)\\d[\\d .,]*(?:usd|eur|rub|cny|[$€₽])", " ").replaceAll("\\( *\\)", " ");
            part = part.replaceAll("(?iu)(?<!\\p{L})(от|для|на|в|с|по|из|клиенту|получатель|отправитель|продавец|магазин)(?= *[:,.]? *($|\\p{Lu}| ))", " ")
                    .replaceAll("[ ,;:]*[\\r]+", " ").replaceAll(" {2,}", " ").replaceAll("^[\\s,.;:!+−–-]+|[\\s,;:!+−–-]+$", "").replaceAll("(?<=[\\p{L}\\d]{2})\\.+$", "");
            if (part.codePoints().filter(Character::isLetterOrDigit).count() >= 2) { name = part; break; }
        }
        String lower = text.toLowerCase(java.util.Locale.ROOT);
        String kind = refund ? "Возврат" : lower.contains("перевод") || lower.contains("перевел") || lower.contains("перевёл") || lower.contains("аударым") ? "Перевод"
                : in ? "Пополнение" : "";
        String memo = kind.isEmpty() ? name : name.isEmpty() ? kind : kind + ": " + name;
        if (memo.isEmpty()) memo = "Kaspi";
        return memo.length() > 120 ? memo.substring(0, 120).trim() : memo;
    }
}
