"""Раздел «Решения»: хватит ли денег на покупку, какая цель важнее, кредит или накопления, вклады, падение дохода."""
from datetime import date, timedelta
from functools import partial
from decimal import ROUND_DOWN, Decimal

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QDateEdit, QFrame, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from .finance import (CHOICE_WEIGHTS, GAP_DAYS, GOAL_LIMIT, GOAL_RULES, GOAL_WEIGHTS, PURCHASE_CHECK, UserError, cash_forecast, choice_switches, deposit_choice,
                      credit_or_save, goal_priorities, income_drop, minor, money, months_count, next_due,
                      per_month, percent, purchase_choice, purchase_money, purchase_plan, shift_month, tenge)
from .widgets import BalanceChart, button, card, combo, empty_state, field, icon, label, qdate, table, tune_calendar


DECISION_TABS = [('afford', 'Могу ли я купить?', 'decisionAfford'), ('goals', 'Какая цель важнее', 'decisionGoals'),
                 ('credit', 'Кредит или накопить', 'decisionCredit'), ('deposit', 'Вклады', 'decisionDeposit'),
                 ('drop', 'Если доход упадёт', 'decisionDrop')]

CREDIT_FIELDS = [('price', 'Цена покупки, ₸', '600 000', 'money'), ('rate', 'Ставка кредита, % годовых', '25', 'percent'),
                 ('months', 'Срок кредита, мес.', '12', 'months'), ('deposit', 'Ставка вклада, % годовых', '14', 'percent'),
                 ('growth', 'Рост цены за год, %', '8', 'percent')]
DEPOSIT_FIELDS = [('amount', 'Сумма вклада, ₸', '500 000', 'money'), ('topup', 'Пополнение в месяц, ₸', '50 000', 'money0'),
                  ('need', 'Деньги понадобятся через, мес.', '0', 'months0')]
# Название, ставка, срок, проценты каждый месяц, можно ли снять раньше срока.
DEPOSIT_OFFERS = [('Банк 1', '14', '12', True, False), ('Банк 2', '14,5', '12', False, False), ('Банк 3', '13,5', '12', True, True)]
DEPOSIT_CRITERIA = [('income', 'Получить больше', 3), ('term', 'Вернуть деньги раньше', 2), ('access', 'Снять в любой момент', 2)]
DEPOSIT_ACCESS = [('Нельзя', False), ('Можно', True)]
CHOICE_CRITERIA = [('cost', 'Потратить меньше'), ('wait', 'Купить раньше'), ('cushion', 'Сохранить запас'), ('gap', 'Не уйти в минус')]
CHOICE_RESERVES = [('Любой', 0), ('1 месяц расходов', 1), ('2 месяца расходов', 2), ('3 месяца расходов', 3), ('6 месяцев расходов', 6)]
CAPITALIZE = [('Каждый месяц на вклад', True), ('В конце срока', False)]


def months_text(count):
    count = int(count)
    tail = 'месяц' if count % 10 == 1 and count % 100 != 11 else (
        'месяца' if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14 else 'месяцев')
    return f'{count} {tail}'


def number_text(value):
    return f'{value}'.replace('.', ',')


def share_text(value):
    return number_text(value) + ' %'


class DecisionPages:
    def page_decisions(self, layout):
        self.screen_title(layout, 'Решения', 'Покупка по прогнозу, очередь целей, кредит, вклады и падение дохода')
        tabs = QHBoxLayout()
        tabs.setSpacing(6)
        for key, caption, name in DECISION_TABS:
            tab = button(caption, lambda _=False, k=key: self.safe(lambda: self.open_decision(k)), 'tab', name)
            tab.setProperty('current', self.decision_tab == key)
            tabs.addWidget(tab)
        tabs.addStretch()
        layout.addLayout(tabs)
        self.section_hint(layout, 'decisions')
        today = date.today()
        history = [row for row in self.store.monthly_totals(today.replace(day=1), 3) if row['income'] or row['expense']]
        if self.decision_tab == 'afford':
            self.afford_calculator(layout, history)
        elif self.decision_tab == 'goals':
            self.goals_calculator(layout, history)
        elif self.decision_tab == 'deposit':
            self.deposit_calculator(layout)
        elif self.decision_tab == 'drop':
            self.drop_calculator(layout, history)
        else:
            self.credit_calculator(layout, history)

    def open_decision(self, tab):
        self.decision_tab = tab
        self.go('decisions')

    # --- Общие части калькуляторов ----------------------------------------------------------

    def calculator(self, layout, title, specs, render, note='', extra=None):
        """Карточка с полями и блок результатов, который пересчитывается при каждом изменении поля."""
        if self.screen_key != self.scroll_key():  # открыт заново, а не перестроен: подробный расчёт снова скрыт
            self.why_open = False
        panel, box = card(padding=16)
        self.card_header(box, title)
        if note:
            box.addWidget(label(note, 'caption', True))
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(4)
        fields = {}
        for index, (key, caption, default, _) in enumerate(specs):
            row, column = divmod(index, 3)
            grid.addWidget(label(caption, 'muted'), row * 2, column)
            widget = field(self.decision_inputs.get(key, default), f'calc_{key}')
            widget.setClearButtonEnabled(False)
            grid.addWidget(widget, row * 2 + 1, column)
            fields[key] = widget
        for column in range(3):
            grid.setColumnStretch(column, 1)
        box.addLayout(grid)
        controls, signals = extra(box) if extra else ({}, [])
        layout.addWidget(panel)
        holder = QWidget()
        place = QVBoxLayout(holder)
        place.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(holder)
        kinds = {key: kind for key, _, _, kind in specs}

        def refresh():
            for key, widget in fields.items():
                self.decision_inputs[key] = widget.text()
            while place.count():
                old = place.takeAt(0).widget()
                old.setParent(None)  # сразу убрать из окна, удаление — позже
                old.deleteLater()
            content = QWidget()
            body = QVBoxLayout(content)
            body.setContentsMargins(0, 0, 0, 0)
            body.setSpacing(16)
            try:
                values = {key: self.calc_value(kinds[key], fields[key].text(), caption)
                          for key, caption, _, _ in specs}
                values.update({key: read() for key, read in controls.items()})
                render(body, values)
            except UserError as error:
                body.addWidget(label(str(error), 'error', True))
            place.addWidget(content)

        for widget in fields.values():
            widget.textChanged.connect(lambda _: self.safe(refresh))
        for signal in signals:
            signal.connect(lambda *_: self.safe(refresh))
        refresh()

    def read_input(self, key, widget, kind, caption):
        value = widget.currentData() if kind == 'choice' else widget.text()
        self.decision_inputs[key] = value
        return value if kind == 'choice' else self.calc_value(kind, value, caption)

    @staticmethod
    def calc_value(kind, text, caption):
        if kind == 'percent':
            return percent(text, caption)
        if kind == 'months':
            return months_count(text, caption)
        if kind == 'months0':
            return 0 if text.strip() in ('', '0') else months_count(text, caption)
        if kind == 'text':
            return text.strip()
        try:
            return minor(text, zero=kind == 'money0')
        except UserError as error:
            raise UserError(f'Поле «{caption}»: {str(error)[0].lower()}{str(error)[1:]}') from None

    def conclusion(self, layout, text, ok, name):
        notice = QFrame()
        notice.setProperty('notice', True)
        row = QHBoxLayout(notice)
        row.setContentsMargins(14, 10, 14, 10)
        mark = label()
        mark.setPixmap(icon('circle-check' if ok else 'circle-alert', self.colors['good' if ok else 'danger']).pixmap(20, 20))
        row.addWidget(mark)
        message = label(text, None, True)
        message.setObjectName(name)
        row.addWidget(message, 1)
        layout.addWidget(notice)

    def explain(self, layout, steps):
        """«Почему такой вывод»: расчёт по шагам — формула и числа пользователя. Скрыт, пока не нажата кнопка."""
        row = QHBoxLayout()
        toggle = button('', None, 'link', 'whyButton')
        row.addWidget(toggle)
        row.addStretch()
        layout.addLayout(row)
        panel, box = card(padding=16)
        panel.setObjectName('whyCard')
        self.card_header(box, 'Расчёт по шагам')
        for index, (title, formula, text) in enumerate(steps, 1):
            column = QVBoxLayout()
            column.setSpacing(2)
            column.addWidget(label(f'{index}. {title}', 'heading'))
            column.addWidget(label(formula[:1].upper() + formula[1:], 'caption', True))
            result = label(text, None, True)
            result.setObjectName(f'whyStep{index}')
            column.addWidget(result)
            box.addLayout(column)
        layout.addWidget(panel)

        def show():
            panel.setVisible(self.why_open)
            toggle.setText('Скрыть расчёт' if self.why_open else 'Почему такой вывод?')

        def press():
            self.why_open = not self.why_open
            show()

        toggle.clicked.connect(press)
        show()

    def score_step(self, option, weights, names):
        """Шаг «итог в баллах» для лучшего варианта матрицы."""
        used = [(key, weights[key], rating) for key, rating in option['ratings'].items()]
        formula = 'Σ важность × оценка / Σ важность × 100. Оценка: 1 — лучший вариант по критерию, 0 — худший'
        if not used:
            return 'Итог в баллах', formula, 'Остальные варианты не подходят или уступают по всем критериям, сравнивать не с чем: 100 из 100.'
        parts = ' + '.join(f"{weight} × {number_text(rating.quantize(Decimal('0.01')))}" for _, weight, rating in used)
        legend = ', '.join(f'«{names[key].lower()}» — {CHOICE_WEIGHTS[weight].lower()}' for key, weight, _ in used)
        return 'Итог в баллах', formula, f"({parts}) / {sum(weight for _, weight, _ in used)} × 100 ≈ {option['score']}. Важность: {legend}."

    def stability_note(self, body, steady, title, name):
        share = f"этот вариант остаётся лучшим в {steady['kept']} из {steady['total']} сочетаний важности ({steady['share']} %)"
        rival = f" Чаще всего его обходит {title(steady['rival'])}." if steady['rival'] else ''
        if steady['share'] >= 80:
            text = f'Вывод устойчив: {share}.'
        elif steady['share'] >= 60:
            text = f'Вывод зависит от важности: {share}.{rival}'
        else:
            text = f'Вывод неустойчив: {share}.{rival} Варианты близки: решите, что для вас главное, и проверьте важность.'
        self.conclusion(body, text, steady['share'] >= 60, name)

    def result_table(self, layout, title, headers, rows, name, right, tones=(), current=None, caption=''):
        panel, box = card(padding=16)
        self.card_header(box, title)
        view = table(headers, [(i, cells) for i, cells in enumerate(rows)], name=name, right=right, stretch=0)
        view.setFixedHeight(38 * len(rows) + 46)  # строки, шапка и рамка — без лишней прокрутки
        for (row, column), tone in tones:
            view.item(row, column).setForeground(QColor(self.colors[tone]))
        if current is not None:
            for column in range(len(headers)):
                cell = view.item(current, column)
                cell.setBackground(QColor(self.colors['active']))
                font = cell.font()
                font.setBold(True)
                cell.setFont(font)
        box.addWidget(view)
        if caption:
            box.addWidget(label(caption, 'caption', True))
        layout.addWidget(panel)

    # --- Могу ли я купить? -------------------------------------------------------------------

    def afford_calculator(self, layout, history):
        """Покупка накладывается на прогноз свободных денег из «Платежей»: те же платежи, доходы и обычные траты."""
        today = date.today()
        items = self.store.recurring()
        free = self.store.summary(today.replace(day=1))['free']
        forecast = cash_forecast(free, items,
                                 [r['expense'] for r in history if r['expense']], today, 365 + PURCHASE_CHECK)
        points = forecast['points']
        salary = any(item['kind'] == 'income' for item in items)
        extra = tenge(Decimal(sum(r['income'] for r in history)) / len(history)) - forecast['regular_income'] if history else 0
        specs = [('afford_price', 'Цена покупки, ₸', '100 000', 'money'), ('afford_reserve', 'Оставить про запас, ₸', '0', 'money0')]

        def day_extra(box):
            edit = QDateEdit(qdate(max(self.decision_inputs.get('afford_day', today), today)))
            edit.setDisplayFormat('dd.MM.yyyy')
            edit.setCalendarPopup(True)
            edit.setDateRange(qdate(today), qdate(today + timedelta(days=365)))
            edit.setObjectName('calc_afford_day')
            edit.setMinimumWidth(160)
            edit.setAccessibleName('День покупки')
            tune_calendar(edit.calendarWidget(), self.colors)
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(label('День покупки', 'muted'))
            row.addWidget(edit)
            for caption, day in (('Сегодня', today), ('Через месяц', next_due(today, 'month', today.day))):
                row.addWidget(button(caption, partial(edit.setDate, qdate(day)), 'chip'))
            row.addStretch()
            box.addLayout(row)

            def read():
                self.decision_inputs['afford_day'] = edit.date().toPython()
                return self.decision_inputs['afford_day']

            return {'day': read}, [edit.dateChanged]

        def reason(option):
            """Платёж, после которого остаток самый низкий."""
            spent = [e for e in forecast['events'] if e['day'] == option['low_day'] and e['change'] < 0]
            return f" после платежа «{min(spent, key=lambda e: e['change'])['item']['name']}»" if spent else ''

        def render(body, v):
            price, reserve, day = v['afford_price'], v['afford_reserve'], v['day']
            plan = purchase_plan(points, price, day, reserve)
            chosen, later = plan['chosen'], plan['later']
            when = 'сегодня' if day == today else f'{day:%d.%m.%Y}'
            self.metric_row(body, [
                ('Ответ', 'Можно' if chosen['ok'] else 'Лучше подождать' if later else 'Не хватит',
                 f'Покупка {when}', 'good' if chosen['ok'] else 'danger', 'affordAnswer'),
                ('Останется после покупки', money(tenge(chosen['left'])), 'Свободных денег в день покупки',
                 'danger' if chosen['left'] < 0 else None, 'affordLeft'),
                ('Самый низкий остаток', money(tenge(chosen['low'])), f"{chosen['low_day']:%d.%m.%Y}, за {PURCHASE_CHECK} дней после покупки",
                 'danger' if chosen['low'] < reserve else None, 'affordLow'),
                ('Можно потратить в этот день', money(chosen['most']), 'Без нехватки денег потом', None, 'affordMost'),
            ])
            keep = f' и останется запас {money(reserve)}' if reserve else ''
            if chosen['ok']:
                text = (f"Да, покупка {when} вам по силам: денег хватит на все платежи{keep}. Самый низкий остаток — "
                        f"{money(tenge(chosen['low']))}, {chosen['low_day']:%d.%m.%Y}{reason(chosen)}.")
            else:
                goal = f'запаса {money(reserve)}' if reserve else 'нуля'
                if chosen['before'] < reserve:
                    text = (f"Даже без этой покупки остаток опустится ниже {goal}: {money(tenge(chosen['before']))}, "
                            f"{chosen['low_day']:%d.%m.%Y}{reason(chosen)}. ")
                elif chosen['left'] < 0:
                    text = f"Покупка {when} не по силам: в этот день не хватит {money(tenge(-chosen['left']))}. "
                else:
                    text = (f"В день покупки денег хватит, но {chosen['low_day']:%d.%m.%Y}{reason(chosen)} остаток станет "
                            f"{money(tenge(chosen['low']))} — ниже {goal} на {money(tenge(chosen['short']))}. ")
                if later:
                    text += f"Подождите до {later['day']:%d.%m.%Y}: с этого дня покупка проходит по прогнозу."
                else:
                    text += ("За ближайший год подходящего дня в прогнозе нет. " + (f"В выбранный день можно потратить до {money(chosen['most'])}."
                                                                 if chosen['most'] else 'Накопите на покупку через цель или сократите траты.'))
            if not salary:
                text += (' В «Платежах» нет регулярных доходов, поэтому прогноз только тратит деньги. Добавьте зарплату — '
                         'ответ станет точнее.')
            elif not chosen['ok'] and extra > 0:
                text += (f' Прогноз считает только регулярные доходы, а в среднем вы получаете ещё {money(extra)} в месяц сверх них: '
                         'если эти деньги придут, покупка может стать возможной раньше.')
            self.conclusion(body, text, chosen['ok'], 'affordConclusion')
            until = [e['change'] for e in forecast['events'] if e['day'] <= day]
            came, paid = sum(c for c in until if c > 0), -sum(c for c in until if c < 0)
            spent = free + came - paid - price - chosen['left']
            steps = [
                ('Обычные траты за день', '(средние расходы в месяц − регулярные платежи) × 12 / 365, не меньше нуля',
                 f"({money(forecast['average'])} − {money(forecast['regular_expense'])}) × 12 / 365 → {money(forecast['daily'])} в день."
                 if forecast['months'] else 'Завершённых месяцев с расходами нет, обычные траты не учитываются.'),
                ('Остаток в день покупки', 'свободно сейчас + поступления − платежи − обычные траты − цена',
                 f"{money(free)} + {money(came)} − {money(paid)} − {money(spent)} − {money(price)} = {money(chosen['left'])}."),
                (f'Самый низкий остаток за {PURCHASE_CHECK} дней', 'наименьший остаток дня по прогнозу после покупки',
                 f"{chosen['low_day']:%d.%m.%Y}{reason(chosen)}: {money(chosen['low'])}."),
                ('Проверка', 'самый низкий остаток не меньше запаса',
                 f"{money(chosen['low'])} {'≥' if chosen['ok'] else '<'} {money(reserve)} — "
                 f"{'можно покупать' if chosen['ok'] else 'не хватает ' + money(chosen['short'])}."),
            ]
            if not chosen['ok']:
                steps.append(('Ближайший подходящий день', f"проверка из шага 4 повторяется для каждого следующего дня, до {plan['options'][-1]['day']:%d.%m.%Y}",
                              f"{later['day']:%d.%m.%Y}: самый низкий остаток {money(later['low'])}." if later else 'Такого дня нет.'))
            self.explain(body, steps)

            days = {day: 'Выбранный день', today: 'Сегодня'}
            for count in (1, 2, 3):
                days.setdefault(next_due(today, 'month', today.day) if count == 1 else
                                next_due(shift_month(today, count - 1), 'month', today.day), f'Через {months_text(count)}')
            if plan['soonest']:
                days.setdefault(plan['soonest']['day'], 'Самый ранний подходящий день')
            if later:
                days.setdefault(later['day'], 'Ближайший подходящий день')
            rows, tones, order = [], [], sorted(days)
            for i, moment in enumerate(order):
                option = plan['options'][(moment - today).days]
                rows.append([days[moment], f'{moment:%d.%m.%Y}', money(tenge(option['left'])), money(tenge(option['low'])),
                             f"{option['low_day']:%d.%m.%Y}", 'Можно' if option['ok'] else f"Не хватит {money(tenge(option['short']))}"])
                tones.append(((i, 5), 'good' if option['ok'] else 'danger'))
            self.result_table(body, 'Когда лучше купить', ['Вариант', 'День', 'Останется', 'Самый низкий остаток', 'Когда', 'Итог'], rows,
                              'affordTable', (2, 3), tones, current=order.index(day), caption=(
                                  f'Покупка по силам, если {PURCHASE_CHECK} дней после неё остаток не опускается ниже запаса. Прогноз тот же, что в '
                                  'разделе «Платежи»: свободные деньги ± регулярные платежи − обычные траты. Деньги в целях и будущие '
                                  'взносы на них не учитываются.'))

            panel, box = card(padding=16)
            self.card_header(box, 'Свободные деньги, если купить')
            shown = points[:max(90, (day - today).days + PURCHASE_CHECK) + 1]
            events = [{**e, 'after': e['after'] - price if e['day'] > day else e['after']}
                      for e in forecast['events'] if e['day'] <= shown[-1][0]]
            events.append({'day': day, 'due': day, 'change': -price, 'after': tenge(chosen['left']), 'first': True, 'overdue': False,
                           'item': {'id': 0, 'name': 'Покупка', 'kind': 'expense', 'amount_minor': price}})
            box.addWidget(BalanceChart(self.colors, [(d, value - price if d >= day else value) for d, value in shown], events))
            body.addWidget(panel)

            actions = QHBoxLayout()
            actions.addStretch()
            if not salary:
                actions.addWidget(button('Добавить доход в «Платежи»', lambda: self.safe(lambda: self.go('payments')), name='affordPayments'))
            if not chosen['ok']:
                actions.addWidget(button('Создать цель на покупку', lambda: self.safe(lambda: self.goal_form(preset={
                    'name': 'Покупка', 'target': price, 'due': later['day'] if later else None})), 'primary', 'affordGoal'))
            body.addLayout(actions)

        self.calculator(layout, 'Могу ли я это купить?', specs, render,
                        'Введите цену и день покупки — MoneyTwin проверит по прогнозу, хватит ли потом денег на платежи и обычные траты.',
                        day_extra)

    # --- Какая цель важнее --------------------------------------------------------------------

    def goals_calculator(self, layout, history):
        today = date.today()
        goals = [g for g in self.store.goals() if g['saved_minor'] < g['target_minor']]
        if not goals:
            panel, box = card(padding=8)
            box.addWidget(empty_state(self.colors, 'target', 'Делить пока нечего',
                                      'Создайте хотя бы одну цель — здесь появится совет, сколько и на что откладывать каждый месяц.',
                                      button('+  Создать цель', lambda: self.safe(self.goal_form), 'primary', 'decisionNewGoal')))
            layout.addWidget(panel)
            return
        surplus = tenge(Decimal(sum(r['income'] - r['expense'] for r in history)) / len(history)) if history else 0
        specs = [('goal_budget', 'Готовы откладывать в месяц, ₸', money(surplus, currency=False) if surplus > 0 else '50 000', 'money')]
        note = (f'Подставлено то, что у вас в среднем остаётся за месяц (за {months_text(len(history))}). Сумму можно изменить. '
                if surplus > 0 else 'Введите сумму, которую готовы откладывать каждый месяц. ') + 'Отметьте, какие цели важнее.'

        def weights_extra(box):
            grid = QGridLayout()
            grid.setHorizontalSpacing(16)
            grid.setVerticalSpacing(6)
            controls, signals = {}, []
            for row, goal in enumerate(goals):
                grid.addWidget(label(goal['name']), row, 0)
                grid.addWidget(label(f"осталось {money(goal['target_minor'] - goal['saved_minor'])} · до {goal['due_on']:%d.%m.%Y}", 'muted'), row, 1)
                choice = combo([(f'Важность: {title.lower()}', value) for value, title in GOAL_WEIGHTS.items()],
                               self.decision_inputs.get(f"weight{goal['id']}", 2))
                choice.setObjectName(f"calc_weight{goal['id']}")
                choice.setAccessibleName(f"Важность цели «{goal['name']}»")
                grid.addWidget(choice, row, 2)
                controls[goal['id']] = partial(self.read_input, f"weight{goal['id']}", choice, 'choice', 'Важность')
                signals.append(choice.currentIndexChanged)
            for column in range(3):
                grid.setColumnStretch(column, 1)
            rule = combo([(title, key) for key, (title, _) in GOAL_RULES.items()], self.decision_inputs.get('goal_rule', 'delay'))
            rule.setObjectName('calc_goal_rule')
            rule.setAccessibleName('Что считать лучшим способом')
            grid.setRowMinimumHeight(len(goals), 8)
            grid.addWidget(label('Что считать лучшим способом', 'muted'), len(goals) + 1, 0, 1, 2)
            grid.addWidget(rule, len(goals) + 1, 2)
            controls['rule'] = partial(self.read_input, 'goal_rule', rule, 'choice', 'Что считать лучшим')
            signals.append(rule.currentIndexChanged)
            box.addLayout(grid)
            return controls, signals

        def finish_text(months):
            return 'Больше 50 лет' if months is None else f'{shift_month(today, months):%m.%Y}'

        def render(body, v):
            budget = v['goal_budget']
            result = goal_priorities(goals, budget, {g['id']: v[g['id']] for g in goals}, today, v['rule'])
            best, enough, count = result['best'], result['enough'], len(goals)
            short = max(enough - budget, 0)
            self.metric_row(body, [
                ('Откладываете в месяц', money(budget), 'На все цели вместе', None, 'goalsBudget'),
                ('Нужно, чтобы успеть всё', money(enough), 'Наименьшая сумма в месяц', None, 'goalsEnough'),
                ('Не хватает в месяц', money(short), 'Все цели успевают' if not short else 'Часть целей опоздает',
                 'danger' if short else None, 'goalsShort'),
                ('Успеют в срок', f"{best['on_time']} из {count}", f"Способ: {best['title'].lower()}",
                 'good' if best['on_time'] == count else None, 'goalsOnTime'),
            ])
            first = [f"«{g['name']}» — {money(best['first'][g['id']])}" for g in
                     sorted(result['goals'], key=lambda g: -best['first'][g['id']]) if best['first'][g['id']]]
            lead = f"Лучший способ по правилу «{GOAL_RULES[v['rule']][0].lower()}»" if count > 1 else 'Лучший способ'
            text = f"{lead} — «{best['title'].lower()}». В этом месяце: {', '.join(first)}."
            spare = budget - sum(best['first'].values())
            if best['on_time'] == count:
                text += ' Все цели будут готовы в срок' + (f", {money(spare)} в месяц останутся свободными." if spare > 0 else '.')
            else:
                late = [f"«{g['name']}» на {months_text(best['late'][g['id']])}" if best['done'][g['id']] else f"«{g['name']}» — недостижима при такой сумме"
                        for g in result['goals'] if best['late'][g['id']]]
                text += (f" Опоздают: {', '.join(late)}. Чтобы успеть всё, откладывайте ещё {money(short)} в месяц, "
                         'перенесите срок или уменьшите сумму цели.')
            self.conclusion(body, text, best['on_time'] == count, 'goalsConclusion')
            self.explain(body, self.goal_steps(result, budget, v['rule'], finish_text))

            rows, tones = [], []
            due = {g['id']: g['due_on'] for g in goals}
            order = sorted(result['goals'], key=lambda g: (-best['first'][g['id']], best['done'][g['id']] or GOAL_LIMIT + 1, g['id']))
            for i, goal in enumerate(order):
                late = best['late'][goal['id']]
                rows.append([goal['name'], GOAL_WEIGHTS[goal['weight']], f"{due[goal['id']]:%d.%m.%Y}", money(goal['left']),
                             money(best['first'][goal['id']]), finish_text(best['done'][goal['id']]),
                             'В срок' if not late else f'Опоздание {months_text(late)}' if best['done'][goal['id']] else 'Не накопить'])
                tones.append(((i, 6), 'danger' if late else 'good'))
            self.result_table(body, 'Сколько отложить на каждую цель',
                              ['Цель', 'Важность', 'Срок', 'Осталось', 'В этом месяце', 'Будет готова', 'Итог'], rows, 'goalsTable', (3, 4), tones,
                              caption='Взнос — в конце каждого месяца. «Будет готова» — месяц, к началу которого сумма накоплена.')
            if count > 1:
                plans = result['plans']
                rows = [[p['title'], f"{p['on_time']} из {count}", finish_text(p['soonest']), '—' if not p['late_total'] else months_text(p['late_total'])
                         if all(p['done'].values()) else 'Не все цели достижимы', str(p['penalty']) if all(p['done'].values()) else '—',
                         'Лучший' if p is best else 'Не хуже' if p['rank'] == best['rank'] else 'Хуже'] for p in plans]
                self.result_table(body, 'Сравнение способов', ['Способ', 'Успеют в срок', 'Первая готова', 'Опоздание всех целей', 'Оценка', 'Вывод'], rows,
                                  'goalMethods', (), [((i, 5), 'good' if p['rank'] == best['rank'] else 'danger') for i, p in enumerate(plans)],
                                  current=plans.index(best), caption=(
                                      'Каждый способ просчитан по месяцам. Оценка = сумма «месяцы опоздания × важность» (низкая 1, обычная 2, высокая 3): '
                                      'чем меньше, тем лучше. «Всем понемногу» делит деньги пропорционально «нужный взнос в месяц × важность». '
                                      'Остальные способы сначала закрывают одну цель полностью, остаток идёт следующей. '
                                      '«Выгодная по важности» — та, где меньше осталось накопить на единицу важности.'))
            actions = QHBoxLayout()
            actions.addStretch()
            top = order[0]
            actions.addWidget(button(f"Отложить на «{top['name']}»" if len(top['name']) <= 30 else 'Отложить на цель', lambda: self.safe(
                lambda: self.goal_move_form(next(g for g in goals if g['id'] == top['id']), amount=best['first'][top['id']])), 'primary', 'goalsMove'))
            body.addLayout(actions)

        self.calculator(layout, 'Какая цель важнее?', specs, render, note, weights_extra)

    @staticmethod
    def goal_steps(result, budget, rule, finish_text):
        items, best = result['goals'], result['best']

        def total(months):
            return sum(g['left'] for g in items if g['months'] <= months)

        tight = max({g['months'] for g in items}, key=lambda m: Decimal(total(m)) / m)
        steps = [('Сколько нужно, чтобы успеть всё', 'для каждого срока: осталось накопить к этому сроку / месяцев до него; берётся наибольшее, вверх до тенге',
                  f"{money(total(tight))} / {tight} → {money(result['enough'])} в месяц.")]
        ready = sorted(items, key=lambda g: (best['done'][g['id']] or GOAL_LIMIT + 1, g['id']))
        if best['method'] == 'share':
            steps.append(('Взнос в этом месяце', 'осталось / месяцев до срока; если на всё не хватает, деньги делятся пропорционально «взнос × важность»',
                          '; '.join(f"«{g['name']}»: нужно {money(-(-g['left'] // (g['months'] * 100)) * 100)}, откладываем {money(best['first'][g['id']])}"
                                    for g in ready) + '.'))
        else:
            parts, queue = [], 0
            for goal in ready:
                queue += goal['left']
                done = best['done'][goal['id']]
                parts.append(f"«{goal['name']}»: {money(queue)} / {money(budget)} → {months_text(done) if done else 'больше 50 лет'}")
            steps.append(('Когда готова каждая цель', 'сумма этой цели и всех перед ней в очереди / взнос в месяц, вверх до целого месяца',
                          '; '.join(parts) + '.'))
        steps.append(('Опоздание', 'через сколько месяцев готова − месяцев до срока, не меньше нуля', '; '.join(
            f"«{g['name']}»: {best['done'][g['id']]} − {g['months']} → {months_text(best['late'][g['id']]) if best['late'][g['id']] else 'в срок'}"
            if best['done'][g['id']] else f"«{g['name']}»: не накопить" for g in ready) + '.'))
        if len(items) > 1:
            def mark(plan):
                if rule == 'count':
                    return f"{plan['on_time']} из {len(items)}"
                if rule == 'first':
                    return finish_text(plan['soonest'])
                return str(plan['penalty']) if all(plan['done'].values()) else 'не все достижимы'

            if rule == 'delay' and all(best['done'].values()):
                steps.append(('Оценка лучшего способа', 'сумма «месяцы опоздания × важность» (низкая 1, обычная 2, высокая 3)',
                              ' + '.join(f"{best['late'][g['id']]} × {g['weight']}" for g in ready) + f" = {best['penalty']}."))
            steps.append(('Сравнение способов', {'delay': 'лучше тот, у кого меньше оценка', 'count': 'лучше тот, где больше целей в срок',
                                                 'first': 'лучше тот, где первая цель готова раньше'}[rule] + '; при равенстве решают остальные показатели',
                          '; '.join(f"«{p['title'].lower()}» — {mark(p)}" for p in result['plans']) + f". Выбран «{best['title'].lower()}»."))
        return steps

    # --- Кредит или накопить ----------------------------------------------------------------

    def credit_calculator(self, layout, history):
        surplus = tenge(Decimal(sum(r['income'] - r['expense'] for r in history)) / len(history)) if history else None
        now = None
        if history:
            now = purchase_money(self.store.summary(date.today().replace(day=1))['free'], history, self.store.recurring(), date.today())

        def weights_extra(box):
            grid = QGridLayout()
            grid.setHorizontalSpacing(16)
            grid.setVerticalSpacing(4)
            controls, signals = {}, []
            choices = [(key, f'Важность: {title.lower()}', [(name, value) for value, name in CHOICE_WEIGHTS.items()], 2)
                       for key, title in CHOICE_CRITERIA] + [('reserve', 'Запас не меньше', CHOICE_RESERVES, 0)]
            for index, (key, title, items, default) in enumerate(choices):
                row, column = divmod(index, 3)
                grid.addWidget(label(title, 'muted'), row * 2, column)
                choice = combo(items, self.decision_inputs.get(f'choice_{key}', default))
                choice.setObjectName(f'calc_choice_{key}')
                choice.setAccessibleName(title)
                grid.addWidget(choice, row * 2 + 1, column)
                grid.setColumnStretch(column, 1)
                controls[key] = partial(self.read_input, f'choice_{key}', choice, 'choice', title)
                signals.append(choice.currentIndexChanged)
            box.addLayout(grid)
            return controls, signals

        def render(body, v):
            result = credit_or_save(v['price'], v['rate'], v['months'], v['deposit'], v['growth'])
            terms = (v['price'], v['rate'], v['months'], v['deposit'], v['growth'],
                     {key: v[key] for key, _ in CHOICE_CRITERIA}, v['reserve'], now)
            choice = purchase_choice(*terms)
            part = next((o for o in choice['options'] if o['key'] == 'part'), None)
            credit, save, benefit = result['credit'], result['save'], result['benefit']
            today = date.today()
            self.metric_row(body, [
                ('Кредит: платёж в месяц', money(credit['payment']),
                 f"Переплата {money(credit['overpay'])} за {months_text(credit['months'])}", None, 'creditPayment'),
                ('Накопить: срок', months_text(save['months']) if save else 'Больше 10 лет',
                 f"Покупка в {shift_month(today, save['months']):%m.%Y}, цена {money(save['price'])}" if save
                 else 'Цена растёт быстрее накоплений', None, 'saveMonths'),
                ('Выгода накопления', money(benefit, signed=True) if save else '—',
                 'Кредит обходится дешевле' if save and benefit < 0 else 'Сколько своих денег сбережёт ожидание',
                 None if not save or not benefit else 'good' if benefit > 0 else 'danger', 'saveBenefit'),
                ('Цена одного месяца ожидания', money(result['per_month']) if save and benefit > 0 else '—',
                 'Выгода накопления / месяцы ожидания', None, 'waitPrice'),
            ])
            self.choice_matrix(body, choice, choice_switches(*terms), v, now)
            if not save:
                text = ('Если откладывать столько же, сколько платили бы банку, накопить не получится за 10 лет: '
                        'цена растёт быстрее вклада. Берите кредит или увеличьте сумму, которую откладываете.')
                ok = False
            elif benefit > 0:
                text = (f"Накопить выгоднее на {money(benefit)}, но покупка будет через {months_text(save['months'])}. "
                        f"Каждый месяц ожидания экономит в среднем {money(result['per_month'])}. Если вещь нужна сейчас и месяц "
                        f"пользования ею стоит для вас больше этой суммы — берите кредит, если меньше — копите.")
                ok = True
            elif benefit < 0:
                text = (f"Кредит выгоднее на {money(-benefit)}: пока вы копите, цена вырастет сильнее, чем доход вклада. "
                        'Покупка сразу и обходится дешевле.')
                ok = True
            else:
                text = 'По деньгам варианты равны, а кредит даёт покупку сразу.'
                ok = True
            if surplus is not None:
                share = (Decimal(credit['payment']) * 100 / surplus).quantize(Decimal('1')) if surplus > 0 else None
                if share is None:
                    text += ' Расходы за последние месяцы не меньше доходов: платёж придётся вносить из накоплений.'
                    ok = False
                elif credit['payment'] > surplus:
                    text += (f" Внимание: платёж больше, чем у вас остаётся в среднем за месяц ({money(surplus)}), "
                             'его придётся вносить из накоплений.')
                    ok = False
                else:
                    text += f" Платёж — {share} % от того, что у вас остаётся в среднем за месяц ({money(surplus)})."
            self.conclusion(body, 'Если смотреть только на деньги. ' + text, ok, 'creditConclusion')
            steps = [
                ('Платёж по кредиту', 'S × i / (1 − (1 + i)^−n), где i — ставка / 12, n — месяцы; вверх до тенге' if v['rate'] else 'цена / месяцы, вверх до тенге',
                 f"S = {money(v['price'])}, i = {share_text(v['rate'])} / 12, n = {v['months']} → {money(credit['payment'])} в месяц."),
                ('Переплата банку', 'все выплаты − цена', f"{money(credit['total'])} − {money(v['price'])} = {money(credit['overpay'])}."),
            ]
            if save:
                steps += [
                    ('Сколько копить', 'каждый месяц: вклад × (1 + ставка / 12) + взнос, а цена растёт; ждём, пока вклад догонит цену',
                     f"Через {months_text(save['months'])} цена {money(save['price'])}, на вкладе {money(save['price'] + save['left'])}, "
                     f"из них проценты {money(save['interest'])}."),
                    ('Свои деньги при накоплении', 'цена в день покупки − проценты вклада',
                     f"{money(save['price'])} − {money(save['interest'])} = {money(save['own'])}."),
                    ('Выгода накопления', 'выплаты по кредиту − свои деньги при накоплении',
                     f"{money(credit['total'])} − {money(save['own'])} = {money(benefit, signed=True)}."),
                ]
            leader = next((o for o in choice['options'] if o['key'] == choice['leader']), None)
            if leader:
                name, formula, line = self.score_step(leader, v, dict(CHOICE_CRITERIA))
                steps.append((f"{name}: «{leader['title']}»", formula, line))
            self.explain(body, steps)
            rows = [
                ['Когда покупка', 'Сейчас', f"Через {months_text(save['months'])}" if save else '—'],
                ['В месяц', money(credit['payment']), money(save['payment']) if save else '—'],
                ['Цена покупки', money(v['price']), money(save['price']) if save else '—'],
                ['Проценты', f"−{money(credit['overpay'])} банку", f"+{money(save['interest'])} от вклада" if save else '—'],
                ['Своих денег на покупку', money(credit['total']), money(save['own']) if save else '—'],
                ['Останется на вкладе', '—', money(save['left']) if save else '—'],
            ]
            tones = [((3, 1), 'danger')] + ([((3, 2), 'good')] if save else [])
            headers = ['', 'Кредит сейчас', 'Накопить и купить']
            if part:
                headers.append('Часть накопить')
                for row, value in zip(rows, [f"Через {months_text(part['wait'])}", f"{money(part['saving'])}, затем {money(part['payment'])}",
                                             money(part['price']), f"−{money(part['interest'])} банку", money(part['own']), '—']):
                    row.append(value)
            self.result_table(body, 'Расчёт вариантов', headers, rows, 'creditTable',
                              tuple(range(1, len(headers))), tones, caption=(
                                  'Платёж кредита — аннуитет: S · i / (1 − (1 + i)^−n), i — ставка в месяц. При накоплении каждый месяц '
                                  'откладывается тот же платёж на вклад с ежемесячной капитализацией, а цена растёт на заданный процент '
                                  'в год. Своих денег на покупку = цена в момент покупки − проценты вклада. «Часть накопить» — половина '
                                  'срока накопления, затем кредит на недостающее на тот же срок.'))
            actions = QHBoxLayout()
            actions.addStretch()
            if part:
                actions.addWidget(button('Создать цель на первый взнос', lambda: self.safe(lambda: self.goal_form(preset={
                    'name': 'Первый взнос', 'target': part['price'] - part['loan'],
                    'due': shift_month(today, part['wait'])})), None, 'creditGoalPart'))
            if save:
                actions.addWidget(button('Создать цель на покупку', lambda: self.safe(lambda: self.goal_form(preset={
                    'name': 'Покупка', 'target': save['price'], 'due': shift_month(today, save['months'])})), 'primary', 'creditGoal'))
            body.addLayout(actions)

        self.calculator(layout, 'Покупка в кредит или накопление', CREDIT_FIELDS, render,
                        'Сравниваются три пути: кредит сейчас, каждый месяц откладывать на вклад ту же сумму, что пришлось бы платить '
                        'банку, или накопить часть и взять меньший кредит. Подставьте условия банка и отметьте, что для вас важнее.',
                        weights_extra)

    def choice_matrix(self, body, choice, switches, v, now):
        """Матрица решения: вывод, варианты по критериям и условия, при которых выбор меняется."""
        options = {o['key']: o for o in choice['options']}
        names = dict(CHOICE_CRITERIA)
        leader = options.get(choice['leader'])

        def title(key):
            return f"«{options[key]['title'] if key in options else 'Накопить всю сумму' if key == 'save' else 'Часть накопить, часть в кредит'}»"

        if not leader:
            months = Decimal(max(now['free'], 0)) / now['expense']
            text = 'Ни один вариант не подходит: '
            if months < v['reserve']:
                text += (f"свободных денег уже сейчас хватает только на {number_text(months.quantize(Decimal('0.1'), rounding=ROUND_DOWN))} "
                         'месяца расходов. Сначала накопите запас или снизьте требование к нему.')
            elif all(o['reason'] == 'money' for o in options.values()):
                text += 'денег не хватит на ежемесячные взносы. Уменьшите цену или увеличьте срок кредита.'
            else:
                text += 'запас опустится ниже заданного. Уменьшите цену, увеличьте срок кредита или снизьте требование к запасу.'
        elif len(choice['tie']) > 1:
            text = (f"{' и '.join(title(key) for key in choice['tie'])} набрали поровну — {leader['score']} из 100. "
                    'Поднимите важность того, что для вас главное, и лучший вариант определится.')
        else:
            text = f"Лучший вариант — {title(leader['key'])}: {leader['score']} из 100."
            second = max((o for o in options.values() if o['score'] is not None and o is not leader), key=lambda o: o['score'], default=None)
            if second:
                strong = [names[key].lower() for key in choice['criteria'] if leader['ratings'].get(key) == 1]
                if strong:
                    text += f" Он сильнее всех там, где нужно {' и '.join(strong)}."
                text += f" На втором месте {title(second['key'])} — {second['score']}."
            else:
                text += ' Остальные не подходят или уступают ему по всем критериям.'
        steady = choice['stability']
        self.conclusion(body, text, bool(steady), 'choiceConclusion')
        if steady and second:
            self.stability_note(body, steady, title, 'choiceStability')

        def cell(option, key, value):
            rating = option['ratings'].get(key)
            return value if rating is None else f"{value}  ·  {number_text(rating.quantize(Decimal('0.01')))}"

        rows, tones = [], []
        for i, option in enumerate(choice['options']):
            values = [cell(option, 'cost', money(option['own'])),
                      cell(option, 'wait', months_text(option['wait']) if option['wait'] else 'Сразу')]
            if choice['known']:
                cushion = option['values']['cushion'].quantize(Decimal('0.1'), rounding=ROUND_DOWN)
                values.append(cell(option, 'cushion', f'{number_text(cushion)} мес.'))
                values.append(cell(option, 'gap', f"{option['values']['gap']} дн.") if 'gap' in option['values'] else '—')
            verdict = ('Не хватит денег' if option['reason'] == 'money' else 'Запас мал' if option['reason'] else
                       'Отсеян' if option['worse_than'] else 'Поровну' if len(choice['tie']) > 1 and option['key'] in choice['tie'] else
                       'Лучший' if option is leader else 'Уступает')
            rows.append([option['title'], *values, '—' if option['score'] is None else str(option['score']), verdict])
            if option['score'] is None:
                tones += [((i, column), 'muted') for column in range(len(rows[-1]))]
            elif option['key'] in choice['tie']:
                tones.append(((i, len(rows[-1]) - 1), 'good'))
        out = [f"{title(o['key'])} отсеян: {title(o['worse_than'])} не хуже по всем критериям." for o in options.values() if o['worse_than']]
        caption = (' '.join(out) + ' ' if out else '') + (
            'После точки — оценка от 0 (худший вариант) до 1 (лучший): r = (худшее − x) / (худшее − лучшее). '
            'Итог = Σ важность · r / Σ важность × 100, важность от 0 до 3. Значение без оценки на итог не влияет: критерий выключен, '
            'варианты по нему равны (разница до 1 % цены и трёх дней запаса не считается) или вариант не участвует.')
        if choice['known']:
            caption += (f" Запас — на сколько месяцев хватит свободных и отложенных денег без дохода в самый слабый месяц. «Минус» — сколько из ближайших "
                        f"{GAP_DAYS} дней остаток по прогнозу из «Платежей» ниже нуля; платёж банку обязателен, взнос на вклад можно пропустить. "
                        f"В расчёте: свободно "
                        f"{money(now['free'])}, доход {money(now['income'])} и расходы {money(now['expense'])} в среднем за месяц.")
            if not now['forecast']:
                caption += ' Минус не оценивается: добавьте в «Платежи» регулярный доход, иначе прогноз увидит одни расходы.'
        else:
            caption += ' Запас и минус не считаются: пока нет расходов за завершённые месяцы.'
        headers = ['Вариант', 'Уйдёт своих денег', 'Ждать'] + (['Запас', 'Минус'] if choice['known'] else []) + ['Итог', 'Вывод']
        self.result_table(body, 'Матрица решения', headers, rows, 'choiceMatrix', (), tones,
                          current=list(options).index(leader['key']) if leader and len(choice['tie']) == 1 else None, caption=caption)

        def then(key):
            return f'лучшим станет {title(key)}' if key else 'не подойдёт ни один вариант'

        lines = [f"Ставка кредита {number_text(found['rate'])} % вместо {number_text(v['rate'])} % — {then(found['leader'])}."
                 for found in (switches['rate_down'], switches['rate_up']) if found]
        if not lines:
            lines.append('Ставка кредита выбор не меняет: проверено от 0 до 100 %.' if leader else 'Другая ставка кредита не поможет.')
        if choice['known'] and (leader or switches['income']):
            drop = switches['income']
            lines.append(f"Доход упадёт на {drop['drop']} %, до {money(drop['income'])} в месяц, — {then(drop['leader'])}." if drop
                         else 'Падение дохода выбор не меняет.')
        lines += [f"Если не учитывать «{names[found['key']].lower()}» — {then(found['leader'])}." if not found['weight'] else
                  f"Важность «{names[found['key']].lower()}» изменить с «{CHOICE_WEIGHTS[v[found['key']]]}» на "
                  f"«{CHOICE_WEIGHTS[found['weight']]}» — {then(found['leader'])}." for found in switches['weights']]
        panel, box = card(padding=16)
        self.card_header(box, 'Когда выбор изменится')
        for i, line in enumerate(lines):
            item = label(line, None, True)
            item.setObjectName(f'choiceSwitch{i}')
            box.addWidget(item)
        box.addWidget(label('Меняется одно условие, остальные прежние. Чем дальше эти значения от ваших, тем надёжнее вывод.', 'caption', True))
        body.addWidget(panel)

    # --- Вклады -----------------------------------------------------------------------------

    def deposit_calculator(self, layout):
        def offers_extra(box):
            grid = QGridLayout()
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(6)
            for column, caption in enumerate(['Предложение банка', 'Ставка, % годовых', 'Срок, мес.', 'Проценты', 'Снять раньше срока']):
                grid.addWidget(label(caption, 'muted'), 0, column)
                grid.setColumnStretch(column, 3 if column in (0, 3) else 2)
            reads, signals = {}, []
            for index, (name, rate, term, capitalize, access) in enumerate(DEPOSIT_OFFERS, 1):
                specs = (('offer', 'text', name, 'Предложение'), ('rate', 'percent', rate, 'Ставка предложения'),
                         ('term', 'months', term, 'Срок предложения'), ('cap', CAPITALIZE, capitalize, 'Проценты предложения'),
                         ('access', DEPOSIT_ACCESS, access, 'Досрочное снятие, предложение'))
                for column, (key, kind, default, caption) in enumerate(specs):
                    key, caption = f'{key}{index}', f'{caption} {index}'
                    saved = self.decision_inputs.get(key, default)
                    if isinstance(kind, list):
                        widget = combo(kind, saved)
                        widget.setObjectName(f'calc_{key}')
                        signals.append(widget.currentIndexChanged)
                    else:
                        widget = field(saved, f'calc_{key}')
                        widget.setClearButtonEnabled(False)
                        signals.append(widget.textChanged)
                    widget.setAccessibleName(caption)
                    grid.addWidget(widget, index, column)
                    reads[key] = partial(self.read_input, key, widget, 'choice' if isinstance(kind, list) else kind, caption)
            box.addSpacing(6)
            box.addLayout(grid)
            row = QGridLayout()
            row.setHorizontalSpacing(16)
            row.setVerticalSpacing(4)
            for column, (key, title, default) in enumerate(DEPOSIT_CRITERIA):
                row.addWidget(label(f'Важность: {title.lower()}', 'muted'), 0, column)
                choice = combo([(name, value) for value, name in CHOICE_WEIGHTS.items()], self.decision_inputs.get(f'deposit_{key}', default))
                choice.setObjectName(f'calc_deposit_{key}')
                choice.setAccessibleName(f'Важность: {title.lower()}')
                row.addWidget(choice, 1, column)
                row.setColumnStretch(column, 1)
                reads[key] = partial(self.read_input, f'deposit_{key}', choice, 'choice', title)
                signals.append(choice.currentIndexChanged)
            box.addSpacing(6)
            box.addLayout(row)
            return reads, signals

        def render(body, v):
            offers = [{'name': v[f'offer{i}'] or f'Предложение {i}', 'rate': v[f'rate{i}'], 'capitalize': v[f'cap{i}'],
                       'term': v[f'term{i}'], 'access': v[f'access{i}']} for i in range(1, len(DEPOSIT_OFFERS) + 1)]
            choice = deposit_choice(v['amount'], v['topup'], offers, v['need'], {key: v[key] for key, _, _ in DEPOSIT_CRITERIA})
            plans, same = choice['plans'], choice['same']
            measure = 'final' if same else 'effective'
            pool = [p for p in plans if p['fits']]
            best, worst = max(pool, key=lambda p: p[measure]), min(pool, key=lambda p: p[measure])
            leader = plans[choice['leader'] - 1] if choice['leader'] else None

            def difference(value):
                return money(value) if same else f'{number_text(value)} п. п.'

            self.metric_row(body, [
                ('Вложите своих', money(best['contributed']), f"Сумма и пополнения: {best['months'] - 1}", None, 'depositOwn'),
                ('Самый доходный', money(best['final']), f"{best['name']}, через {months_text(best['months'])}", 'good', 'depositBest'),
                ('Его доход', money(best['income'], signed=True), f"Эффективная ставка {share_text(best['effective'])}"),
                ('Разница лучшего и худшего', difference(best[measure] - worst[measure]), f"Против «{worst['name']}»" if len(pool) > 1 else 'Подходит один вклад', None, 'depositGap'),
            ])
            self.deposit_matrix(body, choice, v)

            leaders = [p['name'] for p in plans if p['best']]
            if len(pool) == 1:
                text = (f"Подходит только «{best['name']}»: {money(best['final'])} через {months_text(best['months'])}, "
                        f"{share_text(best['effective'])} в год.")
            elif len(leaders) == len(pool):
                text = 'Все подходящие предложения одинаково выгодны.'
            elif same:
                text = (f"Выгоднее всего «{'», «'.join(leaders)}»: {money(best['final'])} через {months_text(best['months'])}, "
                        f"на {money(best['final'] - worst['final'])} больше, чем «{worst['name']}».")
            else:
                text = (f"Выгоднее всего «{'», «'.join(leaders)}»: {share_text(best['effective'])} в год. Деньги лежат разное время, поэтому "
                        'сравниваются эффективные ставки, а не суммы.')
            self.conclusion(body, f'Если смотреть только на доход. {text} Сравнивайте эффективную ставку, а не объявленную: она учитывает, '
                                  'как начисляются проценты.', True, 'depositConclusion')
            self.explain(body, self.deposit_steps(leader or best, choice, v))
            rows = [[p['name'], share_text(p['rate']), 'Каждый месяц' if p['capitalize'] else 'В конце срока', months_text(p['months']),
                     share_text(p['effective']), money(p['final']), money(p['income'], signed=True),
                     'Лучший' if p['best'] else f"−{difference(-p['behind'])}" if p['fits'] else 'Не подходит'] for p in plans]
            tones = [((i, 6), 'good') for i in range(len(plans))] + [((i, 7), 'good' if p['best'] else 'danger' if p['fits'] else 'muted') for i, p in enumerate(plans)]
            self.result_table(body, 'Доход по предложениям',
                              ['Предложение', 'Ставка', 'Проценты', 'Лежат', 'Эффективная', 'Получите', 'Доход', 'Разница'],
                              rows, 'depositTable', (1, 4, 5, 6, 7), tones, current=plans.index(best), caption=(
                                  'С капитализацией: каждый месяц вклад × (1 + ставка / 12), затем пополнение. В конце срока: '
                                  'проценты = сумма × ставка / 12 × месяцы, которые она пролежала. Эффективная ставка — доход за год '
                                  'с учётом капитализации. Пополнение вносится в конце каждого месяца, кроме последнего.'))

        self.calculator(layout, 'Сравнение вкладов', DEPOSIT_FIELDS, render,
                        'Введите условия до трёх банков и отметьте, что для вас важнее. Если деньги понадобятся раньше конца срока, укажите, '
                        'через сколько месяцев; 0 — не понадобятся.',
                        offers_extra)

    def deposit_matrix(self, body, choice, v):
        plans, options, tie = choice['plans'], choice['options'], choice['tie']
        scores = {o['key']: o['score'] for o in options}

        def title(key):
            return f"«{plans[key - 1]['name']}»"

        if not choice['leader']:
            self.conclusion(body, f"Ни один вклад не подходит: деньги понадобятся через {months_text(v['need'])}, раньше конца срока, а снять их "
                                  'нельзя. Выберите срок короче или вклад с досрочным снятием.', False, 'depositChoice')
        elif len(tie) > 1:
            self.conclusion(body, f"{' и '.join(title(key) for key in tie)} набрали поровну — {scores[choice['leader']]} из 100. "
                                  'Поднимите важность того, что для вас главное.', False, 'depositChoice')
        else:
            second = max((key for key in scores if scores[key] is not None and key != choice['leader']), key=scores.get, default=None)
            self.conclusion(body, f"Лучший для вас — {title(choice['leader'])}: {scores[choice['leader']]} из 100." + (
                f' На втором месте {title(second)} — {scores[second]}.' if second else
                ' Остальные не подходят или уступают ему по всем критериям.'), True, 'depositChoice')
            if second and choice['stability']:
                self.stability_note(body, choice['stability'], title, 'depositStability')

        def cell(option, key, value):
            rating = option['ratings'].get(key)
            return value if rating is None else f"{value}  ·  {number_text(rating.quantize(Decimal('0.01')))}"

        rows, tones = [], []
        for i, (plan, option) in enumerate(zip(plans, options)):
            key = option['key']
            verdict = ('Деньги заперты' if option['reason'] else 'Отсеян' if option['worse_than'] else
                       'Поровну' if len(tie) > 1 and key in tie else 'Лучший' if key == choice['leader'] else 'Уступает')
            rows.append([plan['name'], cell(option, 'income', money(plan['final']) if choice['same'] else share_text(plan['effective'])),
                         cell(option, 'term', months_text(plan['term'])), cell(option, 'access', 'Можно' if plan['access'] else 'Нельзя'),
                         '—' if option['score'] is None else str(option['score']), verdict])
            if option['score'] is None:
                tones += [((i, column), 'muted') for column in range(6)]
            elif key in tie:
                tones.append(((i, 5), 'good'))
        notes = [f"{title(o['key'])} отсеян: {title(o['worse_than'])} не хуже по всем критериям." for o in options if o['worse_than']]
        early = [p['name'] for p in plans if p['months'] < p['term']]
        if early:
            notes.append(f"У «{'», «'.join(early)}» доход посчитан до дня, когда понадобятся деньги. Проверьте в договоре: при досрочном "
                         'снятии банк может срезать проценты.')
        notes.append('После точки — оценка от 0 (худший вариант) до 1 (лучший). Итог = Σ важность · оценка / Σ важность × 100. '
                     'Значение без оценки на итог не влияет: критерий выключен, варианты по нему равны (разница до 0,1 % за год '
                     'не считается) или вклад не участвует.')
        self.result_table(body, 'Матрица решения',
                          ['Вклад', 'Получите' if choice['same'] else 'Доходность в год', 'Срок', 'Снять раньше', 'Итог', 'Вывод'],
                          rows, 'depositMatrix', (), tones, current=choice['leader'] - 1 if len(tie) == 1 else None, caption=' '.join(notes))

    def deposit_steps(self, plan, choice, v):
        """Расчёт для лучшего вклада, а если не подходит ни один — для самого доходного."""
        rate, months = share_text(plan['rate']), plan['months']
        steps = [('Время на вкладе', 'срок вклада; если деньги понадобятся раньше и их можно снять — до этого месяца',
                  f"«{plan['name']}»: {months_text(months)}.")]
        if plan['capitalize']:
            steps.append(('Проценты', 'каждый месяц: вклад × ставка / 12, проценты прибавляются к вкладу',
                          f"Первый месяц: {money(v['amount'])} × {rate} / 12 ≈ {money(tenge(Decimal(v['amount']) * plan['rate'] / 1200))}. "
                          f"Всего за {months_text(months)} — {money(plan['income'])}."))
            effective = ('(1 + ставка / 12)^12 − 1', f"(1 + {rate} / 12)^12 − 1 ≈ {share_text(plan['effective'])}.")
        else:
            steps.append(('Проценты', 'сумма × ставка / 12 × месяцы; пополнения считаются за своё время',
                          f"На сумму вклада: {money(v['amount'])} × {rate} / 12 × {months} ≈ "
                          f"{money(tenge(Decimal(v['amount']) * plan['rate'] * months / 1200))}. Вместе с пополнениями — {money(plan['income'])}."))
            effective = ('(1 + ставка / 12 × месяцы)^(12 / месяцы) − 1', f"(1 + {rate} / 12 × {months})^(12 / {months}) − 1 ≈ {share_text(plan['effective'])}.")
        steps += [('Получите', 'свои деньги + проценты', f"{money(plan['contributed'])} + {money(plan['income'])} = {money(plan['final'])}."),
                  ('Эффективная ставка', *effective)]
        if v['need']:
            locked = [p['name'] for p in choice['plans'] if p['locked']]
            steps.append(('Ограничение', f"деньги нужны через {months_text(v['need'])}: без досрочного снятия срок должен быть не длиннее",
                          f"Не подходят: «{'», «'.join(locked)}»." if locked else 'Подходят все вклады.'))
        if choice['leader']:
            names = {key: title for key, title, _ in DEPOSIT_CRITERIA}
            steps.append(self.score_step(choice['options'][choice['leader'] - 1], v, names))
        return steps

    # --- Если доход упадёт ------------------------------------------------------------------

    def drop_calculator(self, layout, history):
        today = date.today()
        summary = self.store.summary(today.replace(day=1))
        regular = sum(per_month(item) for item in self.store.recurring() if item['kind'] == 'expense')
        count = len(history)
        income = tenge(Decimal(sum(r['income'] for r in history)) / count) if count else 0
        expense = tenge(Decimal(sum(r['expense'] for r in history)) / count) if count else 0
        free, in_goals = summary['free'], summary['in_goals']
        specs = [('drop', 'Снижение дохода, %', '20', 'percent'),
                 ('income', 'Доход в месяц, ₸', money(income, currency=False) if income else '', 'money'),
                 ('expense', 'Расходы в месяц, ₸', money(expense, currency=False) if expense else '', 'money0'),
                 ('regular', 'Из них обязательные, ₸', money(regular, currency=False), 'money0')]
        source = (f'Доход и расходы подставлены как средние за {months_text(count)} до текущего, обязательные — '
                  'регулярные платежи из раздела «Платежи». Их можно изменить.') if count else (
            'Завершённых месяцев с записями пока нет: введите доход и расходы вручную.')

        def render(body, v):
            if v['regular'] > v['expense']:
                raise UserError('Обязательные траты не могут быть больше всех расходов.')
            drop = int(v['drop']) if v['drop'] == int(v['drop']) else v['drop']
            plan = income_drop(v['income'], v['expense'], v['regular'], free, in_goals, drop)
            now = plan['current']
            if now['left'] >= 0:
                cushion, detail, tone = 'Дефицита нет', 'Доход покрывает расходы', 'good'
            else:
                cushion = f"{number_text(now['months'])} мес."
                detail, tone = f"С деньгами в целях — {number_text(now['with_goals'])} мес.", 'danger'
            self.metric_row(body, [
                ('Доход после снижения', money(now['income']), f"Было {money(v['income'])}", None, 'dropIncome'),
                ('Остаток месяца', money(now['left'], signed=True), 'Доход минус расходы',
                 'good' if now['left'] >= 0 else 'danger', 'dropLeft'),
                ('Свободных денег хватит', cushion, detail, tone, 'dropCushion'),
                ('Сократить необязательные', '—' if now['left'] >= 0 else
                 (f"на {now['cut']} %" if now['cut'] is not None else 'Не хватит'),
                 f"Необязательных трат {money(plan['flexible'])} в месяц", None, 'dropCut'),
            ])
            if now['left'] >= 0:
                text = (f"При снижении дохода на {share_text(drop)} у вас остаётся {money(now['left'])} в месяц. "
                        f"Дефицит появится, только если доход упадёт больше чем на {share_text(plan['safe_drop'])}.")
                ok = True
            elif now['cut'] is not None:
                text = (f"Каждый месяц не хватит {money(-now['left'])}. Свободных денег ({money(free)}) хватит на "
                        f"{number_text(now['months'])} мес. Чтобы жить без минуса, сократите необязательные "
                        f"траты на {now['cut']} %: обязательные платежи остаются прежними.")
                ok = False
            else:
                text = (f"Каждый месяц не хватит {money(-now['left'])}. Даже без необязательных трат останется дефицит "
                        f"{money(now['short'])} — понадобится другой доход или пересмотр обязательных платежей. "
                        f"Свободных денег хватит на {number_text(now['months'])} мес.")
                ok = False
            self.conclusion(body, text, ok, 'dropConclusion')
            steps = [
                ('Доход после снижения', 'доход × (1 − снижение)', f"{money(v['income'])} × (1 − {share_text(drop)}) = {money(now['income'])}."),
                ('Остаток месяца', 'доход после снижения − расходы', f"{money(now['income'])} − {money(v['expense'])} = {money(now['left'], signed=True)}."),
            ]
            if now['left'] < 0:
                steps.append(('На сколько хватит денег', 'свободные деньги / нехватка за месяц',
                              f"{money(free)} / {money(-now['left'])} ≈ {number_text(now['months'])} мес." if free > 0 else 'Свободных денег нет.'))
                steps.append(('Сколько сократить', 'нехватка / необязательные траты',
                              f"{money(-now['left'])} / {money(plan['flexible'])} ≈ {now['cut']} %." if now['cut'] is not None else
                              f"Нехватка {money(-now['left'])} больше всех необязательных трат ({money(plan['flexible'])})."))
            else:
                steps.append(('Какое снижение выдержите', '(доход − расходы) / доход, вниз до целого процента',
                              f"({money(v['income'])} − {money(v['expense'])}) / {money(v['income'])} → {share_text(plan['safe_drop'])}."))
            self.explain(body, steps)
            rows, tones = [], []
            for i, row in enumerate(plan['rows']):
                deficit = row['left'] < 0
                rows.append([share_text(row['drop']), money(row['income']), money(row['left'], signed=True),
                             f"{number_text(row['months'])} мес." if deficit else 'Без дефицита',
                             f"{number_text(row['with_goals'])} мес." if deficit else '—',
                             ('—' if not deficit else f"{row['cut']} %" if row['cut'] is not None else 'Не хватит')])
                tones.append(((i, 2), 'danger' if deficit else 'good'))
            current = next(i for i, row in enumerate(plan['rows']) if row['drop'] == drop)
            self.result_table(body, 'Варианты снижения дохода',
                              ['Снижение', 'Доход', 'Остаток месяца', 'Хватит свободных', 'Вместе с целями',
                               'Сократить необязательные'], rows, 'dropTable', (1, 2, 3, 4, 5), tones, current, caption=(
                                  f"Остаток месяца = доход × (1 − снижение) − расходы. Хватит свободных = {money(free)} / дефицит месяца; "
                                  f"вместе с целями добавляется {money(in_goals)}. Обязательные траты не сокращаются, поэтому дефицит "
                                  'закрывается из остальных расходов: сократить = дефицит / необязательные траты.'))

        self.calculator(layout, 'Что будет, если доход упадёт', specs, render, source)
