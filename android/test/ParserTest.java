package kz.moneytwin.phone;

/** Проверка разбора на вымышленных текстах: java -cp … kz.moneytwin.phone.ParserTest */
public final class ParserTest {
    private static int failed, count;

    private static void operation(String title, String body, String kind, long minor, String memo) {
        Parser.Result r = Parser.parse(title, body);
        report(r.status == Parser.OPERATION && kind.equals(r.kind) && r.minor == minor && memo.equals(r.memo), title, body, r);
    }

    private static void status(int status, String title, String body) {
        Parser.Result r = Parser.parse(title, body);
        report(r.status == status, title, body, r);
    }

    private static void report(boolean ok, String title, String body, Parser.Result r) {
        count++;
        if (ok) return;
        failed++;
        System.out.println("FAIL [" + title + " | " + body.replace("\n", "\\n") + "] -> " + r.status + " " + r.kind + " " + r.minor + " «" + r.memo + "» " + r.reason);
    }

    public static void main(String[] args) {
        operation("Kaspi Gold", "Покупка: 1 500 ₸\nMagnum\nДоступно: 23 456 ₸", "expense", 150000, "Magnum");
        operation("Покупка 2\u00A0500,50 ₸", "Magnum Cash&Carry. Доступно: 12\u00A0345 ₸", "expense", 250050, "Magnum Cash&Carry");
        operation("Kaspi.kz", "Оплата 990 ₸ Yandex Go", "expense", 99000, "Yandex Go");
        operation("Kaspi.kz", "Покупка 12 500 тг. ТОО Ромашка 24. Остаток 1 000 тг.", "expense", 1250000, "ТОО Ромашка 24");
        operation("Kaspi.kz", "Покупка 700 T. Coffee Boom", "expense", 70000, "Coffee Boom");
        operation("Перевод 3 000 ₸", "Асель А.\nДоступно: 9 000 ₸", "expense", 300000, "Перевод: Асель А.");
        operation("Kaspi.kz", "Вы перевели 3 000 ₸ клиенту Асель А.", "expense", 300000, "Перевод: Асель А.");
        operation("Пополнение: 10 000 ₸", "Иван И.\nДоступно: 33 456 ₸", "income", 1000000, "Пополнение: Иван И.");
        operation("Kaspi.kz", "Вам перевод 5 000 ₸ от Иван И.", "income", 500000, "Перевод: Иван И.");
        operation("Kaspi.kz", "Перевод от Иван И. 5 000 ₸", "income", 500000, "Перевод: Иван И.");
        operation("Возврат покупки", "4 200 ₸\nWildberries", "income", 420000, "Возврат: Wildberries");
        operation("Kaspi Gold", "+ 250 000 ₸\nЗарплата", "income", 25000000, "Пополнение: Зарплата");
        operation("Kaspi Gold", "Снятие 20 000 ₸\nБанкомат Kaspi", "expense", 2000000, "Банкомат");
        operation("Kaspi Gold", "Покупка 10 USD (5 200 ₸)\nSteam", "expense", 520000, "Steam");
        operation("Kaspi.kz", "Покупка: 1 500 ₸. Комиссия 0 ₸. Бонусы 15 ₸", "expense", 150000, "Kaspi");
        status(Parser.SKIP, "Kaspi.kz", "Код 1234 для оплаты 5 000 ₸. Никому не сообщайте");
        status(Parser.SKIP, "Kaspi.kz", "Покупка 5 000 ₸ отклонена. Недостаточно средств");
        status(Parser.SKIP, "Kaspi.kz", "Оплатите кредит 20 000 ₸ до 25 декабря");
        status(Parser.SKIP, "Kaspi.kz", "Перевод 50 000 ₸ на Kaspi Депозит");
        status(Parser.SKIP, "Kaspi Магазин", "Ваш заказ уже в постомате");
        status(Parser.SKIP, "Kaspi.kz", "Скидки на покупки до 500 000 ₸");
        status(Parser.UNKNOWN, "Kaspi.kz", "Покупки в рассрочку до 500 000 ₸");
        status(Parser.UNKNOWN, "Kaspi.kz", "Покупка 10 USD Steam");
        status(Parser.UNKNOWN, "Kaspi.kz", "Покупка 1 500 ₸ и 2 500 ₸");
        status(Parser.UNKNOWN, "Kaspi.kz", "Покупка 1,500 ₸");
        status(Parser.UNKNOWN, "Kaspi.kz", "1 500 ₸ Magnum");
        status(Parser.SKIP, "", "");
        System.out.println((count - failed) + " / " + count);
        if (failed > 0) System.exit(1);
    }
}
